//! Compare exact return values of an explicitly selected pure public function.
mod byte_fold;
pub(crate) use byte_fold::byte_update;
mod postcondition;
mod shape;

pub(crate) use postcondition::{Postcondition, verify_postcondition};
mod smt;
mod solver;

use crate::{
    diagnostic::Execution,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, ReturnValue},
    native::run_function_examples,
};
use serde::Serialize;

#[derive(Clone, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub(crate) enum Equivalence {
    Equivalent,
    Different {
        inputs: Vec<Input>,
        baseline_result: ReturnValue,
        candidate_result: ReturnValue,
    },
    Unsupported {
        side: &'static str,
        node: Id,
        reason: &'static str,
    },
    Inconclusive {
        reason: &'static str,
    },
}

pub(crate) fn compare(prior: &Graph, candidate: &Graph, target: Id) -> Outcome<Equivalence> {
    if !is_public_function(prior, target) || !is_public_function(candidate, target) {
        return Err(failure(
            "invalid_equivalence_target",
            target,
            "select the same public SPG function in both snapshots",
        ));
    }
    Ok(compare_results(prior, candidate, target))
}

/// Compare returns after the caller has established the function's scope.
pub(crate) fn compare_results(prior: &Graph, candidate: &Graph, target: Id) -> Equivalence {
    match comparison(prior, candidate, target) {
        Ok(None) => Equivalence::Equivalent,
        Ok(Some(model)) => {
            let [before, after]: [ReturnValue; 2] =
                model.outputs.try_into().expect("two requested outputs");
            if before != after
                && replay(prior, target, &model.inputs, &before)
                && replay(candidate, target, &model.inputs, &after)
            {
                Equivalence::Different {
                    inputs: model.inputs,
                    baseline_result: before,
                    candidate_result: after,
                }
            } else {
                Equivalence::Inconclusive {
                    reason: "native_witness_not_confirmed",
                }
            }
        }
        Err(result) => result,
    }
}

/// Equality for a shared helper needs no public boundary. If equivalence
/// cannot be established, the public checks still run.
pub(crate) fn proves_same_result(prior: &Graph, candidate: &Graph, target: Id) -> bool {
    matches!(comparison(prior, candidate, target), Ok(None))
}

fn comparison(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    let before_step = byte_update(prior, target).map(|update| update.step);
    let after_step = byte_update(candidate, target).map(|update| update.step);
    if let (Some(before), Some(after)) = (before_step, after_step) {
        // A single common seed and an identical traversal make equality of the
        // accumulator step an induction over the complete byte sequence.
        let model = compare_scalar((prior, before), (candidate, after), smt::Domain::ByteStep)?;
        return model
            .map(|mut witness| {
                if let [Input::I32(state), Input::I32(byte)] = witness.inputs.as_slice()
                    && let Ok(byte) = u8::try_from(*byte)
                {
                    // Every state is reachable as an initial seed.
                    witness.inputs = vec![Input::I32(*state), Input::Bytes([byte].into())];
                    Ok(witness)
                } else {
                    Err(Equivalence::Inconclusive {
                        reason: "unexpected_solver_model",
                    })
                }
            })
            .transpose();
    }
    if before_step.is_some() || after_step.is_some() {
        return Err(Equivalence::Unsupported {
            side: if before_step.is_some() {
                "candidate"
            } else {
                "baseline"
            },
            node: target,
            reason: "byte_traversal_not_supported",
        });
    }
    compare_scalar((prior, target), (candidate, target), smt::Domain::All)
}

fn compare_scalar(
    prior: (&Graph, Id),
    candidate: (&Graph, Id),
    domain: smt::Domain,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    let baseline = match shape::Boundary::for_function(prior.0, prior.1) {
        Ok(signature) => signature,
        Err(issue) => return Err(unsupported("baseline", issue)),
    };
    let signature = match shape::Boundary::for_function(candidate.0, candidate.1) {
        Ok(signature) => signature,
        Err(issue) => return Err(unsupported("candidate", issue)),
    };
    if baseline != signature {
        return Err(Equivalence::Unsupported {
            side: "candidate",
            reason: "different_signature",
            node: candidate.1,
        });
    }
    let (query, strategy) = match smt::query(prior, candidate, &signature, domain) {
        Ok(Some(query)) => query,
        Ok(None) => return Ok(None),
        Err((side, issue)) => return Err(unsupported(side, issue)),
    };
    solver::solve(
        query,
        &signature,
        &[
            (smt::BEFORE, &signature.returns),
            (smt::AFTER, &signature.returns),
        ],
        strategy,
    )
    .map_err(|reason| Equivalence::Inconclusive { reason })
}

fn is_public_function(graph: &Graph, id: Id) -> bool {
    graph
        .function_memberships()
        .get(&id)
        .is_some_and(|entry| entry.exported)
}

fn unsupported(side: &'static str, issue: smt::Unsupported) -> Equivalence {
    Equivalence::Unsupported {
        side,
        node: issue.node,
        reason: issue.reason,
    }
}

fn replay(graph: &Graph, target: Id, inputs: &[Input], expected: &ReturnValue) -> bool {
    run_function_examples(graph, None, &[(target, &[target], inputs, expected)], None).is_ok_and(
        |results| {
            matches!(results.as_slice(), [check] if check.passed
            && matches!(check.result.execution, Execution::Exited { code: 0 }))
        },
    )
}
