//! Evaluate all retained proofs before verifying a commit, merge, or release.
use super::{alignment::AlignedBase, result_equivalence};
use crate::{
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    library::same_function_slice,
    model::{Graph, Id, Node},
    native::equivalence::Postcondition,
};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
};

#[derive(Default, Serialize)]
pub(crate) struct Verified {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_result_equivalence: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_postconditions: Vec<Id>,
    #[serde(skip)]
    pub(crate) reused_result_equivalence: usize,
    #[serde(skip)]
    pub(crate) reused_postconditions: usize,
}

#[derive(Serialize)]
pub(crate) struct Check {
    requirement: Id,
    function: Id,
    base_commit: String,
    base_predicate: Id,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub(crate) reused: bool,
    #[serde(flatten)]
    pub(crate) result: Postcondition,
}

pub(crate) struct Evidence {
    graph: Arc<Graph>,
    equality: BTreeSet<(String, Id, Id)>,
    postconditions: BTreeSet<(String, Id, Id)>,
}

impl Evidence {
    pub(crate) fn new(
        graph: Arc<Graph>,
        equality: &[result_equivalence::Check],
        postconditions: &[Check],
    ) -> Option<Self> {
        let equality = equality
            .iter()
            .filter_map(result_equivalence::Check::evidence_key)
            .collect();
        let postconditions = postconditions
            .iter()
            .filter(|check| matches!(check.result, Postcondition::Satisfied))
            .map(|check| {
                (
                    check.base_commit.clone(),
                    check.base_predicate,
                    check.function,
                )
            })
            .collect();
        let evidence = Self {
            graph,
            equality,
            postconditions,
        };
        (!evidence.equality.is_empty() || !evidence.postconditions.is_empty()).then_some(evidence)
    }

    pub(super) fn equality(&self, key: &(String, Id, Id), candidate: &Graph) -> bool {
        self.equality.contains(key) && same_function_slice(&self.graph, candidate, key.2, None)
    }

    fn satisfies(&self, key: &(String, Id, Id), candidate: &Graph) -> bool {
        self.postconditions.contains(key)
            && same_function_slice(&self.graph, candidate, key.2, None)
    }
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

pub(crate) fn verify(
    path: &Path,
    candidate: &Graph,
    evidence: Option<&Evidence>,
) -> Outcome<Verified> {
    let equality = result_equivalence::check(
        path,
        candidate,
        result_equivalence::Selection::StopOnModuleFailure,
        evidence,
    );
    let verified_result_equivalence = result_equivalence::require(&equality)?;
    let postconditions = check_postconditions(path, candidate, Selection::StopOnFailure, evidence);
    let verified_postconditions = require_postconditions(&postconditions)?;
    Ok(Verified {
        verified_result_equivalence,
        verified_postconditions,
        reused_result_equivalence: equality.iter().filter(|check| check.reused).count(),
        reused_postconditions: postconditions.iter().filter(|check| check.reused).count(),
    })
}

pub(crate) fn require_postconditions(checks: &[Check]) -> Outcome<Vec<Id>> {
    checks
        .iter()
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
        .collect()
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
    evidence: Option<&Evidence>,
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
        let key = (commit.clone(), condition.predicate, *function);
        let reused =
            baseline.is_ok() && evidence.is_some_and(|prior| prior.satisfies(&key, candidate));
        let result = match baseline {
            Ok(_) if reused => Postcondition::Satisfied,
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
            reused,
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
