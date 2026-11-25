//! Compare exact return values of an explicitly selected pure public function.
mod shape;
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
    let export = |graph: &Graph, target| {
        graph
            .function_memberships()
            .get(&target)
            .is_some_and(|entry| entry.exported)
    };
    if !export(prior, target) || !export(candidate, target) {
        return Err(failure(
            "invalid_equivalence_target",
            target,
            "select the same public SPG function in both snapshots",
        ));
    }
    let baseline = match shape::Boundary::for_function(prior, target) {
        Ok(signature) => signature,
        Err(issue) => return Ok(unsupported("baseline", issue)),
    };
    let signature = match shape::Boundary::for_function(candidate, target) {
        Ok(signature) => signature,
        Err(issue) => return Ok(unsupported("candidate", issue)),
    };
    if baseline != signature {
        return Ok(Equivalence::Unsupported {
            side: "candidate",
            reason: "different_signature",
            node: target,
        });
    }
    let query = match smt::query(prior, candidate, target, &signature) {
        Ok(query) => query,
        Err((side, issue)) => return Ok(unsupported(side, issue)),
    };
    match solver::solve(query, &signature) {
        Ok(solver::Answer::Equal) => Ok(Equivalence::Equivalent),
        Ok(solver::Answer::Distinct {
            inputs,
            before,
            after,
        }) => {
            if replay(prior, target, &inputs, &before) && replay(candidate, target, &inputs, &after)
            {
                Ok(Equivalence::Different {
                    inputs,
                    baseline_result: before,
                    candidate_result: after,
                })
            } else {
                Ok(Equivalence::Inconclusive {
                    reason: "native_witness_not_confirmed",
                })
            }
        }
        Err(reason) => Ok(Equivalence::Inconclusive { reason }),
    }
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
