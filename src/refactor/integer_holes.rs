//! Complete a pure scalar function while retaining its approved return contract.
use super::{retain_result_contract, validate};
use crate::{
    identity,
    kernel::{Outcome, failure},
    model::{Graph, Id},
    native::{
        self,
        equivalence::{Assignment, MAX_HOLES, fit_integer_holes},
    },
};
use serde::{Deserialize, Serialize};

/// Fill selected i32 holes and retain the approved all-input result contract.
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct IntegerHoles {
    pub(crate) function: Id,
    #[schemars(length(min = 1, max = MAX_HOLES))]
    holes: Vec<Id>,
    min: i32,
    max: i32,
    #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
    pub(crate) reference_commit: String,
    predicate: Option<Id>,
    /// Prove that all admissible assignments have the same result for every input.
    #[serde(default)]
    require_unique_result: bool,
}

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    reference_commit: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    predicate: Option<Id>,
    requirement: Id,
    assignments: Vec<Assignment>,
    counterexamples: usize,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    unique_result: bool,
}

pub(crate) fn complete(
    draft: &mut Graph,
    approved: &Graph,
    spec: IntegerHoles,
    reference_commit: String,
    verify_saved_proofs: impl Fn(&Graph) -> Outcome<()>,
) -> Outcome<(Completion, Vec<Id>)> {
    validate(draft)?;
    validate(approved)?;
    if !identity::keeps_old_numbers(approved, draft) {
        return Err(failure(
            "integer_holes_reference_identity_mismatch",
            spec.function,
            "use a current graph that preserves allocations from the approved version",
        ));
    }
    let check = |candidate: &Graph| {
        native::verify(candidate)?.passed_requirements_with_proofs(true)?;
        verify_saved_proofs(candidate)
    };
    let (mut candidate, assignments, counterexamples) = fit_integer_holes(
        approved,
        draft,
        spec.function,
        &spec.holes,
        spec.min..=spec.max,
        spec.predicate,
        spec.require_unique_result
            .then_some(&check as &dyn Fn(&Graph) -> Outcome<()>),
    )?;
    let requirement = retain_result_contract(
        &mut candidate,
        spec.function,
        &reference_commit,
        spec.predicate,
    )?;
    let verified = native::verify(&candidate)?.passed_requirements_with_proofs(true)?;
    *draft = candidate;
    Ok((
        Completion {
            function: spec.function,
            reference_commit,
            predicate: spec.predicate,
            requirement,
            assignments,
            counterexamples,
            unique_result: spec.require_unique_result,
        },
        verified,
    ))
}
