//! Verify an independently approved predicate on a candidate's logical result.
mod determination;
use super::{
    is_public_function, replay,
    shape::{Boundary, ValueShape},
    smt::{self, AFTER, Unsupported},
    solver,
};
use crate::{
    check::record_frame_input,
    kernel::{Outcome, failure},
    model::{
        Graph, Id, Input, Literal, Node, PredicateArgument, PredicateObservation, RecordFrame,
        ReturnValue, Type, direct_result, predicate_arguments,
    },
};
pub(crate) use determination::DeterminationVerifier;
use serde::Serialize;
use std::fmt::Write;

#[derive(Clone, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub(crate) enum Postcondition {
    Satisfied,
    Violated {
        inputs: Vec<Input>,
        result: ReturnValue,
        #[serde(skip_serializing_if = "Option::is_none")]
        comparison: Option<Box<ComparedRun>>,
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

#[derive(Clone, Serialize)]
pub(crate) struct ComparedRun {
    inputs: Vec<Input>,
    result: ReturnValue,
}

pub(crate) fn matches_record_frame(graph: &Graph, function: Id, frame: &RecordFrame) -> bool {
    let Some((from, _)) = record_frame_input(graph, function, frame) else {
        return false;
    };
    let Some(Node::Function { params, .. }) = graph.nodes.get(&function) else {
        return false;
    };
    match direct_result(graph, function) {
        Some(Node::Read { binding }) => *binding == params[from],
        Some(Node::RecordUpdate { base, fields, .. }) => {
            matches!(graph.nodes.get(base), Some(Node::Read { binding }) if *binding == params[from])
                && fields
                    .iter()
                    .all(|field| frame.except.binary_search(&field.field).is_ok())
        }
        _ => false,
    }
}

pub(crate) fn verify_record_frame(
    graph: &Graph,
    function: Id,
    frame: &RecordFrame,
) -> Postcondition {
    let (from, record) =
        record_frame_input(graph, function, frame).expect("validated record frame");
    let signature = match Boundary::for_function(graph, function) {
        Ok(signature) => signature,
        Err(issue) => return unsupported("candidate", issue),
    };
    let retained: Vec<_> = graph
        .record_fields(record)
        .expect("validated record")
        .iter()
        .copied()
        .filter(|field| frame.except.binary_search(field).is_err())
        .collect();
    let query = match smt::record_frame_query(graph, function, &signature, from, &retained) {
        Ok(query) => query,
        Err(issue) => return unsupported("candidate", issue),
    };
    match solver::solve(
        query,
        &signature,
        &[(AFTER, &signature.returns)],
        solver::Strategy::Equality,
        solver::Purpose::Verification,
    ) {
        Ok(None) => Postcondition::Satisfied,
        Ok(Some(mut witness)) => {
            let result = witness.outputs.pop().expect("one requested record result");
            let (Input::Record { fields: prior, .. }, ReturnValue::Record { fields: after, .. }) =
                (&witness.inputs[from], &result)
            else {
                unreachable!("a checked record frame compares records");
            };
            if retained.iter().any(|field| prior[field] != after[field])
                && replay(graph, function, &witness.inputs, &result)
            {
                Postcondition::Violated {
                    inputs: witness.inputs,
                    result,
                    comparison: None,
                }
            } else {
                Postcondition::Inconclusive {
                    reason: "native_witness_not_confirmed",
                }
            }
        }
        Err(reason) => Postcondition::Inconclusive { reason },
    }
}

pub(crate) fn proves_postcondition_group(
    approved: &Graph,
    predicate: Id,
    candidate: &Graph,
    targets: &[Id],
) -> bool {
    let Some(&first) = targets.first() else {
        return false;
    };
    let (Ok(signature), Ok(rule)) = (
        Boundary::for_function(candidate, first),
        Boundary::for_function(approved, predicate),
    ) else {
        return false;
    };
    if !predicate_matches(&rule, &signature)
        || !is_public_function(approved, predicate)
        || targets
            .iter()
            .any(|&target| !is_public_function(candidate, target))
    {
        return false;
    }
    let Ok(query) =
        smt::postcondition_query(approved, predicate, candidate, targets, &signature, &[])
    else {
        return false;
    };
    matches!(
        solver::solve(
            query,
            &signature,
            &[],
            solver::Strategy::Postcondition,
            solver::Purpose::Verification,
        ),
        Ok(None)
    )
}

fn predicate_matches(predicate: &Boundary, target: &Boundary) -> bool {
    predicate.returns == ValueShape::Scalar(Type::Bool)
        && predicate.params.split_last() == Some((&target.returns, target.params.as_slice()))
}

pub(crate) fn verify_postcondition(
    approved: &Graph,
    predicate: Id,
    candidate: &Graph,
    target: Id,
) -> Outcome<Postcondition> {
    verify_relation(approved, predicate, candidate, target, &[])
}

pub(crate) fn verify_pinned_postcondition(
    graph: &Graph,
    predicate: Id,
    target: Id,
    observes: &[PredicateObservation],
) -> Outcome<Postcondition> {
    if observes.is_empty() {
        return verify_relation(graph, predicate, graph, target, &[]);
    }
    let inputs = predicate_arguments(graph, target, observes).ok_or_else(|| {
        failure(
            "invalid_postcondition_target",
            target,
            "select matching inputs and result fields",
        )
    })?;
    verify_relation(graph, predicate, graph, target, &inputs)
}

fn verify_relation(
    approved: &Graph,
    predicate: Id,
    candidate: &Graph,
    target: Id,
    observes: &[PredicateArgument],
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
    let matches = if observes.is_empty() {
        predicate_matches(&rules, &signature)
    } else {
        rules.returns == ValueShape::Scalar(Type::Bool)
            && rules
                .params
                .iter()
                .map(ValueShape::ty)
                .eq(observes.iter().map(|binding| binding.ty))
    };
    if !matches {
        return Ok(Postcondition::Unsupported {
            side: "predicate",
            node: predicate,
            reason: "postcondition_signature_mismatch",
        });
    }
    let query = match smt::postcondition_query(
        approved,
        predicate,
        candidate,
        &[target],
        &signature,
        observes,
    ) {
        Ok(query) => query,
        Err((side, issue)) => return Ok(unsupported(side, issue)),
    };
    let outputs = [(AFTER, &signature.returns)];
    let solve = |query, strategy| {
        solver::solve(
            query,
            &signature,
            &outputs,
            strategy,
            solver::Purpose::Verification,
        )
    };
    let projected = (observes.is_empty()
        && proves_byte_projection((candidate, target), (approved, predicate), &signature))
    .then(|| {
        let mut projected = query.clone();
        for argument in smt::arguments(&signature) {
            writeln!(projected, "(assert (bvule {argument} (_ bv255 32)))").unwrap();
        }
        solve(projected, solver::Strategy::BitBlast)
    });
    let outcome = match projected {
        Some(Ok(result)) => Ok(result),
        _ => match solve(query.clone(), solver::Strategy::Postcondition) {
            Err("solver_unknown") => solve(query, solver::Strategy::BitBlast),
            outcome => outcome,
        },
    };
    match outcome {
        Ok(None) => Ok(Postcondition::Satisfied),
        Ok(Some(model)) => {
            let [result]: [ReturnValue; 1] =
                model.outputs.try_into().expect("one requested output");
            let rule_input = rule_inputs(&model.inputs, &result, observes);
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
                    comparison: None,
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

fn rule_inputs(
    inputs: &[Input],
    result: &ReturnValue,
    observes: &[PredicateArgument],
) -> Vec<Input> {
    let result = Input::from(result.clone());
    if observes.is_empty() {
        return inputs.iter().cloned().chain([result]).collect();
    }
    observes
        .iter()
        .map(|binding| {
            let value = binding
                .parameter
                .map_or(&result, |position| &inputs[position]);
            match (binding.field, value) {
                (Some(field), Input::Record { fields, .. }) => fields[&field].clone().into(),
                (None, value) => value.clone(),
                _ => unreachable!("checked field binding requires a record"),
            }
        })
        .collect()
}

pub(super) fn proves_byte_projection(
    implementation: (&Graph, Id),
    predicate: (&Graph, Id),
    signature: &Boundary,
) -> bool {
    if !(2..=4).contains(&signature.params.len())
        || signature
            .params
            .iter()
            .any(|value| *value != ValueShape::Scalar(Type::I32))
    {
        return false;
    }
    let Some(query) = smt::byte_projection_query(implementation, predicate, signature.params.len())
    else {
        return false;
    };
    let empty = Boundary {
        params: Vec::new(),
        returns: ValueShape::Scalar(Type::I32),
        choices: Default::default(),
    };
    matches!(
        solver::solve(
            query,
            &empty,
            &[],
            solver::Strategy::BitBlast,
            solver::Purpose::Verification
        ),
        Ok(None)
    )
}

fn unsupported(side: &'static str, issue: Unsupported) -> Postcondition {
    Postcondition::Unsupported {
        side,
        node: issue.node,
        reason: issue.reason,
    }
}
