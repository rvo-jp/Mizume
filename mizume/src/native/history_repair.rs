mod preserve;
use super::{FunctionEvidence, Verification, snapshot_repair, verify, verify_with_evidence};
use crate::{
    check::validate,
    diagnostic::DistinguishingInputs,
    history::History,
    identity::keeps_old_numbers,
    kernel::{Failure, Outcome, failure, insert_node},
    model::{Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::{borrow::Cow, collections::BTreeSet, path::Path, sync::Arc};

const MAX_ANCESTORS: usize = 8;
pub(crate) const MAX_APPROVED_EXAMPLES: usize = 4;

#[derive(Serialize)]
pub(crate) struct Recovery {
    pub anchor_commit: String,
    reference_commit: String,
    inspected_snapshots: usize,
    pub snapshot_repair: snapshot_repair::Repair,
    verified_requirements: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    restored_c_binding: Option<RestoredCBinding>,
    #[serde(skip_serializing_if = "Option::is_none")]
    example_expectation_source: Option<&'static str>,
    #[serde(skip_serializing_if = "BTreeSet::is_empty")]
    reference_policies: BTreeSet<Id>,
}

#[derive(Serialize)]
struct RestoredCBinding {
    declaration: Id,
    symbol: String,
    previous_function: Id,
    restored_function: Id,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    reference_commit: String,
    example: Option<snapshot_repair::ReferenceExample>,
    examples: Option<Vec<snapshot_repair::ReferenceExample>>,
}

impl Approval {
    fn validate(&self, revision: Option<u32>) -> Outcome<ApprovedExamples<'_>> {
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
                .any(snapshot_repair::ReferenceExample::derived)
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

pub(crate) enum Instruction<'a> {
    Default,
    Retain(ApprovedExamples<'a>),
    PreserveReference(&'a str),
}

impl<'a> Instruction<'a> {
    pub(crate) fn validate(
        revision: Option<u32>,
        approval: Option<&'a Approval>,
        preserve_reference: Option<&'a str>,
    ) -> Outcome<Self> {
        match (approval, preserve_reference) {
            (None, None) => Ok(Self::Default),
            (Some(approval), None) => approval.validate(revision).map(Self::Retain),
            (None, Some(statement)) if !statement.trim().is_empty() => {
                Ok(Self::PreserveReference(statement))
            }
            _ => Err(failure(
                "invalid_recovery_policy",
                None,
                "give explicit examples or a nonempty statement for preserving the reference results",
            )),
        }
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

struct CheckedRepair {
    repair: snapshot_repair::Repair,
    passed: Vec<Id>,
    examples: Vec<(Id, Node)>,
    example_expectation_source: Option<&'static str>,
    reference_policies: BTreeSet<Id>,
}

pub(crate) fn propose(
    graph: &Graph,
    path: &Path,
    instruction: Instruction<'_>,
    current: &Verification<'_>,
    check_candidate: Option<&mut snapshot_repair::CheckCandidate<'_>>,
) -> Outcome<RecoveryPlan> {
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
                let checked = against_reference(
                    graph,
                    &reference,
                    current,
                    &commit,
                    instruction,
                    check_candidate,
                )
                .map_err(|diagnostics| note_reference(diagnostics, graph, &commit))?;
                let repair = checked.repair;
                let restored_c_binding = match repair.nodes() {
                    [id] => match (&graph.nodes[id], &reference.nodes[id]) {
                        (
                            Node::CExport {
                                function: previous, ..
                            },
                            Node::CExport {
                                symbol,
                                function: restored,
                                ..
                            },
                        ) => Some(RestoredCBinding {
                            declaration: *id,
                            symbol: symbol.clone(),
                            previous_function: *previous,
                            restored_function: *restored,
                        }),
                        _ => None,
                    },
                    _ => None,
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
                        verified_requirements: checked.passed,
                        restored_c_binding,
                        example_expectation_source: checked.example_expectation_source,
                        reference_policies: checked.reference_policies,
                    },
                    replacements,
                    examples: checked.examples,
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

fn against_reference(
    graph: &Graph,
    reference: &Graph,
    current: &Verification<'_>,
    commit: &str,
    instruction: Instruction<'_>,
    mut check_candidate: Option<&mut snapshot_repair::CheckCandidate<'_>>,
) -> Outcome<CheckedRepair> {
    let mut staged = Cow::Borrowed(graph);
    let mut ids = Vec::new();
    let mut using_reference = false;
    let mut reference_policies = BTreeSet::new();
    let explicit = match instruction {
        Instruction::Retain(approval) => {
            if commit != approval.reference_commit {
                return Err(failure(
                    "recovery_reference_changed",
                    None,
                    "the selected passing ancestor differs from the approved reference",
                ));
            }
            for choice in approval.examples {
                let example = snapshot_repair::chosen_example(graph, reference, choice)?;
                ids.push(insert_node(staged.to_mut(), example)?);
            }
            None
        }
        Instruction::PreserveReference(statement) => Some(statement),
        Instruction::Default => None,
    };
    let evidence =
        || FunctionEvidence::new(Arc::new(graph.clone()), current.function_observations());
    let mut previous = if ids.is_empty() { None } else { evidence() };
    let has_proofs = check_candidate.is_some();
    let mut prove = |trial: &Graph| {
        check_candidate
            .as_mut()
            .map_or(Ok(true), |check| check(trial))
    };
    let policies = preserve::stored_policies(&staged);
    let minimize_questions = explicit.is_none() && policies.is_empty();
    let filter = has_proofs.then_some(&mut prove as &mut snapshot_repair::CheckCandidate<'_>);
    let proposed = if ids.is_empty() {
        snapshot_repair::propose_against_passing(
            graph,
            reference,
            current,
            filter,
            minimize_questions,
        )
    } else {
        let augmented = verify_with_evidence(&staged, previous.as_ref())?;
        snapshot_repair::propose_against_passing(
            &staged,
            reference,
            &augmented,
            filter,
            minimize_questions,
        )
    };

    let (mut repair, passed) = match proposed {
        Ok(result) => result,
        Err(diagnostics) => {
            if !diagnostics
                .iter()
                .all(|item| item.code == "ambiguous_snapshot_repair")
            {
                return Err(diagnostics);
            }
            let resolution =
                preserve::resolve(&staged, reference, diagnostics, explicit, &policies)?;
            reference_policies = resolution.policies;
            using_reference = true;
            for example in resolution.examples {
                ids.push(insert_node(staged.to_mut(), example)?);
            }
            previous = previous.or_else(evidence);
            let augmented = verify_with_evidence(&staged, previous.as_ref())?;
            let filter =
                has_proofs.then_some(&mut prove as &mut snapshot_repair::CheckCandidate<'_>);
            snapshot_repair::propose_against_passing(
                &staged,
                reference,
                &augmented,
                filter,
                minimize_questions,
            )?
        }
    };
    repair.record_examples(&ids);
    let examples = ids
        .into_iter()
        .map(|id| (id, staged.nodes[&id].clone()))
        .collect();
    Ok(CheckedRepair {
        repair,
        passed,
        examples,
        example_expectation_source: using_reference.then_some("reference"),
        reference_policies,
    })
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
