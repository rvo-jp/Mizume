//! Construct a result whose unique value is given by a retained equation.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{
        ApprovedPostcondition, FieldValue, Graph, Id, Node, PredicateObservation, ResultEquation,
    },
    native::equivalence::supports_scalar_comparison,
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(crate) struct Completion {
    requirement: Id,
    calculation: Id,
    #[serde(flatten)]
    scope: CompletedScope,
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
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
    let (
        ApprovedPostcondition::Pinned {
            pinned_predicate,
            observes,
        },
        [scope],
    ) = (condition.as_ref(), targets.as_slice())
    else {
        return Err(unsupported(requirement));
    };
    let scope = *scope;
    let predicate = pinned_predicate.function;
    let equation = ResultEquation::read(graph, predicate)
        .filter(|_| supports_scalar_comparison(graph, predicate))
        .ok_or_else(|| unsupported(requirement))?;
    let mut unfinished = approval
        .requirement_targets(graph)
        .expect("requirement node")
        .iter()
        .copied()
        .filter(|function| {
            matches!(&graph.nodes[function], Node::Function { result, .. }
            if matches!(&graph.nodes[result], Node::Hole { .. }))
        });
    let first = unfinished.next().ok_or_else(|| {
        failure(
            "pinned_result_target_not_empty",
            scope,
            "select a scope with a public function containing a result Hole",
        )
    })?;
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
        calculation,
        scope,
        field,
    })
}

fn unsupported(requirement: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_not_determined",
        requirement,
        "select a pinned result equality to a pure calculation called with observed inputs",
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
    let mut call = Node::Call {
        function: equation.calculation,
        args: equation.arguments.clone(),
    };
    let mut mapped = BTreeMap::new();
    for argument in equation.arguments.values() {
        let input = &equation.inputs[&argument];
        let read = insert_node(
            trial,
            Node::Read {
                binding: input.parameter,
            },
        )?;
        let value = match input.field {
            Some(field) => insert_node(trial, Node::RecordGet { value: read, field })?,
            None => read,
        };
        mapped.insert(argument, value);
    }
    call.map_ids(|id| mapped.get(&id).copied().unwrap_or(id));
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
