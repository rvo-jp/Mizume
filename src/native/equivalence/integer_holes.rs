//! Fit bounded integers in a pure expression using counterexamples to equivalence.
use super::{
    compare_scalar, is_public_function,
    shape::{Boundary, ValueShape},
    smt::{Domain, IntegerTemplate},
    solver::{self, Budget, Strategy},
};
use crate::{
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Literal, Node, ReturnValue, Type},
};
use serde::Serialize;
use std::{
    collections::BTreeSet,
    time::{Duration, Instant},
};

pub(crate) const MAX_HOLES: usize = 6;
const MAX_INPUTS: usize = 4;
const MAX_ROUNDS: usize = 32;
const SEARCH_TIME: Duration = Duration::from_secs(4);

#[derive(Serialize)]
pub(crate) struct Assignment {
    pub(crate) hole: Id,
    pub(crate) value: i32,
}

pub(crate) fn fit_integer_holes(
    approved: &Graph,
    draft: &Graph,
    function: Id,
    holes: &[Id],
    min: i32,
    max: i32,
) -> Outcome<(Graph, Vec<Assignment>, usize)> {
    let invalid = || {
        failure(
            "invalid_integer_holes",
            function,
            "select distinct i32 holes in one public scalar function and use an ordered value range",
        )
    };
    let scalar_signature = |graph| {
        Boundary::for_function(graph, function)
            .ok()
            .filter(|shape| {
                shape.params.len() <= MAX_INPUTS
                    && shape
                        .params
                        .iter()
                        .all(|value| matches!(value, ValueShape::Scalar(Type::I32)))
                    && matches!(shape.returns, ValueShape::Scalar(Type::I32))
            })
    };
    if !(1..=MAX_HOLES).contains(&holes.len())
        || min > max
        || holes.iter().collect::<BTreeSet<_>>().len() != holes.len()
        || !is_public_function(draft, function)
        || !is_public_function(approved, function)
        || scalar_signature(draft)
            .is_none_or(|candidate| scalar_signature(approved) != Some(candidate))
    {
        return Err(invalid());
    }
    let parents = draft.incoming();
    for &hole in holes {
        if !matches!(draft.nodes.get(&hole), Some(Node::Hole { ty: Type::I32 }))
            || !std::iter::successors(Some(hole), |&node| parents.parent(node))
                .any(|node| node == function)
        {
            return Err(invalid());
        }
    }
    let template = IntegerTemplate::lower(draft, function, holes)
        .map_err(|issue| failure("integer_holes_unsupported", issue.node, issue.reason))?;
    let values = Boundary {
        params: holes
            .iter()
            .map(|_| ValueShape::Scalar(Type::I32))
            .collect(),
        returns: ValueShape::Scalar(Type::I32),
    };
    let unresolved = |message| failure("integer_holes_unresolved", function, message);
    let mut examples = Vec::new();
    let start = Instant::now();
    for round in 1..=MAX_ROUNDS {
        if start.elapsed() >= SEARCH_TIME {
            break;
        }
        let query = template.query(&values, min, max, &examples);
        let Some(model) = solver::solve(
            query,
            &values,
            &[],
            Strategy::BitBlast,
            Budget::Verification,
        )
        .map_err(unresolved)?
        else {
            return Err(failure(
                "integer_holes_incompatible",
                function,
                "the specified values cannot reproduce the approved returns",
            ));
        };
        let assignments: Option<Vec<_>> = holes
            .iter()
            .zip(&model.inputs)
            .map(|(&hole, input)| {
                let Input::I32(value) = *input else {
                    return None;
                };
                (min..=max)
                    .contains(&value)
                    .then_some(Assignment { hole, value })
            })
            .collect();
        let assignments = assignments
            .filter(|items| items.len() == holes.len())
            .ok_or_else(|| unresolved("solver did not return every bounded integer"))?;
        let mut candidate = draft.clone();
        for assignment in &assignments {
            candidate.nodes.insert(
                assignment.hole,
                Node::I32 {
                    value: assignment.value,
                },
            );
        }
        match compare_scalar(
            (approved, function),
            (&candidate, function),
            Domain::All,
            Budget::Verification,
        ) {
            Ok(None) => return Ok((candidate, assignments, round)),
            Ok(Some(witness)) => {
                let point = match witness.outputs.as_slice() {
                    [
                        ReturnValue::Scalar(Literal::Integer(before)),
                        ReturnValue::Scalar(Literal::Integer(after)),
                    ] if before != after => *before,
                    _ => return Err(unresolved("expected a distinguishing integer result")),
                };
                let inputs: Option<Vec<_>> = witness
                    .inputs
                    .iter()
                    .map(|input| match *input {
                        Input::I32(value) => Some(value),
                        _ => None,
                    })
                    .collect();
                let inputs =
                    inputs.ok_or_else(|| unresolved("expected integer counterexample inputs"))?;
                if examples.iter().any(|(previous, _)| previous == &inputs) {
                    return Err(unresolved(
                        "the candidate did not satisfy an earlier example",
                    ));
                }
                examples.push((inputs, point));
            }
            Err(issue) => {
                let mut diagnostics = unresolved("could not compare the full input domain");
                diagnostics[0].result_equivalence = Some(Box::new(serde_json::json!(issue)));
                return Err(diagnostics);
            }
        }
    }
    Err(unresolved(
        "search budget ended before equivalence was established",
    ))
}
