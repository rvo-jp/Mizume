//! Complete a pure scalar function while retaining its approved return contract.
use super::{retain_result_equivalence, validate};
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

/// Fill selected i32 holes and retain all-input equivalence to an approved Git version.
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct IntegerHoles {
    function: Id,
    #[schemars(length(min = 1, max = MAX_HOLES))]
    holes: Vec<Id>,
    min: i32,
    max: i32,
    #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
    pub(crate) reference_commit: String,
}

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    reference_commit: String,
    requirement: Id,
    assignments: Vec<Assignment>,
    counterexamples: usize,
}

pub(crate) fn complete(
    draft: &mut Graph,
    approved: &Graph,
    spec: IntegerHoles,
    reference_commit: String,
) -> Outcome<(Completion, Vec<Id>)> {
    validate(draft)?;
    validate(approved)?;
    if !identity::keeps_old_numbers(approved, draft) {
        return Err(failure(
            "integer_holes_reference_identity_mismatch",
            spec.function,
            "use the same function allocation in the approved version and the current graph",
        ));
    }
    let (mut candidate, assignments, rounds) = fit_integer_holes(
        approved,
        draft,
        spec.function,
        &spec.holes,
        spec.min,
        spec.max,
    )?;
    let requirement = retain_result_equivalence(&mut candidate, spec.function, &reference_commit)?;
    let verified = native::verify(&candidate)?.passed_requirements_with_proofs(true)?;
    *draft = candidate;
    Ok((
        Completion {
            function: spec.function,
            reference_commit,
            requirement,
            assignments,
            counterexamples: rounds - 1,
        },
        verified,
    ))
}
