//! Construct a result whose unique value is given by a retained equation.
use crate::{
    check::{can_call, record_frame_input, validate},
    kernel::{Outcome, failure, insert_node},
    model::{
        ApprovedPostcondition, BoundEquation, FieldValue, Graph, Id, Node, PredicateObservation,
        RecordFrame, ResultEquation,
    },
    native::equivalence::supports_scalar_comparison,
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(crate) struct Completion {
    requirement: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    calculation: Option<Id>,
    #[serde(flatten)]
    scope: CompletedScope,
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    completed_fields: Option<usize>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum CompletedScope {
    Function {
        function: Id,
    },
    Module {
        module: Id,
        completed_functions: usize,
    },
}

pub(crate) fn complete(graph: &mut Graph, requirement: Id) -> Outcome<Completion> {
    validate(graph)?;
    let approval = graph
        .nodes
        .get(&requirement)
        .ok_or_else(|| unsupported(requirement))?;
    let Node::Requirement {
        retained: true,
        targets,
        postcondition: Some(condition),
        ..
    } = approval
    else {
        return Err(unsupported(requirement));
    };
    let &[scope] = targets.as_slice() else {
        return Err(unsupported(requirement));
    };
    if let ApprovedPostcondition::KeepsFields { keeps_fields } = condition.as_ref() {
        let (trial, completion) = prepare_record(graph, scope, requirement, keeps_fields)?;
        *graph = trial;
        return Ok(completion);
    }
    let (equation, observes) =
        approved_equation(graph, condition).ok_or_else(|| unsupported(requirement))?;
    let mut unfinished = approval
        .requirement_targets(graph)
        .expect("requirement node")
        .iter()
        .copied()
        .filter(|function| {
            matches!(&graph.nodes[function], Node::Function { result, .. }
            if matches!(&graph.nodes[result], Node::Hole { .. }))
        });
    let first = unfinished.next().ok_or_else(|| expected_hole(scope))?;
    let mut trial = graph.clone();
    let field = install(graph, &mut trial, first, &equation, observes, requirement)?;
    let mut completed_functions = 1;
    for function in unfinished {
        install(
            graph,
            &mut trial,
            function,
            &equation,
            observes,
            requirement,
        )?;
        completed_functions += 1;
    }
    let scope = if matches!(&graph.nodes[&scope], Node::Module { .. }) {
        CompletedScope::Module {
            module: scope,
            completed_functions,
        }
    } else {
        CompletedScope::Function { function: first }
    };
    let calculation = equation.calculation;
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement,
        calculation: Some(calculation),
        scope,
        field,
        completed_fields: None,
    })
}

fn approved_equation<'a>(
    graph: &'a Graph,
    condition: &'a ApprovedPostcondition,
) -> Option<(ResultEquation<'a>, &'a [PredicateObservation])> {
    let ApprovedPostcondition::Pinned {
        pinned_predicate,
        observes,
    } = condition
    else {
        return None;
    };
    let predicate = pinned_predicate.function;
    let equation = ResultEquation::read(graph, predicate)?;
    supports_scalar_comparison(graph, predicate).then_some((equation, observes))
}

fn prepare_record(
    graph: &Graph,
    function: Id,
    requirement: Id,
    frame: &RecordFrame,
) -> Outcome<(Graph, Completion)> {
    let Node::Function { result, .. } = graph.nodes[&function] else {
        unreachable!("a checked frame selects a public function");
    };
    if !matches!(graph.nodes[&result], Node::Hole { .. }) {
        return Err(expected_hole(function));
    }
    let (_, record) = record_frame_input(graph, function, frame).expect("validated record frame");
    let mut trial = graph.clone();
    let base = Node::Read {
        binding: frame.from,
    };
    let updated = if frame.except.is_empty() {
        base
    } else {
        let equations = field_equations(graph, function, &frame.except);
        let fields = frame
            .except
            .iter()
            .map(|&field| {
                let equation = equations.get(&field).ok_or_else(|| {
                failure(
                    "pinned_result_field_unresolved",
                    field,
                    "retain a pinned equation with a callable calculation for this result field",
                )
            })?;
                let call = build_call(&mut trial, equation)?;
                let value = insert_node(&mut trial, call)?;
                Ok(FieldValue { field, value })
            })
            .collect::<Outcome<Vec<_>>>()?;
        let base = insert_node(&mut trial, base)?;
        Node::RecordUpdate {
            record,
            base,
            fields,
        }
    };
    trial.nodes.insert(result, updated);
    validate(&trial)?;
    Ok((
        trial,
        Completion {
            requirement,
            calculation: None,
            scope: CompletedScope::Function { function },
            field: None,
            completed_fields: Some(frame.except.len()),
        },
    ))
}

fn field_equations<'a>(
    graph: &'a Graph,
    function: Id,
    fields: &[Id],
) -> BTreeMap<Id, BoundEquation<'a>> {
    let memberships = graph.function_memberships();
    let owner = memberships.get(&function).map(|owner| owner.module);
    let mut equations = BTreeMap::new();
    for scope in std::iter::once(function).chain(owner) {
        for edge in graph.incoming().to(scope) {
            let Node::Requirement {
                targets,
                retained: true,
                postcondition: Some(condition),
                ..
            } = &graph.nodes[&edge.source]
            else {
                continue;
            };
            if targets.as_slice() != [scope] {
                continue;
            }
            let Some((equation, observes)) = approved_equation(graph, condition) else {
                continue;
            };
            if !can_call(&memberships, owner, equation.calculation) {
                continue;
            }
            let Some(bound) = equation.bind(graph, function, observes) else {
                continue;
            };
            if let Some(field) = bound.field
                && fields.binary_search(&field).is_ok()
            {
                // Prefer a function's own equation. Commit checks the full scope,
                // including other equations for the same field.
                equations.entry(field).or_insert(bound);
            }
        }
    }
    equations
}

fn expected_hole(scope: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_target_not_empty",
        scope,
        "select a scope with a public function containing a result Hole",
    )
}

fn unsupported(requirement: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_not_determined",
        requirement,
        "select a record frame or a pinned equality to a pure calculation called with observed inputs",
    )
}

fn install(
    graph: &Graph,
    trial: &mut Graph,
    function: Id,
    equation: &ResultEquation<'_>,
    observes: &[PredicateObservation],
    requirement: Id,
) -> Outcome<Option<Id>> {
    let Node::Function {
        result: hole,
        returns,
        ..
    } = &graph.nodes[&function]
    else {
        unreachable!("a checked obligation selects public functions");
    };
    let equation = equation
        .bind(graph, function, observes)
        .ok_or_else(|| unsupported(requirement))?;
    let call = build_call(trial, &equation)?;
    let result = if let Some(field) = equation.field {
        let record = returns.record_id().expect("checked record projection");
        let from = frame_input(graph, function, field)?;
        let base = insert_node(trial, Node::Read { binding: from })?;
        let value = insert_node(trial, call)?;
        Node::RecordUpdate {
            record,
            base,
            fields: vec![FieldValue { field, value }],
        }
    } else {
        call
    };
    trial.nodes.insert(*hole, result);
    Ok(equation.field)
}

fn build_call(trial: &mut Graph, equation: &BoundEquation<'_>) -> Outcome<Node> {
    equation.build_call(|input| {
        let read = insert_node(
            trial,
            Node::Read {
                binding: input.parameter,
            },
        )?;
        match input.field {
            Some(field) => insert_node(trial, Node::RecordGet { value: read, field }),
            None => Ok(read),
        }
    })
}

fn frame_input(graph: &Graph, function: Id, field: Id) -> Outcome<Id> {
    let mut bases = graph.incoming().to(function).iter().filter_map(|edge| {
        let Node::Requirement {
            targets,
            retained: true,
            postcondition: Some(condition),
            ..
        } = &graph.nodes[&edge.source]
        else {
            return None;
        };
        let ApprovedPostcondition::KeepsFields { keeps_fields } = condition.as_ref() else {
            return None;
        };
        (targets.as_slice() == [function] && keeps_fields.except.as_slice() == [field])
            .then_some(keeps_fields.from)
    });
    if let Some(first) = bases.next()
        && bases.all(|base| base == first)
    {
        return Ok(first);
    }
    Err(failure(
        "pinned_result_frame_needed",
        function,
        "retain one unambiguous input record as the source for all other result fields",
    ))
}
