//! Check superseded structural contracts and effective runtime read budgets.
use crate::{
    check::{CheckMode, PendingDelegation, analyze},
    diagnostic::Diagnostic,
    effects::PendingFileEffects,
    entry::ReadBudgets,
    model::{FileReadLimit, Graph, Id, Node, Type},
};
use serde::Serialize;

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
    entry: Id,
    paths: Vec<Id>,
    budgets: ReadBudgets,
}

impl EntryPolicy {
    fn from_graph(graph: &Graph) -> Option<Self> {
        let entry = graph.entry?;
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
            entry,
            paths,
            budgets: ReadBudgets::from_graph(graph),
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

fn check_limits(
    policy: Option<&EntryPolicy>,
    targets: &[Id],
    limits: &[FileReadLimit],
) -> ReadLimitReport {
    let policy = policy.filter(|policy| targets == [policy.entry]);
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

pub(super) fn run(candidate: &Graph, requirements: Vec<(Id, &Node)>) -> Vec<Row> {
    if requirements.is_empty() {
        return Vec::new();
    }
    let entry = requirements
        .iter()
        .any(|(_, node)| {
            matches!(
                node,
                Node::Requirement {
                    file_read_limits: Some(_),
                    ..
                }
            )
        })
        .then(|| EntryPolicy::from_graph(candidate))
        .flatten();
    let mut shadow = candidate.clone();
    shadow
        .nodes
        .retain(|_, node| !matches!(node, Node::Requirement { .. }));
    // The shadow is never persisted; metadata from removed requirement nodes
    // describes the original snapshot and is irrelevant to these checks.
    shadow.tracked_ids = None;
    if let Some(max) = requirements.iter().map(|(id, _)| id.0).max() {
        shadow.next_id = shadow.next_id.max(max + 1);
    }
    requirements
        .into_iter()
        .map(|(id, node)| check_one(&mut shadow, entry.as_ref(), id, node))
        .collect()
}

fn check_one(shadow: &mut Graph, entry: Option<&EntryPolicy>, id: Id, rule: &Node) -> Row {
    let Node::Requirement {
        delegation,
        allowed_file_effects,
        file_read_limits,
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
    if shadow.nodes.contains_key(&id) {
        row.status = Status::NotRun;
        row.diagnostics.push(Diagnostic::new(
            "review_identity_mismatch",
            id,
            "the candidate reuses this requirement's ID for a program node",
        ));
        return row;
    }
    if delegation.is_some() || allowed_file_effects.is_some() {
        check_structural(shadow, id, rule, &mut row);
    }
    if let Some(limits) = file_read_limits {
        let observed = check_limits(entry, targets, limits);
        if observed.widened != 0 {
            row.status = Status::Failed;
        } else if observed.unavailable != 0 {
            row.status = row.status.min(Status::NotRun);
        }
        row.read_limits = Some(observed);
    }
    row
}

fn check_structural(shadow: &mut Graph, id: Id, rule: &Node, row: &mut Row) {
    let Node::Requirement {
        delegation,
        allowed_file_effects,
        statement,
        targets,
        ..
    } = rule
    else {
        unreachable!("review selected an older retained requirement");
    };
    // Only the previously recorded structural clauses are installed. Current
    // expectations and unrelated contracts cannot mask or conflict with them.
    shadow.nodes.insert(
        id,
        Node::Requirement {
            retained: true,
            preserve_reference: false,
            delegation: delegation.clone(),
            allowed_file_effects: allowed_file_effects.clone(),
            file_read_limits: None,
            statement: statement.clone(),
            targets: targets.clone(),
            expected_result: None,
            substitute: None,
            exit_code: None,
            inputs: Vec::new(),
            files: None,
        },
    );
    let mut analysis = analyze(shadow, CheckMode::Validate);
    shadow.nodes.remove(&id);
    row.status = if analysis.diagnostics.iter().any(|item| {
        matches!(
            item.code,
            "delegation_mismatch" | "file_effect_not_allowed" | "file_path_not_allowed"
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
