//! Check superseded structural contracts and effective runtime read budgets.
use crate::{
    call_policy::ScopeIndex,
    check::{
        Analysis, PendingDelegation, analyze_retired_rule, parameter_flow::CallIndex,
        read_limit_entry,
    },
    diagnostic::Diagnostic,
    effects::{EffectIndex, PendingFileEffects},
    entry::ReadBudgets,
    model::{FileReadLimit, Graph, Id, Membership, Node, Type},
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

struct EntryPolicy {
    paths: Vec<Id>,
    budgets: ReadBudgets,
}

impl EntryPolicy {
    fn from_graph(graph: &Graph, scope: Id) -> Option<Self> {
        let targets = [scope];
        let entry = read_limit_entry(graph, &targets)?;
        let Node::Function { params, .. } = &graph.nodes[&entry] else {
            unreachable!("validated candidate entry");
        };
        let mut paths: Vec<_> = params
            .iter()
            .copied()
            .filter(|id| matches!(graph.nodes[id], Node::Parameter { ty: Type::Path, .. }))
            .collect();
        paths.sort_unstable();
        Some(Self {
            paths,
            budgets: ReadBudgets::from_graph(graph, graph.executable_profile(&targets)),
        })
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

fn check_limits(policy: Option<&EntryPolicy>, limits: &[FileReadLimit]) -> ReadLimitReport {
    let mut items = Vec::with_capacity(limits.len());
    let (mut widened, mut unavailable) = (0, 0);
    for &expected in limits {
        let maximum = policy
            .filter(|policy| {
                expected
                    .parameter
                    .is_none_or(|path| policy.paths.binary_search(&path).is_ok())
            })
            .map(|policy| policy.budgets.maximum(&policy.paths, &expected));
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
    candidate: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    requirements: Vec<(Id, &Node)>,
) -> Vec<Row> {
    if requirements.is_empty() {
        return Vec::new();
    }
    let budget_policies: BTreeMap<_, _> = requirements
        .iter()
        .filter_map(|(_, node)| match node {
            Node::Requirement {
                file_read_limits: Some(_),
                targets,
                ..
            } => {
                let [target] = targets.as_slice() else {
                    return None;
                };
                Some(*target)
            }
            _ => None,
        })
        .collect::<std::collections::BTreeSet<_>>()
        .into_iter()
        .filter_map(|target| {
            EntryPolicy::from_graph(candidate, target).map(|entry| (target, entry))
        })
        .collect();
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
    let indexes = RuleIndexes {
        effects,
        calls: calls.as_ref(),
        budgets: &budget_policies,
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
    budgets: &'a BTreeMap<Id, EntryPolicy>,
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
        let policy = match targets.as_slice() {
            [target] => indexes.budgets.get(target),
            _ => None,
        };
        let observed = check_limits(policy, limits);
        if observed.widened != 0 {
            row.status = Status::Failed;
        } else if observed.unavailable != 0 {
            row.status = row.status.min(Status::NotRun);
        }
        row.read_limits = Some(observed);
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
