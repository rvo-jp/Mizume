//! Construct a result whose unique value is given by a retained equation.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{
        ApprovedPostcondition, FieldValue, Graph, Id, Node, Operator, PredicateArgument,
        predicate_arguments,
    },
    native::equivalence::supports_scalar_comparison,
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(crate) struct Completion {
    requirement: Id,
    function: Id,
    calculation: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
}

pub(crate) fn complete(graph: &mut Graph, requirement: Id) -> Outcome<Completion> {
    validate(graph)?;
    let unsupported = || {
        failure(
            "pinned_result_not_determined",
            requirement,
            "select a pinned result equality to a pure calculation called with observed inputs",
        )
    };
    let Some(Node::Requirement {
        retained: true,
        targets,
        postcondition: Some(condition),
        ..
    }) = graph.nodes.get(&requirement)
    else {
        return Err(unsupported());
    };
    let (
        ApprovedPostcondition::Pinned {
            pinned_predicate,
            observes,
        },
        [function],
    ) = (condition.as_ref(), targets.as_slice())
    else {
        return Err(unsupported());
    };
    let function = *function;
    let Node::Function {
        params,
        body,
        result,
        returns,
        ..
    } = &graph.nodes[&function]
    else {
        return Err(unsupported());
    };
    let (hole, returns) = (*result, *returns);
    if !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        || !matches!(&graph.nodes[result], Node::Hole { .. })
    {
        return Err(failure(
            "pinned_result_target_not_empty",
            function,
            "select an empty function with a result Hole",
        ));
    }
    let predicate = pinned_predicate.function;
    let Node::Function {
        params: rule_params,
        body,
        result,
        ..
    } = &graph.nodes[&predicate]
    else {
        return Err(unsupported());
    };
    let Node::Binary {
        op: Operator::Equal,
        left,
        right,
    } = &graph.nodes[result]
    else {
        return Err(unsupported());
    };
    if !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        || !supports_scalar_comparison(graph, predicate)
    {
        return Err(unsupported());
    }
    let bindings = predicate_arguments(graph, function, observes).ok_or_else(unsupported)?;
    let read = |id| -> Option<PredicateArgument> {
        let Node::Read { binding } = graph.nodes.get(&id)? else {
            return None;
        };
        bindings
            .get(rule_params.iter().position(|id| id == binding)?)
            .copied()
    };
    let output = |id| read(id).filter(|binding| binding.parameter.is_none());
    let (observed, expression) = match (output(*left), output(*right)) {
        (Some(result), None) => (result, *right),
        (None, Some(result)) => (result, *left),
        _ => return Err(unsupported()),
    };
    let Node::Call {
        function: calculation,
        args,
    } = &graph.nodes[&expression]
    else {
        return Err(unsupported());
    };
    let calculation = *calculation;
    let mut call = graph.nodes[&expression].clone();
    let mut trial = graph.clone();
    let mut mapped = BTreeMap::new();
    for argument in args.values() {
        let binding = read(argument).ok_or_else(unsupported)?;
        let parameter = params[binding.parameter.ok_or_else(unsupported)?];
        let read = insert_node(&mut trial, Node::Read { binding: parameter })?;
        let value = match binding.field {
            Some(field) => insert_node(&mut trial, Node::RecordGet { value: read, field })?,
            None => read,
        };
        mapped.insert(argument, value);
    }
    call.map_ids(|id| mapped.get(&id).copied().unwrap_or(id));
    let result = if let Some(field) = observed.field {
        let record = returns.record_id().expect("checked record projection");
        let from = frame_input(graph, function, field)?;
        let base = insert_node(&mut trial, Node::Read { binding: from })?;
        let value = insert_node(&mut trial, call)?;
        Node::RecordUpdate {
            record,
            base,
            fields: vec![FieldValue { field, value }],
        }
    } else {
        call
    };
    trial.nodes.insert(hole, result);
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement,
        function,
        calculation,
        field: observed.field,
    })
}

fn frame_input(graph: &Graph, function: Id, field: Id) -> Outcome<Id> {
    let mut bases = graph.nodes.values().filter_map(|node| {
        let Node::Requirement {
            targets,
            retained: true,
            postcondition: Some(condition),
            ..
        } = node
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
