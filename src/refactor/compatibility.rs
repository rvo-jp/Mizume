use super::{delegation::forwarding_reads, validate, variant_owner};
use crate::{
    check::signature_matches,
    effects::EffectIndex,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Node, Operator, Type},
};
use serde::Deserialize;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct CompatibilityPredicate {
    pub function: Id,
    pub except_when: Id,
    pub name: String,
}

impl CompatibilityPredicate {
    pub fn apply(self, graph: &mut Graph) -> Outcome<Id> {
        let Self {
            function,
            except_when,
            name,
        } = self;
        validate(graph)?;
        let owner = variant_owner(graph, &graph.function_memberships(), function, &name)?;
        let Node::Function {
            params, returns, ..
        } = &graph.nodes[&function]
        else {
            unreachable!()
        };
        let param_types = params.iter().map(|id| match graph.nodes[id] {
            Node::Parameter { ty, .. } => ty,
            _ => unreachable!(),
        });
        if !signature_matches(graph, except_when, Type::Bool, param_types.clone()) {
            return Err(failure(
                "invalid_compatibility_exception",
                except_when,
                "select a Boolean function taking the target function's parameters",
            ));
        }
        if !param_types
            .into_iter()
            .all(|ty| ty.is_native_scalar() || matches!(ty, Type::Record(_)))
        {
            return Err(failure(
                "unsupported_compatibility_input",
                function,
                "select a function whose parameters are scalar values or scalar records",
            ));
        }
        let fields = match *returns {
            Type::I32 => None,
            Type::Record(record) => graph
                .record_fields(record)
                .filter(|fields| {
                    fields.iter().all(|id| {
                        matches!(graph.nodes[id], Node::RecordField { ty: Type::I32, .. })
                    })
                })
                .map(Some)
                .ok_or_else(|| unsupported_result(function))?,
            _ => return Err(unsupported_result(function)),
        };
        let effects = EffectIndex::of(graph, false);
        for id in [function, except_when] {
            if !effects.is_pure(id) {
                return Err(failure(
                    "effectful_compatibility_function",
                    id,
                    "select functions without external effects",
                ));
            }
        }
        let mut trial = graph.clone();
        // Generated parameter names serve only as labels. Using positions also leaves
        // the final result parameter unambiguous for any source signature.
        let mut arguments: Vec<_> = params
            .iter()
            .enumerate()
            .map(|(position, id)| {
                let Node::Parameter { ty, .. } = graph.nodes[id] else {
                    unreachable!()
                };
                insert_node(
                    &mut trial,
                    Node::Parameter {
                        name: format!("input{position}"),
                        ty,
                    },
                )
            })
            .collect::<Outcome<_>>()?;
        let allowed_args = forwarding_reads(&mut trial, &arguments)?;
        let allowed = insert_node(
            &mut trial,
            Node::Call {
                function: except_when,
                args: allowed_args,
            },
        )?;
        let expected_args = forwarding_reads(&mut trial, &arguments)?;
        let expected = insert_node(
            &mut trial,
            Node::Call {
                function,
                args: expected_args,
            },
        )?;
        let actual = insert_node(
            &mut trial,
            Node::Parameter {
                name: "actual_result".into(),
                ty: *returns,
            },
        )?;
        arguments.push(actual);
        let (statements, same) = if let Some(fields) = fields {
            compare_fields(&mut trial, *returns, expected, actual, fields)?
        } else {
            let actual_result = insert_node(&mut trial, Node::Read { binding: actual })?;
            let same = binary(&mut trial, Operator::Equal, expected, actual_result)?;
            (vec![], same)
        };
        let body = insert_node(&mut trial, Node::Block { statements })?;
        let result = binary(&mut trial, Operator::Or, allowed, same)?;
        let predicate = insert_node(
            &mut trial,
            Node::Function {
                name,
                params: arguments,
                body,
                result,
                returns: Type::Bool,
                borrows_from: None,
            },
        )?;
        let Node::Module {
            functions, exports, ..
        } = trial.nodes.get_mut(&owner).unwrap()
        else {
            unreachable!()
        };
        functions.push(predicate);
        exports.push(predicate);
        validate(&trial)?;
        *graph = trial;
        Ok(predicate)
    }
}

fn compare_fields(
    graph: &mut Graph,
    ty: Type,
    expected: Id,
    actual: Id,
    fields: &[Id],
) -> Outcome<(Vec<Id>, Id)> {
    let expected = insert_node(
        graph,
        Node::Let {
            name: "approved_result".into(),
            ty,
            value: expected,
        },
    )?;
    let mut comparison = None;
    for &field in fields {
        let [left, right] = [expected, actual].map(|binding| {
            let value = insert_node(graph, Node::Read { binding })?;
            insert_node(graph, Node::RecordGet { value, field })
        });
        let equal = binary(graph, Operator::Equal, left?, right?)?;
        comparison = Some(match comparison {
            Some(previous) => binary(graph, Operator::And, previous, equal)?,
            None => equal,
        });
    }
    let same = match comparison {
        Some(id) => id,
        None => insert_node(graph, Node::Bool { value: true })?,
    };
    Ok((vec![expected], same))
}

fn binary(graph: &mut Graph, op: Operator, left: Id, right: Id) -> Outcome<Id> {
    insert_node(graph, Node::Binary { op, left, right })
}

fn unsupported_result(function: Id) -> crate::kernel::Failure {
    failure(
        "unsupported_compatibility_result",
        function,
        "select an i32 return value or a record containing only i32 fields",
    )
}
