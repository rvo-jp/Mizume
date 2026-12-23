mod equation;
pub(crate) use equation::{BoundEquation, ResultEquation};

use super::{Graph, Id, Node, Type, dependencies};
use serde::{Deserialize, Serialize};

pub(crate) fn direct_result(graph: &Graph, target: Id) -> Option<&Node> {
    let Node::Function { body, result, .. } = graph.nodes.get(&target)? else {
        return None;
    };
    if !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty()) {
        return None;
    }
    graph.nodes.get(result)
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PredicatePin {
    pub function: Id,
    #[schemars(regex(pattern = crate::digest::SHA256_PATTERN))]
    pub sha256: String,
}

impl PredicatePin {
    pub(crate) fn capture(graph: &Graph, function: Id) -> Option<Self> {
        if !matches!(
            graph.nodes.get(&function),
            Some(Node::Function {
                returns: Type::Bool,
                ..
            })
        ) || !graph
            .function_memberships()
            .get(&function)
            .is_some_and(|owner| owner.exported)
        {
            return None;
        }
        Some(Self {
            function,
            sha256: dependencies::function_fingerprint(graph, function)?,
        })
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(tag = "source", rename_all = "snake_case", deny_unknown_fields)]
pub enum PredicateObservation {
    Input {
        parameter: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        field: Option<Id>,
    },
    InputRole {
        role: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        field: Option<Id>,
    },
    Result {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        field: Option<Id>,
    },
}

/// A predicate input resolved against the current target signature.
#[derive(Clone, Copy)]
pub(crate) struct PredicateArgument {
    pub(crate) parameter: Option<usize>,
    pub(crate) field: Option<Id>,
    pub(crate) ty: Type,
}

pub(crate) fn predicate_arguments(
    graph: &Graph,
    target: Id,
    observes: &[PredicateObservation],
) -> Option<Vec<PredicateArgument>> {
    let Node::Function {
        params, returns, ..
    } = graph.nodes.get(&target)?
    else {
        return None;
    };
    let argument_type = |parameter: Id| match graph.nodes.get(&parameter)? {
        Node::Parameter { ty, .. } => Some(*ty),
        _ => None,
    };
    if observes.is_empty() {
        let inputs = params.iter().enumerate().map(|(position, &parameter)| {
            Some(PredicateArgument {
                parameter: Some(position),
                field: None,
                ty: argument_type(parameter)?,
            })
        });
        let result = PredicateArgument {
            parameter: None,
            field: None,
            ty: *returns,
        };
        return inputs.chain([Some(result)]).collect();
    }
    observes
        .iter()
        .map(|observation| {
            let (parameter, field, mut ty) = match *observation {
                PredicateObservation::Input { parameter, field } => (
                    Some(params.iter().position(|&id| id == parameter)?),
                    field,
                    argument_type(parameter)?,
                ),
                PredicateObservation::InputRole { role, field } => {
                    let ty = graph.parameter_role_type(role)?;
                    let (position, _) = graph.role_parameter(params, role, ty)?;
                    (Some(position), field, ty)
                }
                PredicateObservation::Result { field } => (None, field, *returns),
            };
            if let Some(field) = field {
                let Type::Record(record) = ty else {
                    return None;
                };
                if !graph.record_fields(record)?.contains(&field) {
                    return None;
                }
                let Node::RecordField { ty: field_type, .. } = graph.nodes.get(&field)? else {
                    return None;
                };
                ty = *field_type;
            }
            Some(PredicateArgument {
                parameter,
                field,
                ty,
            })
        })
        .collect()
}
