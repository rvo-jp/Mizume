//! Check retained output equivalence against the exact approved revisions.
use super::alignment::AlignedBase;
use crate::{
    check::validate,
    diagnostic::Diagnostic,
    history,
    kernel::Outcome,
    model::{Graph, Id, Node},
    native::equivalence::Equivalence,
};
use serde::Serialize;
use serde_json::json;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

#[derive(Serialize)]
pub(crate) struct Check {
    requirement: Id,
    function: Id,
    base_commit: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    base_function: Option<Id>,
    #[serde(flatten)]
    pub(crate) result: Equivalence,
}

fn baseline(path: &Path, commit: &str, candidate: &Graph) -> Result<AlignedBase, &'static str> {
    let (_, graph) =
        history::snapshot_at(path, commit).map_err(|_| "approved_snapshot_unavailable")?;
    validate(&graph).map_err(|_| "invalid_approved_snapshot")?;
    AlignedBase::prepare(graph, candidate).map_err(|_| "unrelated_approved_snapshot")
}

pub(crate) fn has_checks(graph: &Graph) -> bool {
    graph.nodes.values().any(|node| {
        matches!(
            node,
            Node::Requirement {
                preserve_result_from: Some(_),
                ..
            }
        )
    })
}

pub(crate) fn require_preserved(
    committed: &Graph,
    candidate: &Graph,
    revisions: &BTreeSet<Id>,
) -> Outcome<()> {
    for (&id, node) in &committed.nodes {
        if let Node::Requirement {
            preserve_result_from: Some(prior),
            targets,
            ..
        } = node
            && !matches!(candidate.nodes.get(&id), Some(Node::Requirement {
                retained: true, preserve_result_from: Some(current), targets: current_targets, ..
            }) if targets == current_targets && (prior.eq_ignore_ascii_case(current) || revisions.contains(&id)))
        {
            return Err(crate::kernel::failure(
                "result_equivalence_requirement_changed",
                id,
                "retain the approved result requirement or select a revised condition in an approved release plan",
            ));
        }
    }
    Ok(())
}

pub(crate) fn check(path: &Path, candidate: &Graph, only: Option<Id>) -> Vec<Check> {
    let mut baselines = BTreeMap::new();
    let mut observations = BTreeMap::new();
    let mut checks = Vec::new();
    for (&requirement, node) in &candidate.nodes {
        let Node::Requirement {
            preserve_result_from: Some(commit),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let &[function] = targets.as_slice() else {
            unreachable!("result equivalence refers to one validated public function");
        };
        if only.is_some_and(|wanted| function != wanted) {
            continue;
        }
        let commit = commit.to_ascii_lowercase();
        let (base_function, result) = observations
            .entry((commit.clone(), function))
            .or_insert_with(|| {
                let reference = baselines
                    .entry(commit.clone())
                    .or_insert_with(|| baseline(path, &commit, candidate));
                match reference {
                    Ok(aligned) => match aligned.equivalence(candidate, function) {
                        Ok((prior, result)) => (Some(prior), result),
                        Err(_) => (
                            None,
                            Equivalence::Inconclusive {
                                reason: "required_function_unavailable",
                            },
                        ),
                    },
                    Err(reason) => (None, Equivalence::Inconclusive { reason }),
                }
            });
        checks.push(Check {
            requirement,
            function,
            base_commit: commit,
            base_function: *base_function,
            result: result.clone(),
        });
    }
    checks
}

pub(crate) fn summary(checks: &[Check]) -> serde_json::Value {
    let mut equivalent = 0;
    let mut different = 0;
    let mut samples = Vec::new();
    for check in checks {
        match check.result {
            Equivalence::Equivalent => {
                equivalent += 1;
                continue;
            }
            Equivalence::Different { .. } => different += 1,
            _ => {}
        }
        if samples.len() < 4 {
            samples.push(check);
        }
    }
    json!({"total":checks.len(),"equivalent":equivalent,"different":different,
           "unresolved":checks.len()-equivalent-different,"samples":samples})
}

pub(crate) fn require(checks: Vec<Check>) -> Outcome<Vec<Id>> {
    let mut passed = Vec::with_capacity(checks.len());
    let mut diagnostics = Vec::new();
    for check in checks {
        let (code, message) = match check.result {
            Equivalence::Equivalent => {
                passed.push(check.requirement);
                continue;
            }
            Equivalence::Different { .. } => (
                "result_equivalence_failed",
                "a native input distinguishes the candidate from the approved result",
            ),
            _ => (
                "result_equivalence_unresolved",
                "the required equivalence could not be established",
            ),
        };
        let mut diagnostic = Diagnostic::new(code, check.requirement, message);
        diagnostic.result_equivalence = Some(Box::new(json!(check)));
        diagnostics.push(diagnostic);
    }
    if diagnostics.is_empty() {
        Ok(passed)
    } else {
        Err(diagnostics)
    }
}
