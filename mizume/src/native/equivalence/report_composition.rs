//! Prove a seeded report by induction over the ordered octets.
use super::{Equivalence, Purpose, compare_scalar, smt::Domain, solver::Counterexample};
use crate::{
    check::byte_report::{Readout, Report},
    model::{Graph, Id, Type},
};

/// The reports share a state transition when their initial states match and
/// their updates agree for every state and every octet. If a transition
/// differs, its state may be unreachable from the fixed seed.
pub(super) fn prove(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    field: Option<(Id, Type)>,
) -> Option<Result<(), Equivalence>> {
    let before = Report::from_view(prior, target)?;
    let after = Report::from_view(candidate, target)?;
    let initializers = (
        before.shared_initializer(prior)?,
        after.shared_initializer(candidate)?,
    );
    let finalizers = match (before.readout, after.readout) {
        (Readout::State, Readout::State) => None,
        (Readout::Field(left), Readout::Field(right)) if left == right => None,
        (Readout::Finalizer(left), Readout::Finalizer(right)) => Some((left, right)),
        _ => return None,
    };

    let equivalent_component = |(left, right), projection| {
        require_equal(compare_scalar(
            (prior, left),
            (candidate, right),
            Domain::All,
            Purpose::Verification,
            projection,
        ))
    };
    Some((|| {
        equivalent_component(initializers, None)?;
        require_equal(compare_scalar(
            (prior, before.update.step),
            (candidate, after.update.step),
            Domain::BytesAfterSeed,
            Purpose::Verification,
            None,
        ))?;
        if let Some(finalizers) = finalizers {
            equivalent_component(finalizers, field)?;
        }
        Ok(())
    })())
}

fn require_equal(proof: Result<Option<Counterexample>, Equivalence>) -> Result<(), Equivalence> {
    match proof? {
        None => Ok(()),
        Some(_) => Err(Equivalence::Inconclusive {
            reason: "unproved_fold_composition",
        }),
    }
}
