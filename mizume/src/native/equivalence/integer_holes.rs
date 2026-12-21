//! Fit bounded integers in a pure function using counterexamples to its approved contract.
use super::{
    Equivalence, Postcondition, compare_results, compare_scalar, is_public_function,
    postcondition::proves_byte_projection,
    shape::{Boundary, ValueShape},
    smt::{Domain, IntegerExample, IntegerTemplate},
    solver::{self, Purpose, Strategy},
    verify_postcondition,
};
use crate::{
    kernel::{Outcome, failure},
    model::c_abi::c_export,
    model::{EdgeKind, Graph, Id, Input, Literal, Node, ReturnValue, Type},
};
use serde::Serialize;
use std::{
    collections::{BTreeSet, VecDeque},
    ops::RangeInclusive,
    time::{Duration, Instant},
};

pub(crate) const MAX_HOLES: usize = 6;
const MAX_INPUTS: usize = 4;
const MAX_ROUNDS: usize = 32;
const SEARCH_TIME: Duration = Duration::from_secs(4);
type ValidateAlternative<'a> = &'a dyn Fn(&Graph) -> Outcome<()>;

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
    bounds: RangeInclusive<i32>,
    predicate: Option<Id>,
    validate_alternatives: Option<ValidateAlternative<'_>>,
) -> Outcome<(Graph, Vec<Assignment>, usize)> {
    let invalid = || {
        failure(
            "invalid_integer_holes",
            function,
            "select distinct i32 holes in one public scalar function and use an ordered value range",
        )
    };
    let signature = Boundary::for_function(draft, function).map_err(|_| invalid())?;
    if !(1..=MAX_HOLES).contains(&holes.len())
        || bounds.is_empty()
        || holes.iter().collect::<BTreeSet<_>>().len() != holes.len()
        || !is_public_function(draft, function)
        || signature.params.len() > MAX_INPUTS
        || signature.returns != ValueShape::Scalar(Type::I32)
        || signature
            .params
            .iter()
            .any(|ty| *ty != ValueShape::Scalar(Type::I32))
    {
        return Err(invalid());
    }
    let reference = predicate.unwrap_or(function);
    let approved_signature = Boundary::for_function(approved, reference).ok();
    let matches = approved_signature.is_some_and(|contract| {
        if predicate.is_some() {
            contract.returns == ValueShape::Scalar(Type::Bool)
                && contract.params.split_last()
                    == Some((&signature.returns, signature.params.as_slice()))
        } else {
            contract == signature
        }
    });
    if !is_public_function(approved, reference) || !matches {
        if predicate.is_some() {
            return Err(failure(
                "invalid_integer_hole_predicate",
                reference,
                "select an approved public predicate taking the function inputs and its i32 result",
            ));
        }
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
    let mut examples = if predicate.is_some() {
        saved_examples(draft, function)
    } else {
        Vec::new()
    };
    let template = IntegerTemplate::lower(
        draft,
        function,
        holes,
        predicate.map(|rule| (approved, rule)),
        &mut examples,
    )
    .map_err(|issue| failure("integer_holes_unsupported", issue.node, issue.reason))?;
    let values = Boundary {
        params: holes
            .iter()
            .map(|_| ValueShape::Scalar(Type::I32))
            .collect(),
        returns: ValueShape::Scalar(Type::I32),
        choices: Default::default(),
    };
    let unresolved = |message| failure("integer_holes_unresolved", function, message);
    let initial_examples = examples.len();
    let validate_alternatives = validate_alternatives.filter(|_| predicate.is_some());
    let search_time = if validate_alternatives.is_some() {
        SEARCH_TIME * 2
    } else {
        SEARCH_TIME
    };
    let mut selected = None;
    let mut differing_results = None;
    let start = Instant::now();
    let mut project_bytes = holes.len() > 1
        && predicate.is_some_and(|predicate| {
            proves_byte_projection((draft, function), (approved, predicate), &signature)
        });
    for _ in 0..MAX_ROUNDS {
        if start.elapsed() >= search_time {
            break;
        }
        let query = |project_bytes: bool| {
            template.query(
                &values,
                *bounds.start(),
                *bounds.end(),
                &examples,
                differing_results.as_deref(),
                project_bytes.then_some((function, signature.params.len())),
            )
        };
        let solve_reference = || {
            solver::solve(
                query(false),
                &values,
                &[],
                Strategy::BitBlast,
                Purpose::Verification,
            )
        };
        let model = if project_bytes {
            solver::solve(
                query(true),
                &values,
                &[],
                Strategy::Quantified,
                Purpose::Verification,
            )
            .or_else(|_| {
                project_bytes = false;
                solve_reference()
            })
        } else {
            solve_reference()
        };
        let Some(model) = model.map_err(unresolved)? else {
            if let Some((graph, assignments)) = selected {
                return Ok((graph, assignments, examples.len() - initial_examples));
            }
            return Err(failure(
                "integer_holes_incompatible",
                function,
                if predicate.is_some() {
                    "the specified values cannot satisfy the approved predicate and saved examples"
                } else {
                    "the specified values cannot reproduce the approved returns"
                },
            ));
        };
        let assignments: Option<Vec<_>> = holes
            .iter()
            .zip(&model.inputs)
            .map(|(&hole, input)| {
                let Input::I32(value) = *input else {
                    return None;
                };
                bounds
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
        if let Some(example) = counterexample(approved, &candidate, function, predicate)? {
            if examples.contains(&example) {
                return Err(unresolved(
                    "the candidate did not satisfy an earlier example",
                ));
            }
            examples.push(example);
            continue;
        }
        let Some(validate) = validate_alternatives else {
            return Ok((candidate, assignments, examples.len() - initial_examples));
        };
        if let Some((first, _)) = selected {
            validate(&first)?;
            validate(&candidate)?;
            let witness = compare_results(&first, &candidate, function);
            if !matches!(witness, Equivalence::Different { .. }) {
                return Err(unresolved(
                    "could not reproduce two different results in native code",
                ));
            }
            let mut diagnostics = failure(
                "integer_holes_ambiguous",
                function,
                "choose the required result for the input or narrow the permitted values",
            );
            diagnostics[0].result_equivalence = Some(Box::new(serde_json::json!(witness)));
            return Err(diagnostics);
        }
        differing_results = Some(
            template
                .differing_results(&candidate, function, signature.params.len(), project_bytes)
                .map_err(|issue| unresolved(issue.reason))?,
        );
        selected = Some((candidate, assignments));
    }
    Err(unresolved(if selected.is_some() {
        "search budget ended before the permitted result was proven unique"
    } else {
        "search budget ended before the approved contract was established"
    }))
}

fn counterexample(
    approved: &Graph,
    candidate: &Graph,
    function: Id,
    predicate: Option<Id>,
) -> Outcome<Option<IntegerExample>> {
    let unresolved = |message| failure("integer_holes_unresolved", function, message);
    let (inputs, expected) = if let Some(predicate) = predicate {
        match verify_postcondition(approved, predicate, candidate, function)? {
            Postcondition::Satisfied => return Ok(None),
            Postcondition::Violated { inputs, .. } => (inputs, None),
            issue => {
                let mut diagnostics = unresolved("could not verify the approved predicate");
                diagnostics[0].postcondition = Some(Box::new(serde_json::json!(issue)));
                return Err(diagnostics);
            }
        }
    } else {
        match compare_scalar(
            (approved, function),
            (candidate, function),
            Domain::All,
            Purpose::Verification,
            None,
        ) {
            Ok(None) => return Ok(None),
            Ok(Some(witness)) => {
                let value = match witness.outputs.as_slice() {
                    [
                        ReturnValue::Scalar(Literal::Integer(before)),
                        ReturnValue::Scalar(Literal::Integer(after)),
                    ] if before != after => *before,
                    _ => return Err(unresolved("expected a distinguishing integer result")),
                };
                (witness.inputs, Some(value))
            }
            Err(issue) => {
                let mut diagnostics = unresolved("could not compare the full input domain");
                diagnostics[0].result_equivalence = Some(Box::new(serde_json::json!(issue)));
                return Err(diagnostics);
            }
        }
    };
    let inputs = scalar_inputs(&inputs)
        .ok_or_else(|| unresolved("expected integer counterexample inputs"))?;
    Ok(Some(IntegerExample {
        function,
        inputs,
        expected,
    }))
}

fn saved_examples(graph: &Graph, function: Id) -> Vec<IntegerExample> {
    let incoming = graph.incoming();
    let mut seen = BTreeSet::from([function]);
    let mut callers = VecDeque::from([function]);
    let mut examples = Vec::new();
    while let Some(function) = callers.pop_front() {
        let c_entries = incoming.to(function).iter().filter_map(|edge| {
            let (_, _, abi) = c_export(&graph.nodes[&edge.source])?;
            (edge.kind == EdgeKind::CExport
                && abi.result().is_none()
                && abi.public_layout().is_none()
                && abi.returns().graph_type() == Type::I32
                && abi
                    .params()
                    .all(|parameter| parameter.graph_type() == Type::I32))
            .then_some(edge.source)
        });
        for entry in std::iter::once(function).chain(c_entries) {
            for edge in incoming.to(entry) {
                let Node::Requirement {
                    targets,
                    inputs,
                    substitute: None,
                    expected_result: Some(ReturnValue::Scalar(Literal::Integer(value))),
                    ..
                } = &graph.nodes[&edge.source]
                else {
                    continue;
                };
                if targets.as_slice() != [entry] {
                    continue;
                }
                let Some(inputs) = scalar_inputs(inputs) else {
                    continue;
                };
                let example = IntegerExample {
                    function,
                    inputs,
                    expected: Some(*value),
                };
                if !examples.contains(&example) {
                    examples.push(example);
                    if examples.len() == MAX_ROUNDS {
                        return examples;
                    }
                }
            }
        }
        for edge in incoming
            .to(function)
            .iter()
            .filter(|edge| edge.kind == EdgeKind::Call)
        {
            let caller =
                std::iter::successors(incoming.parent(edge.source), |&id| incoming.parent(id))
                    .find(|id| matches!(graph.nodes.get(id), Some(Node::Function { .. })));
            if let Some(caller) = caller.filter(|&id| seen.insert(id)) {
                callers.push_back(caller);
            }
        }
    }
    examples
}

fn scalar_inputs(inputs: &[Input]) -> Option<Vec<i32>> {
    inputs
        .iter()
        .map(|input| match input {
            Input::I32(value) => Some(*value),
            _ => None,
        })
        .collect()
}
