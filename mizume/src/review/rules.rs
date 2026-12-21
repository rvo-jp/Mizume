//! Check retained structural contracts and effective executable policies.
use super::output_commit;
use crate::{
    call_policy::ScopeIndex,
    check::{Analysis, PendingDelegation, analyze_retired_rule, parameter_flow::CallIndex},
    diagnostic::Diagnostic,
    effects::{EffectIndex, PendingFileEffects, ReadBudgets},
    model::{EntryInterface, FileReadLimit, Graph, Id, Membership, Node, OutputPaths, Type},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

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
        matches!(self.0.parameter(id), Some((_, Type::Path)))
    }

    fn slot(self, path: Id) -> Option<usize> {
        self.0
            .positionals()
            .position(|id| id == path)
            .filter(|_| self.is_path(path))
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

    fn publication(self, rule: OutputPaths) -> Option<PublishedOutput> {
        let verification = rule.verify_candidate.map(|verify| {
            let positions = verify
                .arguments
                .iter()
                .map(|&argument| self.0.positionals().position(|id| id == argument))
                .collect();
            (verify, positions)
        });
        Some(PublishedOutput {
            destination: self.slot(rule.destination)?,
            protected: rule
                .protect_inputs
                .into_iter()
                .map(|input| self.slot(input))
                .collect::<Option<_>>()?,
            regular_destination: rule.regular_destination,
            verification,
        })
    }
}

#[derive(PartialEq, Eq)]
struct PublishedOutput {
    destination: usize,
    protected: BTreeSet<usize>,
    regular_destination: bool,
    verification: Option<(crate::model::OutputVerification, Vec<Option<usize>>)>,
}

pub(super) fn same_publication(before: &Graph, after: &Graph) -> bool {
    let view = |graph: &Graph| {
        let (_, publication) = graph.entry_publication()?;
        EntryArguments::from_graph(graph)?.publication(publication)
    };
    matches!((view(before), view(after)), (Some(before), Some(after)) if before == after)
}

struct ReadPolicy<'a> {
    before: EntryArguments<'a>,
    after: EntryArguments<'a>,
    budgets: ReadBudgets,
}

impl ReadPolicy<'_> {
    fn at_executable_boundary(&self, mut limit: FileReadLimit) -> Option<FileReadLimit> {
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
            Some((bound, policy.budgets.maximum(policy.after.paths(), &bound)))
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
    requirements: Vec<(Id, &Node)>,
    approved_verifier: Option<Id>,
) -> Vec<Row> {
    if requirements.is_empty() {
        return Vec::new();
    }
    let output_condition = requirements
        .iter()
        .find_map(|(_, node)| output_commit(Some(node)));
    let has_read_limits = requirements.iter().any(|(_, node)| {
        matches!(
            node,
            Node::Requirement {
                file_read_limits: Some(_),
                ..
            }
        )
    });
    let before = (has_read_limits || output_condition.is_some())
        .then(|| EntryArguments::from_graph(baseline))
        .flatten();
    let after = (has_read_limits || output_condition.is_some())
        .then(|| EntryArguments::from_graph(candidate))
        .flatten();
    let read_limits = if has_read_limits {
        before.zip(after).map(|(before, after)| ReadPolicy {
            before,
            after,
            budgets: ReadBudgets::from_graph(candidate),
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
    let runtime_output = output_condition.map(|publication| {
        let prior = before.and_then(|entry| entry.publication(publication));
        let current = after.and_then(|entry| {
            candidate
                .nodes
                .values()
                .find_map(|node| output_commit(Some(node)))
                .and_then(|publication| entry.publication(publication))
        });
        (prior, current)
    });
    let indexes = RuleIndexes {
        runtime_output,
        approved_verifier,
        effects,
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
    runtime_output: Option<(Option<PublishedOutput>, Option<PublishedOutput>)>,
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
    if publish_output_on_success.is_some() {
        let (before, after) = indexes
            .runtime_output
            .as_ref()
            .expect("found a retained output condition");
        let same_entry = candidate
            .entry
            .is_some_and(|entry| targets.as_slice() == [entry]);
        let violation = match (same_entry, before, after) {
            (true, Some(before), Some(after)) if before.destination != after.destination => Some((
                "output_commit_moved",
                "keep the protected output at the same executable argument position",
            )),
            (true, Some(before), Some(after))
                if !before.protected.is_subset(&after.protected)
                    || (before.regular_destination && !after.regular_destination) =>
            {
                Some((
                    "output_path_checks_weakened",
                    "retain the approved input positions and regular-destination condition",
                ))
            }
            (true, Some(before), Some(after))
                if before.verification.is_some()
                    && before.verification != after.verification
                    && indexes.approved_verifier != Some(id) =>
            {
                Some((
                    "output_verification_changed",
                    "retain the approved verifier and its executable arguments",
                ))
            }
            (true, Some(_), Some(_)) => None,
            _ => Some((
                "output_commit_removed",
                "retain successful publication for this output parameter",
            )),
        };
        if let Some((code, message)) = violation {
            row.status = Status::Failed;
            row.diagnostics.push(Diagnostic::new(code, id, message));
        }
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
