//! Verify an independently approved predicate on a candidate's logical result.
use super::{
    is_public_function, replay,
    shape::{Boundary, ValueShape},
    smt::{self, AFTER, Unsupported},
    solver,
};
use crate::{
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Literal, ReturnValue, Type},
};
use serde::Serialize;

#[derive(Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub(crate) enum Postcondition {
    Satisfied,
    Violated {
        inputs: Vec<Input>,
        result: ReturnValue,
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

pub(crate) fn verify_postcondition(
    approved: &Graph,
    predicate: Id,
    candidate: &Graph,
    target: Id,
) -> Outcome<Postcondition> {
    if !is_public_function(candidate, target) {
        return Err(failure(
            "invalid_postcondition_target",
            target,
            "select a public function in the candidate",
        ));
    }
    if !is_public_function(approved, predicate) {
        return Err(failure(
            "invalid_postcondition_predicate",
            predicate,
            "select a public predicate in the approved commit",
        ));
    }
    let signature = match Boundary::for_function(candidate, target) {
        Ok(signature) => signature,
        Err(issue) => return Ok(unsupported("candidate", issue)),
    };
    let rules = match Boundary::for_function(approved, predicate) {
        Ok(signature) => signature,
        Err(issue) => return Ok(unsupported("predicate", issue)),
    };
    if rules.returns != ValueShape::Scalar(Type::Bool)
        || rules.params.split_last() != Some((&signature.returns, signature.params.as_slice()))
    {
        return Ok(Postcondition::Unsupported {
            side: "predicate",
            node: predicate,
            reason: "postcondition_signature_mismatch",
        });
    }
    let query = match smt::postcondition_query(approved, predicate, candidate, target, &signature) {
        Ok(query) => query,
        Err((side, issue)) => return Ok(unsupported(side, issue)),
    };
    let outputs = [(AFTER, &signature.returns)];
    let outcome = match solver::solve(
        query.clone(),
        &signature,
        &outputs,
        solver::Strategy::Postcondition,
        solver::Purpose::Verification,
    ) {
        Err("solver_unknown") => solver::solve(
            query,
            &signature,
            &outputs,
            solver::Strategy::BitBlast,
            solver::Purpose::Verification,
        ),
        outcome => outcome,
    };
    match outcome {
        Ok(None) => Ok(Postcondition::Satisfied),
        Ok(Some(model)) => {
            let [result]: [ReturnValue; 1] =
                model.outputs.try_into().expect("one requested output");
            let mut rule_input = model.inputs.clone();
            rule_input.push(Input::from(result.clone()));
            if replay(candidate, target, &model.inputs, &result)
                && replay(
                    approved,
                    predicate,
                    &rule_input,
                    &Literal::Boolean(false).into(),
                )
            {
                Ok(Postcondition::Violated {
                    inputs: model.inputs,
                    result,
                })
            } else {
                Ok(Postcondition::Inconclusive {
                    reason: "native_witness_not_confirmed",
                })
            }
        }
        Err(reason) => Ok(Postcondition::Inconclusive { reason }),
    }
}

fn unsupported(side: &'static str, issue: Unsupported) -> Postcondition {
    Postcondition::Unsupported {
        side,
        node: issue.node,
        reason: issue.reason,
    }
}
