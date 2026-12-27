//! Validate inputs and observations independently of their wire encoding.
use super::signature_matches;
use crate::model::{
    Graph, Id, Input, Literal, Membership, Node, ReturnValue, SumLiteral, Type, c_abi,
};
use std::collections::BTreeMap;

fn exposes_value_layout(graph: &Graph, ty: Type) -> bool {
    !matches!(ty, Type::Record(record) if graph.opaque_record_owner(record).is_some())
}

pub(crate) fn example_target_matches(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    target: Id,
    returns: Type,
    inputs: &[Input],
) -> bool {
    if !exposes_value_layout(graph, returns) || !saved_inputs_compatible(graph, inputs) {
        return false;
    }
    if let Some((_, _, signature)) = graph.nodes.get(&target).and_then(c_abi::c_export) {
        return signature.graph_returns() == returns
            && signature
                .params()
                .map(|param| param.graph_type())
                .eq(inputs.iter().map(Input::ty));
    }
    memberships
        .get(&target)
        .is_some_and(|member| member.exported)
        && signature_matches(graph, target, returns, inputs.iter().map(Input::ty))
}

pub(crate) fn same_example_signature(graph: &Graph, original: Id, replacement: Id) -> bool {
    let Some(Node::Function {
        params, returns, ..
    }) = graph.nodes.get(&original)
    else {
        return false;
    };
    let types = params
        .iter()
        .map(|p| match graph.nodes.get(p) {
            Some(Node::Parameter { ty, .. }) if *ty != Type::Path => Some(*ty),
            _ => None,
        })
        .collect::<Option<Vec<_>>>();
    (returns.is_native_scalar() || matches!(returns, Type::Record(_) | Type::Sum(_)))
        && types.is_some_and(|t| signature_matches(graph, replacement, *returns, t.into_iter()))
}

pub(crate) fn saved_result_compatible(graph: &Graph, expected: &ReturnValue) -> bool {
    ValueUse::SavedResult.matches(graph, expected)
}

/// A recorded C result captures each returned field, including fields with defaults.
pub(crate) fn check_recorded_c_result(
    graph: &Graph,
    reported: Type,
    value: &ReturnValue,
) -> Result<(), &'static str> {
    if value.ty() != reported || !saved_result_compatible(graph, value) {
        return Err("recorded results must match the public signature");
    }
    if let ReturnValue::Record { record, fields } = value
        && fields.len()
            != graph
                .record_fields(*record)
                .expect("validated record")
                .len()
    {
        return Err("recorded results must include every returned field");
    }
    Ok(())
}

pub(crate) fn internal_initializer_compatible(graph: &Graph, initial: &ReturnValue) -> bool {
    ValueUse::InternalInput.matches(graph, initial)
}

pub(crate) fn saved_inputs_compatible(graph: &Graph, inputs: &[Input]) -> bool {
    ValueUse::SavedInput.matches_inputs(graph, inputs)
}

pub(crate) fn native_witness_values_compatible(
    graph: &Graph,
    inputs: &[Input],
    expected: &ReturnValue,
) -> bool {
    ValueUse::InternalInput.matches_inputs(graph, inputs)
        && ValueUse::WitnessResult.matches(graph, expected)
}

pub(super) fn literal_compatible(graph: &Graph, value: Literal) -> bool {
    match value {
        Literal::Choice(literal) => graph.code_for_choice(literal).is_some(),
        _ => true,
    }
}

#[derive(Clone, Copy)]
enum ValueUse {
    SavedInput,
    SavedResult,
    InternalInput,
    WitnessResult,
}

impl ValueUse {
    fn matches(self, graph: &Graph, value: &ReturnValue) -> bool {
        match value {
            ReturnValue::Scalar(literal) => literal_compatible(graph, *literal),
            ReturnValue::Sum(value) => self.matches_sum(graph, value),
            ReturnValue::Record { record, fields } => self.matches_record(graph, *record, fields),
        }
    }

    fn matches_inputs(self, graph: &Graph, inputs: &[Input]) -> bool {
        inputs.iter().all(|input| match input {
            Input::Record { record, fields } => self.matches_record(graph, *record, fields),
            Input::Choice(literal) => literal_compatible(graph, Literal::Choice(*literal)),
            Input::Sum(value) => self.matches_sum(graph, value),
            _ => true,
        })
    }

    fn matches_sum(self, graph: &Graph, value: &SumLiteral) -> bool {
        if graph.owned_variant(value.sum).is_some() {
            return false;
        }
        match (
            graph.sum_payload(value.sum, value.variant),
            value.payload.as_deref(),
        ) {
            (Some(None), None) => true,
            (Some(Some(ty)), Some(payload)) => payload.ty() == ty && self.matches(graph, payload),
            _ => false,
        }
    }

    fn matches_record(self, graph: &Graph, record: Id, fields: &BTreeMap<Id, ReturnValue>) -> bool {
        let can_inspect_private = matches!(self, Self::InternalInput | Self::WitnessResult);
        if !can_inspect_private && !exposes_value_layout(graph, Type::Record(record)) {
            return false;
        }
        let complete = matches!(self, Self::SavedInput | Self::InternalInput);
        graph.record_fields(record).is_some_and(|declared| {
            let mut matched = 0;
            for field in declared {
                if let Some(value) = fields.get(field) {
                    if !matches!(graph.nodes.get(field), Some(Node::RecordField { ty, .. }) if *ty == value.ty())
                        || !self.matches(graph, value)
                    {
                        return false;
                    }
                    matched += 1;
                } else if complete && graph.record_default(*field).is_none() {
                    return false;
                }
            }
            matched == fields.len()
        })
    }
}
