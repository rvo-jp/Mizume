//! Evaluate all retained proofs before verifying a commit, merge, or release.
use super::{alignment::AlignedBase, result_equivalence};
use crate::{
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    native::equivalence::Postcondition,
};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

#[derive(Default, Serialize)]
pub(crate) struct Verified {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_result_equivalence: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_postconditions: Vec<Id>,
}

#[derive(Serialize)]
pub(crate) struct Check {
    requirement: Id,
    function: Id,
    base_commit: String,
    base_predicate: Id,
    #[serde(flatten)]
    pub(crate) result: Postcondition,
}

pub(crate) fn has_checks(graph: &Graph) -> bool {
    graph.nodes.values().any(|node| {
        matches!(
            node,
            Node::Requirement {
                preserve_result_from: Some(_),
                ..
            } | Node::Requirement {
                postcondition: Some(_),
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
    result_equivalence::require_preserved(committed, candidate, revisions)?;
    for (&id, node) in &committed.nodes {
        if let Node::Requirement {
            postcondition: Some(prior),
            targets,
            ..
        } = node
            && !matches!(candidate.nodes.get(&id), Some(Node::Requirement {
                retained: true, postcondition: Some(current), targets: current_targets, ..
            }) if targets == current_targets && (prior == current || revisions.contains(&id)))
        {
            return Err(failure(
                "postcondition_requirement_changed",
                id,
                "retain the approved postcondition or select its revision in an approved release plan",
            ));
        }
    }
    Ok(())
}

pub(crate) fn verify(path: &Path, candidate: &Graph) -> Outcome<Verified> {
    let verified_result_equivalence = result_equivalence::verify(path, candidate)?;
    let verified_postconditions = check_postconditions(path, candidate, Selection::StopOnFailure)
        .into_iter()
        .map(|check| {
            let (code, message) = match check.result {
                Postcondition::Satisfied => return Ok(check.requirement),
                Postcondition::Violated { .. } => (
                    "postcondition_failed",
                    "a native input violates the approved postcondition",
                ),
                _ => (
                    "postcondition_unresolved",
                    "the approved postcondition could not be established",
                ),
            };
            let mut diagnostic = Diagnostic::new(code, check.requirement, message);
            diagnostic.postcondition = Some(Box::new(json!(check)));
            Err(vec![diagnostic])
        })
        .collect::<Outcome<_>>()?;
    Ok(Verified {
        verified_result_equivalence,
        verified_postconditions,
    })
}

#[derive(Clone, Copy)]
pub(crate) enum Selection {
    All,
    StopOnFailure,
    Function(Id),
}

pub(crate) fn check_postconditions(
    path: &Path,
    candidate: &Graph,
    selection: Selection,
) -> Vec<Check> {
    let mut baselines: BTreeMap<String, Result<AlignedBase, &'static str>> = BTreeMap::new();
    let mut checks = Vec::new();

    for (&requirement, node) in &candidate.nodes {
        let Node::Requirement {
            postcondition: Some(condition),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let [function] = targets.as_slice() else {
            unreachable!("validated postcondition has one target");
        };
        if matches!(selection, Selection::Function(wanted) if *function != wanted) {
            continue;
        }
        let commit = condition.commit.to_ascii_lowercase();
        let baseline = baselines
            .entry(commit.clone())
            .or_insert_with(|| result_equivalence::baseline(path, &commit, candidate));
        let result = match baseline {
            Ok(reference) => reference
                .postcondition(candidate, *function, condition.predicate)
                .unwrap_or(Postcondition::Inconclusive {
                    reason: "approved_predicate_unavailable",
                }),
            Err(reason) => Postcondition::Inconclusive { reason },
        };
        let failed = !matches!(result, Postcondition::Satisfied);
        checks.push(Check {
            requirement,
            function: *function,
            base_commit: commit,
            base_predicate: condition.predicate,
            result,
        });
        if failed && matches!(selection, Selection::StopOnFailure) {
            break;
        }
    }
    checks
}

pub(crate) fn postcondition_summary(checks: &[Check]) -> Value {
    let mut satisfied = 0;
    let mut violated = 0;
    let mut samples = Vec::new();
    for check in checks {
        match check.result {
            Postcondition::Satisfied => {
                satisfied += 1;
                continue;
            }
            Postcondition::Violated { .. } => violated += 1,
            _ => {}
        }
        if samples.len() < 4 {
            samples.push(check);
        }
    }
    json!({"total":checks.len(),"satisfied":satisfied,"violated":violated,
           "unresolved":checks.len()-satisfied-violated,"samples":samples})
}
