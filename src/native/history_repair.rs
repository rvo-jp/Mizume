use super::{FunctionEvidence, snapshot_repair, verify, verify_with_evidence};
use crate::{
    check::validate,
    diagnostic::DistinguishingInputs,
    history::History,
    identity::keeps_old_numbers,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::{path::Path, sync::Arc};

const MAX_ANCESTORS: usize = 8;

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
    example: snapshot_repair::ReferenceExample,
}

impl Approval {
    pub(crate) fn derived(&self) -> bool {
        self.example.with_argument.is_some()
    }
}

pub(crate) struct RecoveryPlan {
    pub receipt: Recovery,
    pub replacements: Vec<(Id, Node)>,
    pub example: Option<Node>,
}

pub(crate) fn propose(
    graph: &Graph,
    path: &Path,
    approval: Option<&Approval>,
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
                let (repair, passed, example) = if let Some(approval) = approval {
                    if commit != approval.reference_commit {
                        return Err(failure(
                            "recovery_reference_changed",
                            None,
                            "the selected passing ancestor differs from the approved reference",
                        ));
                    }
                    let mut staged = graph.clone();
                    let id =
                        snapshot_repair::stage_example(&mut staged, &reference, &approval.example)?;
                    let previous = FunctionEvidence::new(
                        Arc::new(graph.clone()),
                        current.function_observations(),
                    );
                    let augmented = verify_with_evidence(&staged, previous.as_ref())?;
                    let (mut repair, passed) =
                        snapshot_repair::propose_against_passing(&staged, &reference, &augmented)?;
                    repair.retained_example = Some(id);
                    (repair, passed, Some(staged.nodes[&id].clone()))
                } else {
                    let (repair, passed) =
                        snapshot_repair::propose_against_passing(graph, &reference, &current)
                            .map_err(|mut diagnostics| {
                                for item in &mut diagnostics {
                                    if item.distinguishing_example.as_ref().is_some_and(
                                        |observed| {
                                            matches!(
                                                observed.input_source,
                                                DistinguishingInputs::Reference { .. }
                                                    | DistinguishingInputs::Derived { .. }
                                            )
                                        },
                                    ) {
                                        item.recovery_reference = Some(commit.clone());
                                    }
                                }
                                diagnostics
                            })?;
                    (repair, passed, None)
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
                    example,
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
