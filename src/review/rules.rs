//! Check superseded static contracts in isolation using the program validator.
use crate::{
    check::{CheckMode, PendingDelegation, analyze},
    diagnostic::Diagnostic,
    effects::PendingFileEffects,
    model::{Graph, Id, Node},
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
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Passed,
    Failed,
    Pending,
    NotRun,
}

pub(super) fn run(candidate: &Graph, requirements: Vec<(Id, &Node)>) -> Vec<Row> {
    if requirements.is_empty() {
        return Vec::new();
    }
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
        .map(|(id, node)| check_one(&mut shadow, id, node))
        .collect()
}

fn check_one(shadow: &mut Graph, id: Id, rule: &Node) -> Row {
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
    let mut row = Row {
        id,
        status: Status::NotRun,
        diagnostics: Vec::new(),
        pending_delegations: Vec::new(),
        pending_file_effects: Vec::new(),
    };
    if shadow.nodes.contains_key(&id) {
        row.diagnostics.push(Diagnostic::new(
            "review_identity_mismatch",
            id,
            "the candidate reuses this requirement's ID for a program node",
        ));
        return row;
    }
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
    row
}
