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
    let unfinished: Vec<_> = approval
        .requirement_targets(graph)
        .expect("requirement node")
        .iter()
        .copied()
        .filter(|function| {
            matches!(&graph.nodes[function], Node::Function { result, .. }
                if matches!(&graph.nodes[result], Node::Hole { .. }))
        })
        .collect();
    let Some(&first) = unfinished.first() else {
        return Err(expected_hole(scope));
    };
    let mut trial = graph.clone();
    let (calculation, field, completed_fields) = match condition.as_ref() {
        ApprovedPostcondition::KeepsFields { keeps_fields } => {
            let mut total = BTreeMap::new();
            for &function in &unfinished {
                install_record(graph, &mut trial, function, keeps_fields, &mut total)?;
            }
            (None, None, Some(keeps_fields.except.len()))
        }
        condition => {
            let (_, equation, observes) = approved_equation(graph, condition)
                .filter(|(predicate, ..)| supports_scalar_comparison(graph, *predicate))
                .ok_or_else(|| unsupported(requirement))?;
            let mut field = None;
            for &function in &unfinished {
                field = install(
                    graph,
                    &mut trial,
                    function,
                    &equation,
                    observes,
                    requirement,
                )?;
            }
            (Some(equation.calculation), field, None)
        }
    };
    let scope = if matches!(&graph.nodes[&scope], Node::Module { .. }) {
        CompletedScope::Module {
            module: scope,
            completed_functions: unfinished.len(),
        }
    } else {
        CompletedScope::Function { function: first }
    };
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement,
        calculation,
        scope,
        field,
        completed_fields,
    })
}

fn approved_equation<'a>(
    graph: &'a Graph,
    condition: &'a ApprovedPostcondition,
) -> Option<(Id, ResultEquation<'a>, &'a [PredicateObservation])> {
    let ApprovedPostcondition::Pinned {
        pinned_predicate,
        observes,
    } = condition
    else {
        return None;
    };
    let predicate = pinned_predicate.function;
    Some((predicate, ResultEquation::read(graph, predicate)?, observes))
}

fn install_record(
    graph: &Graph,
    trial: &mut Graph,
    function: Id,
    frame: &RecordFrame,
    total: &mut BTreeMap<Id, bool>,
) -> Outcome<()> {
    let Node::Function {
        ref params, result, ..
    } = graph.nodes[&function]
    else {
        unreachable!("a checked frame selects a public function");
    };
    let (slot, record) =
        record_frame_input(graph, function, frame).expect("validated record frame");
    let base = Node::Read {
        binding: params[slot],
    };
    let updated = if frame.except.is_empty() {
        base
    } else {
        let equations = field_equations(graph, function, &frame.except, total);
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
                let call = build_call(trial, equation)?;
                let value = insert_node(trial, call)?;
                Ok(FieldValue { field, value })
            })
            .collect::<Outcome<Vec<_>>>()?;
        let base = insert_node(trial, base)?;
        Node::RecordUpdate {
            record,
            base,
            fields,
        }
    };
    trial.nodes.insert(result, updated);
    Ok(())
}

fn field_equations<'a>(
    graph: &'a Graph,
    function: Id,
    fields: &[Id],
    total: &mut BTreeMap<Id, bool>,
) -> BTreeMap<Id, BoundEquation<'a>> {
    let memberships = graph.function_memberships();
    let owner = memberships.get(&function).map(|owner| owner.module);
    let mut equations = BTreeMap::new();
    for condition in scoped_conditions(graph, function, owner) {
        let Some((predicate, equation, observes)) = approved_equation(graph, condition) else {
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
            && let std::collections::btree_map::Entry::Vacant(slot) = equations.entry(field)
            && *total
                .entry(predicate)
                .or_insert_with(|| supports_scalar_comparison(graph, predicate))
        {
            // Iteration gives function conditions priority over module conditions.
            // Commit checks the full scope, including any other equations.
            slot.insert(bound);
            if equations.len() == fields.len() {
                break;
            }
        }
    }
    equations
}

fn scoped_conditions(
    graph: &Graph,
    function: Id,
    owner: Option<Id>,
) -> impl Iterator<Item = &ApprovedPostcondition> {
    std::iter::once(function)
        .chain(owner)
        .flat_map(move |scope| {
            graph.incoming().to(scope).iter().filter_map(move |edge| {
                let Node::Requirement {
                    targets,
                    retained: true,
                    postcondition: Some(condition),
                    ..
                } = &graph.nodes[&edge.source]
                else {
                    return None;
                };
                (targets.as_slice() == [scope]).then_some(condition.as_ref())
            })
        })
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
    let owner = graph
        .function_memberships()
        .get(&function)
        .map(|owner| owner.module);
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("the checked target is a function");
    };
    let mut bases = scoped_conditions(graph, function, owner).filter_map(|condition| {
        let ApprovedPostcondition::KeepsFields { keeps_fields } = condition else {
            return None;
        };
        if keeps_fields.except.as_slice() != [field] {
            return None;
        }
        let (slot, _) = record_frame_input(graph, function, keeps_fields)?;
        Some(params[slot])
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
