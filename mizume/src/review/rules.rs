//! Check retained structural contracts and effective executable policies.
use super::{output_commit, publication::RetainedPublication};
use crate::{
    call_policy::ScopeIndex,
    check::{
        Analysis, PendingDelegation, analyze_retired_rule, executable_nodes,
        parameter_flow::CallIndex,
    },
    diagnostic::Diagnostic,
    effects::{EffectIndex, PendingFileEffects, ReadBudgets},
    model::{
        BoundFileReadLimit, EntryInterface, FileReadLimit, Graph, Id, Membership, Node,
        PublicationSource,
    },
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(super) struct Row {
    id: Id,
    status: Status,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    diagnostics: Vec<Diagnostic>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pending_delegations: Vec<PendingDelegation>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pending_file_effects: Vec<PendingFileEffects>,
    #[serde(skip_serializing_if = "Option::is_none")]
    read_limits: Option<ReadLimitReport>,
}

#[derive(Default, Serialize)]
pub(super) struct Counts {
    pub(super) failed: usize,
    pub(super) not_run: usize,
    pub(super) pending: usize,
    passed: usize,
}

pub(super) fn summarize(mut rows: Vec<Row>) -> (Counts, Vec<Row>) {
    let mut summary = Counts::default();
    for row in &rows {
        let count = match row.status {
            Status::Failed => &mut summary.failed,
            Status::NotRun => &mut summary.not_run,
            Status::Pending => &mut summary.pending,
            Status::Passed => &mut summary.passed,
        };
        *count += 1;
    }
    rows.retain(|row| row.status != Status::Passed);
    rows.sort_by_key(|row| row.status);
    (summary, rows)
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Failed,
    NotRun,
    Pending,
    Passed,
}

#[derive(Clone, Copy)]
struct EntryArguments<'a>(EntryInterface<'a>);

impl<'a> EntryArguments<'a> {
    fn from_graph(graph: &'a Graph) -> Option<Self> {
        graph.entry_interface().map(Self)
    }

    fn is_path(self, id: Id) -> bool {
        self.0.is_path_argument(id)
    }

    fn slot(self, path: Id) -> Option<usize> {
        self.0.positional_index(path).filter(|_| self.is_path(path))
    }

    fn path_at(self, position: usize) -> Option<Id> {
        self.0
            .positionals()
            .nth(position)
            .filter(|id| self.is_path(*id))
    }

    fn paths(self) -> impl Iterator<Item = Id> + 'a {
        self.0.positionals().filter(move |id| self.is_path(*id))
    }
}

fn staged_candidate_capacity(graph: &Graph) -> Option<u64> {
    let (_, output) = graph.entry_publication()?;
    let entry = graph.entry_interface()?;
    if output.verify_candidate.is_none()
        || !matches!(
            entry.publication_source(output.destination),
            Some(PublicationSource::Streamed)
        )
    {
        return None;
    }
    executable_nodes(graph, entry.entry)
        .into_iter()
        .filter_map(|id| match graph.nodes.get(&id) {
            Some(Node::FoldFile {
                output: Some(output),
                ..
            }) if output.candidate => Some(output.max_bytes),
            _ => None,
        })
        .max()
}

struct ReadPolicy<'a> {
    before: EntryArguments<'a>,
    after: EntryArguments<'a>,
    budgets: &'a ReadBudgets,
    candidate_bytes: Option<u64>,
}

impl ReadPolicy<'_> {
    fn at_executable_boundary(&self, limit: FileReadLimit) -> Option<BoundFileReadLimit> {
        let mut limit = self.before.0.bind_read_limit(limit)?;
        if let Some(path) = limit.parameter {
            // argv positions are observable even when a graph keeps the same parameter IDs.
            limit.parameter = Some(self.after.path_at(self.before.slot(path)?)?);
        }
        Some(limit)
    }
}

#[derive(Serialize)]
struct ReadLimitReport {
    total: usize,
    widened: usize,
    unavailable: usize,
    items: Vec<ReadLimitCheck>,
}

#[derive(Serialize)]
struct ReadLimitCheck {
    #[serde(flatten)]
    expected: FileReadLimit,
    #[serde(skip_serializing_if = "Option::is_none")]
    candidate_parameter: Option<Id>,
    status: Status,
    #[serde(skip_serializing_if = "Option::is_none", flatten)]
    candidate: Option<ReadMaximum>,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum ReadMaximum {
    EffectiveMaxBytes(u64),
    Unbounded(bool),
}

fn check_limits(
    policy: Option<&ReadPolicy<'_>>,
    targets: &[Id],
    limits: &[FileReadLimit],
) -> ReadLimitReport {
    let policy = policy
        .filter(|policy| targets == [policy.before.0.entry] && targets == [policy.after.0.entry]);
    let mut items = Vec::with_capacity(limits.len());
    let (mut widened, mut unavailable) = (0, 0);
    for &expected in limits {
        let checked = policy.and_then(|policy| {
            let bound = policy.at_executable_boundary(expected)?;
            Some((
                bound,
                policy
                    .budgets
                    .maximum(policy.after.paths(), &bound, policy.candidate_bytes),
            ))
        });
        let maximum = checked.map(|(_, maximum)| maximum);
        let status = match maximum {
            None => {
                unavailable += 1;
                Status::NotRun
            }
            Some(value) if value > u64::from(expected.max_bytes) => {
                widened += 1;
                Status::Failed
            }
            Some(_) => Status::Passed,
        };
        let candidate = maximum.map(|value| match value {
            u64::MAX => ReadMaximum::Unbounded(true),
            bound => ReadMaximum::EffectiveMaxBytes(bound),
        });
        items.push(ReadLimitCheck {
            expected,
            candidate_parameter: checked
                .and_then(|(checked, _)| checked.parameter)
                .filter(|&path| expected.parameter != Some(path)),
            status,
            candidate,
        });
    }
    items.sort_by_key(|check| check.status);
    items.truncate(4);
    ReadLimitReport {
        total: limits.len(),
        widened,
        unavailable,
        items,
    }
}

pub(super) fn run(
    baseline: &Graph,
    candidate: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    candidate_read_budgets: &ReadBudgets,
    requirements: Vec<(Id, &Node)>,
    approved_verifier: Option<Id>,
) -> Vec<Row> {
    if requirements.is_empty() {
        return Vec::new();
    }
    let output_condition = requirements
        .iter()
        .find_map(|(_, node)| output_commit(baseline, Some(node)));
    let has_read_limits = requirements.iter().any(|(_, node)| {
        matches!(
            node,
            Node::Requirement {
                file_read_limits: Some(_),
                ..
            }
        )
    });
    let read_limits = if has_read_limits {
        EntryArguments::from_graph(baseline)
            .zip(EntryArguments::from_graph(candidate))
            .map(|(before, after)| ReadPolicy {
                before,
                after,
                budgets: candidate_read_budgets,
                candidate_bytes: staged_candidate_capacity(candidate),
            })
    } else {
        None
    };
    let effects = EffectIndex::for_policies(
        candidate,
        requirements.iter().filter_map(|(_, node)| match node {
            Node::Requirement {
                allowed_file_effects,
                ..
            } => allowed_file_effects.as_ref(),
            _ => None,
        }),
    );
    let calls = ScopeIndex::for_requirements(candidate, requirements.iter().map(|(_, node)| *node));
    let flows = requirements
        .iter()
        .any(|(_, node)| {
            matches!(
                node,
                Node::Requirement {
                    parameter_flow: Some(_),
                    ..
                }
            )
        })
        .then(|| CallIndex::new(candidate));
    let runtime_output = output_condition
        .map(|publication| RetainedPublication::compare(baseline, candidate, publication));
    let indexes = RuleIndexes {
        runtime_output,
        approved_verifier,
        effects: effects.as_deref(),
        calls: calls.as_ref(),
        read_limits: read_limits.as_ref(),
        flows: flows.as_ref(),
    };
    requirements
        .into_iter()
        .map(|(id, node)| check_one(candidate, memberships, &indexes, id, node))
        .collect()
}

struct RuleIndexes<'a> {
    effects: Option<&'a EffectIndex>,
    calls: Option<&'a ScopeIndex>,
    read_limits: Option<&'a ReadPolicy<'a>>,
    runtime_output: Option<RetainedPublication>,
    approved_verifier: Option<Id>,
    flows: Option<&'a CallIndex>,
}

fn check_one(
    candidate: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    indexes: &RuleIndexes<'_>,
    id: Id,
    rule: &Node,
) -> Row {
    let Node::Requirement {
        delegation,
        allowed_file_effects,
        file_read_limits,
        publish_output_on_success,
        forbid_calls,
        parameter_flow,
        targets,
        ..
    } = rule
    else {
        unreachable!("review selected an older retained requirement");
    };
    let mut row = Row {
        id,
        status: Status::Passed,
        diagnostics: Vec::new(),
        pending_delegations: Vec::new(),
        pending_file_effects: Vec::new(),
        read_limits: None,
    };
    if candidate
        .nodes
        .get(&id)
        .is_some_and(|node| !matches!(node, Node::Requirement { .. }))
    {
        row.status = Status::NotRun;
        row.diagnostics.push(Diagnostic::new(
            "review_identity_mismatch",
            id,
            "the candidate reuses this requirement's ID for a program node",
        ));
        return row;
    }
    let mut analysis =
        if delegation.is_some() || allowed_file_effects.is_some() || forbid_calls.is_some() {
            analyze_retired_rule(
                candidate,
                memberships,
                indexes.effects,
                indexes.calls,
                id,
                rule,
            )
        } else {
            Analysis::default()
        };
    if let Some(flow) = parameter_flow
        && let Err(errors) = indexes
            .flows
            .expect("indexed parameter flow")
            .check(candidate, id, targets, flow)
    {
        analysis.diagnostics.extend(errors);
    }
    record_structural(analysis, &mut row);
    if let Some(limits) = file_read_limits {
        let observed = check_limits(indexes.read_limits, targets, limits);
        if observed.widened != 0 {
            row.status = Status::Failed;
        } else if observed.unavailable != 0 {
            row.status = row.status.min(Status::NotRun);
        }
        row.read_limits = Some(observed);
    }
    if publish_output_on_success.is_some()
        && let Some(diagnostic) = indexes
            .runtime_output
            .as_ref()
            .expect("found a retained output condition")
            .violation(id, targets, indexes.approved_verifier == Some(id))
    {
        row.status = Status::Failed;
        row.diagnostics.push(diagnostic);
    }
    row
}

fn record_structural(mut analysis: Analysis, row: &mut Row) {
    row.status = if analysis.diagnostics.iter().any(|item| {
        matches!(
            item.code,
            "delegation_mismatch"
                | "file_effect_not_allowed"
                | "file_path_not_allowed"
                | "forbidden_call"
                | "parameter_flow_violation"
        )
    }) {
        Status::Failed
    } else if !analysis.diagnostics.is_empty() {
        Status::NotRun
    } else if !analysis.pending_delegations.is_empty() || !analysis.pending_file_effects.is_empty()
    {
        Status::Pending
    } else {
        Status::Passed
    };
    // Keep responses bounded even for a contract with many wrapper targets.
    analysis.diagnostics.truncate(2);
    analysis.pending_delegations.truncate(2);
    analysis.pending_file_effects.truncate(2);
    row.diagnostics = analysis.diagnostics;
    row.pending_delegations = analysis.pending_delegations;
    row.pending_file_effects = analysis.pending_file_effects;
}
