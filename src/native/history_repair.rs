use super::{FunctionEvidence, snapshot_repair, verify, verify_with_evidence};
use crate::{
    check::validate,
    diagnostic::DistinguishingInputs,
    history::History,
    identity::keeps_old_numbers,
    kernel::{Failure, Outcome, failure, insert_node},
    model::{Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::{path::Path, sync::Arc};

const MAX_ANCESTORS: usize = 8;
pub(crate) const MAX_APPROVED_EXAMPLES: usize = 4;

#[derive(Serialize)]
pub(crate) struct Recovery {
    pub anchor_commit: String,
    reference_commit: String,
    inspected_snapshots: usize,
    pub snapshot_repair: snapshot_repair::Repair,
    verified_requirements: Vec<Id>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    reference_commit: String,
    example: Option<snapshot_repair::ReferenceExample>,
    examples: Option<Vec<snapshot_repair::ReferenceExample>>,
}

impl Approval {
    pub(crate) fn validate(&self, revision: Option<u32>) -> Outcome<ApprovedExamples<'_>> {
        let examples = match (&self.example, &self.examples) {
            (Some(example), None) => std::slice::from_ref(example),
            (None, Some(examples)) if (2..=MAX_APPROVED_EXAMPLES).contains(&examples.len()) => {
                examples.as_slice()
            }
            _ => {
                return Err(failure(
                    "invalid_recovery_examples",
                    None,
                    "supply one example or an array of two to four examples",
                ));
            }
        };
        if revision.is_none()
            && examples
                .iter()
                .any(|example| example.with_argument.is_some())
        {
            return Err(failure(
                "missing_recovery_revision",
                None,
                "require the exact revision of the saved input used to generate the example",
            ));
        }
        Ok(ApprovedExamples {
            reference_commit: &self.reference_commit,
            examples,
        })
    }
}

pub(crate) struct ApprovedExamples<'a> {
    reference_commit: &'a str,
    examples: &'a [snapshot_repair::ReferenceExample],
}

pub(crate) struct RecoveryPlan {
    pub receipt: Recovery,
    pub replacements: Vec<(Id, Node)>,
    pub examples: Vec<(Id, Node)>,
}

pub(crate) fn propose(
    graph: &Graph,
    path: &Path,
    approval: Option<ApprovedExamples<'_>>,
) -> Outcome<RecoveryPlan> {
    let current = verify(graph)?;
    let failed: Vec<_> = current
        .function_checks
        .iter()
        .filter(|c| !c.passed)
        .map(|c| c.requirement)
        .collect();
    if failed.is_empty() {
        return Err(failure(
            "no_failing_function_example",
            None,
            "automatic recovery needs a failing saved public function example",
        ));
    }
    if !current.exited_normally() {
        return Err(inconclusive());
    }
    for &id in &failed {
        if !matches!(graph.nodes[&id], Node::Requirement { retained: true, .. }) {
            return Err(failure(
                "unretained_recovery_example",
                id,
                "confirm and retain the expected behavior before automatic recovery",
            ));
        }
    }

    let mut history = History::open(path, graph)?;
    let mut newer: Option<Graph> = None;
    let mut inspected = 0;
    while inspected < MAX_ANCESTORS {
        let Some((commit, reference)) = history.next()? else {
            break;
        };
        let successor = newer.as_ref().unwrap_or(graph);
        if &reference == successor {
            continue;
        }
        verify_lineage(&reference, successor)?;
        inspected += 1;
        if shares_failed_contract(graph, &reference, &failed)? {
            let prior = verify(&reference)?;
            if !prior.exited_normally() {
                return Err(inconclusive());
            }
            if prior.passed_requirements().is_ok() {
                // A selected passing reference is authoritative for this search.
                // Keep ambiguity and unsupported cases visible to the caller.
                let note_reference = |diagnostics| note_reference(diagnostics, graph, &commit);
                let (repair, passed, examples) = if let Some(approval) = approval {
                    if commit != approval.reference_commit {
                        return Err(failure(
                            "recovery_reference_changed",
                            None,
                            "the selected passing ancestor differs from the approved reference",
                        ));
                    }
                    let mut staged = graph.clone();
                    let ids = approval
                        .examples
                        .iter()
                        .map(|example| {
                            insert_node(
                                &mut staged,
                                snapshot_repair::chosen_example(graph, &reference, example)?,
                            )
                        })
                        .collect::<Outcome<Vec<_>>>()?;
                    let previous = FunctionEvidence::new(
                        Arc::new(graph.clone()),
                        current.function_observations(),
                    );
                    let augmented = verify_with_evidence(&staged, previous.as_ref())?;
                    let (mut repair, passed) =
                        snapshot_repair::propose_against_passing(&staged, &reference, &augmented)
                            .map_err(note_reference)?;
                    repair.record_examples(&ids);
                    let examples = ids
                        .into_iter()
                        .map(|id| (id, staged.nodes[&id].clone()))
                        .collect();
                    (repair, passed, examples)
                } else {
                    let (repair, passed) =
                        snapshot_repair::propose_against_passing(graph, &reference, &current)
                            .map_err(note_reference)?;
                    (repair, passed, Vec::new())
                };
                let replacements = repair
                    .nodes()
                    .iter()
                    .map(|&id| (id, reference.nodes[&id].clone()))
                    .collect();
                return Ok(RecoveryPlan {
                    receipt: Recovery {
                        anchor_commit: history.anchor().to_owned(),
                        reference_commit: commit,
                        inspected_snapshots: inspected,
                        snapshot_repair: repair,
                        verified_requirements: passed,
                    },
                    replacements,
                    examples,
                });
            }
        }
        newer = Some(reference);
    }

    Err(failure(
        "no_passing_recovery_reference",
        None,
        "no passing ancestor with a matching saved example in the recovery search range",
    ))
}

fn note_reference(mut diagnostics: Failure, graph: &Graph, commit: &str) -> Failure {
    for item in &mut diagnostics {
        if let Some(observed) = &item.distinguishing_example {
            match observed.input_source {
                DistinguishingInputs::Reference { .. } => {
                    item.recovery_reference = Some(commit.to_owned())
                }
                DistinguishingInputs::Derived {
                    from_requirement, ..
                } => {
                    if graph.nodes.contains_key(&from_requirement) {
                        item.recovery_reference = Some(commit.to_owned());
                    } else {
                        item.distinguishing_example = None;
                    }
                }
                DistinguishingInputs::Inline { .. } => {}
            }
        }
    }
    diagnostics
}

fn verify_lineage(reference: &Graph, successor: &Graph) -> Outcome<()> {
    validate(reference)?;
    if reference.revision >= successor.revision
        || reference.next_id > successor.next_id
        || !keeps_old_numbers(reference, successor)
        || successor
            .nodes
            .keys()
            .any(|id| id.0 < reference.next_id && !reference.nodes.contains_key(id))
    {
        return Err(failure(
            "invalid_repair_lineage",
            None,
            "history must preserve increasing revisions and avoid reusing deleted IDs",
        ));
    }
    Ok(())
}

fn shares_failed_contract(graph: &Graph, reference: &Graph, failed: &[Id]) -> Outcome<bool> {
    let mut shared = false;
    for &id in failed {
        match reference.nodes.get(&id) {
            Some(node) if node == &graph.nodes[&id] => shared = true,
            None if id.0 >= reference.next_id => {}
            _ => {
                return Err(failure(
                    "changed_recovery_contract",
                    id,
                    "a failing saved requirement changed across this history boundary",
                ));
            }
        }
    }
    Ok(shared)
}

fn inconclusive() -> crate::kernel::Failure {
    failure(
        "inconclusive_repair_trial",
        None,
        "a current or historical check did not exit normally",
    )
}
