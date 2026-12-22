use super::file_report;
use super::{MAX_DEPTH, bool_parameter_position, byte_chain, byte_fold_state, byte_report::Report};
use crate::model::{ArgumentPack, Delegation, Graph, Id, Literal, Node, Operator, Type};
use std::collections::BTreeMap;

/// A direct call preserving the argument order and result, with only pure local aliases.
pub(crate) fn transparent_target(graph: &Graph, wrapper: Id) -> Option<Id> {
    let Node::Function {
        body,
        result,
        params,
        ..
    } = graph.nodes.get(&wrapper)?
    else {
        return None;
    };
    let Node::Call { function, args } = graph.nodes.get(result)? else {
        return None;
    };
    let args = graph.invocation(*function, args)?.arguments;
    Forwarding::new(graph, *body)?
        .forwards(params, &args)
        .then_some(*function)
}

/// Check explicit forwarding after resolving local aliases and constant arguments.
pub(crate) fn satisfies(graph: &Graph, wrapper: Id, expected: &Delegation) -> bool {
    let Some(Node::Function {
        body,
        result,
        params,
        returns,
        ..
    }) = graph.nodes.get(&wrapper)
    else {
        return false;
    };
    if expected.delegates().any(|delegate| delegate == wrapper) {
        return false;
    }
    if let Delegation::Dispatch {
        flag,
        when_false,
        when_true,
    } = *expected
    {
        return dispatch(
            graph,
            *body,
            *result,
            *returns,
            params,
            flag,
            [when_false, when_true],
        );
    }
    if let Delegation::BytePipeline { function, views } = expected {
        return byte_fold_state(graph, *function) == Some(*returns)
            && byte_chain::calls(graph, wrapper).is_some_and(|calls| {
                calls.len() == views.len()
                    && calls
                        .iter()
                        .zip(views)
                        .all(|(call, view)| call.function == *function && call.view == *view)
            });
    }
    if matches!(expected, Delegation::FileProjection { .. }) {
        return file_projection_calls(graph, wrapper, expected).is_some();
    }
    let Some(bindings) = Forwarding::new(graph, *body) else {
        return false;
    };
    match (expected, graph.nodes.get(result)) {
        (
            Delegation::Default { function, .. } | Delegation::Bound { function, .. },
            Some(Node::Call {
                function: called,
                args,
            }),
        ) => {
            let Some(invocation) = graph.invocation(*called, args) else {
                return false;
            };
            let args = invocation.arguments;
            called == function
                && args.len() == params.len() + 1
                && expected
                    .fixed_argument(params.len())
                    .is_some_and(|(index, value)| {
                        bindings.forwards(&params[..index], &args[..index])
                            && bindings.forwards(&params[index..], &args[index + 1..])
                            && bindings.value(args[index], 0) == Some(Forwarded::Constant(value))
                    })
        }
        (
            Delegation::Projection { function, project },
            Some(Node::Call {
                function: called,
                args,
            }),
        ) => {
            called == project
                && wrapper != *project
                && function != project
                && graph.invocation(*called, args).is_some_and(|call| {
                    matches!(call.arguments.as_ref(), [result] if bindings.forwards_call(*result, *function, params))
                })
        }
        (
            Delegation::Field { function, field },
            Some(Node::RecordGet {
                value,
                field: projected,
            }),
        ) => {
            projected == field && bindings.forwards_call(*value, *function, params)
        }
        (
            Delegation::Packed { function, pack },
            Some(Node::Call {
                function: called,
                args,
            }),
        ) => {
            let Some(range) = pack.range(params.len()) else {
                return false;
            };
            let Some(invocation) = graph.invocation(*called, args) else {
                return false;
            };
            let args = invocation.arguments;
            let start = range.start;
            called == function
                && args.len() == params.len() + 1 - range.len()
                && bindings.forwards(&params[..start], &args[..start])
                && bindings.forwards(&params[range.end..], &args[start + 1..])
                && bindings.forwards_packed(&params[range], args[start], pack)
        }
        _ => false,
    }
}

pub(crate) struct FileProjectionCalls {
    pub(crate) view_update: Id,
    pub(crate) file_update: Id,
}

/// Both sides of a checked file projection name the same byte update.
pub(crate) fn file_projection_calls(
    graph: &Graph,
    wrapper: Id,
    spec: &Delegation,
) -> Option<FileProjectionCalls> {
    let Delegation::FileProjection {
        function,
        max_buffer_bytes,
        output,
    } = spec
    else {
        return None;
    };
    if *function == wrapper {
        return None;
    }
    let report = Report::from_view(graph, *function)?;
    let file_call = match output {
        Some(output) => {
            file_report::matched_update(graph, wrapper, &report, *max_buffer_bytes, output)
        }
        None => report.file_update(graph, wrapper, *max_buffer_bytes),
    }?;
    Some(FileProjectionCalls {
        view_update: report.update.call,
        file_update: file_call,
    })
}

fn dispatch(
    graph: &Graph,
    body: Id,
    result: Id,
    returns: Type,
    params: &[Id],
    flag: Id,
    delegates: [Id; 2],
) -> bool {
    let Some(position) = bool_parameter_position(graph, params, flag) else {
        return false;
    };
    let Some(Node::Block { statements }) = graph.nodes.get(&body) else {
        return false;
    };
    let selection = match statements.as_slice() {
        [] => match graph.nodes.get(&result) {
            Some(Node::IfValue {
                condition,
                when_false,
                when_true,
                returns: ty,
            }) if *ty == returns => Some((*condition, [*when_false, *when_true])),
            _ => None,
        },
        [local, select] => dispatch_statement(graph, result, returns, *local, *select),
        _ => None,
    };
    let Some((condition, branches)) = selection else {
        return false;
    };
    if !returns.is_native_scalar()
        || !matches!(graph.nodes.get(&condition), Some(Node::Read { binding }) if *binding == flag)
    {
        return false;
    }
    let mut forwarded = params.to_vec();
    forwarded.remove(position);
    let forwarding = Forwarding {
        graph,
        locals: BTreeMap::new(),
    };
    branches
        .into_iter()
        .zip(delegates)
        .all(|(call, delegate)| forwarding.forwards_call(call, delegate, &forwarded))
}

fn dispatch_statement(
    graph: &Graph,
    result: Id,
    returns: Type,
    local: Id,
    select: Id,
) -> Option<(Id, [Id; 2])> {
    // Earlier snapshots expressed the same choice as a local assigned in both branches.
    let Node::Let { ty, value, .. } = graph.nodes.get(&local)? else {
        return None;
    };
    if *ty != returns
        || Literal::from_node(graph.nodes.get(value)?)?.ty() != returns
        || !matches!(graph.nodes.get(&result), Some(Node::Read { binding }) if *binding == local)
    {
        return None;
    }
    let Node::If {
        condition,
        then_block,
        else_block,
    } = graph.nodes.get(&select)?
    else {
        return None;
    };
    let call = |block| {
        let Node::Block { statements } = graph.nodes.get(&block)? else {
            return None;
        };
        let [assignment] = statements.as_slice() else {
            return None;
        };
        let Node::Set { binding, value } = graph.nodes.get(assignment)? else {
            return None;
        };
        (*binding == local).then_some(*value)
    };
    Some((*condition, [call(*else_block)?, call(*then_block)?]))
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Forwarded {
    Parameter(Id),
    Constant(Literal),
}

struct Forwarding<'a> {
    graph: &'a Graph,
    locals: BTreeMap<Id, Forwarded>,
}

impl<'a> Forwarding<'a> {
    fn new(graph: &'a Graph, body: Id) -> Option<Self> {
        let Node::Block { statements } = graph.nodes.get(&body)? else {
            return None;
        };
        let mut forwarding = Self {
            graph,
            locals: BTreeMap::new(),
        };
        for statement in statements {
            let Node::Let { value, .. } = graph.nodes.get(statement)? else {
                return None;
            };
            let value = forwarding.value(*value, 0)?;
            forwarding.locals.insert(*statement, value);
        }
        Some(forwarding)
    }

    fn forwards_call(&self, call: Id, function: Id, params: &[Id]) -> bool {
        let Some(Node::Call {
            function: called,
            args,
        }) = self.graph.nodes.get(&call)
        else {
            return false;
        };
        *called == function
            && self
                .graph
                .invocation(function, args)
                .is_some_and(|call| self.forwards(params, &call.arguments))
    }

    fn forwards(&self, params: &[Id], args: &[Id]) -> bool {
        args.len() == params.len()
            && args
                .iter()
                .zip(params)
                .all(|(&arg, &param)| self.value(arg, 0) == Some(Forwarded::Parameter(param)))
    }

    fn forwards_packed(&self, params: &[Id], packed: Id, expected: &ArgumentPack) -> bool {
        let Some(Node::RecordValue { record, fields }) = self.graph.nodes.get(&packed) else {
            return false;
        };
        if *record != expected.record || fields.len() != params.len() {
            return false;
        }
        // The old wrapper reads already evaluated parameters and can order these reads freely.
        let values: BTreeMap<_, _> = fields
            .iter()
            .map(|field| (field.field, field.value))
            .collect();
        expected
            .fields
            .iter()
            .zip(params)
            .all(|(field, &parameter)| {
                values.get(field).is_some_and(|&value| {
                    self.value(value, 0) == Some(Forwarded::Parameter(parameter))
                })
            })
    }

    fn value(&self, id: Id, depth: usize) -> Option<Forwarded> {
        if depth >= MAX_DEPTH {
            return None;
        }
        match self.graph.nodes.get(&id)? {
            Node::Read { binding } => self.locals.get(binding).copied().or_else(|| {
                matches!(self.graph.nodes.get(binding), Some(Node::Parameter { .. }))
                    .then_some(Forwarded::Parameter(*binding))
            }),
            Node::Binary { op, left, right } => Self::binary(
                *op,
                self.value(*left, depth + 1)?,
                self.value(*right, depth + 1)?,
            ),
            node => Literal::from_node(node).map(Forwarded::Constant),
        }
    }

    fn binary(op: Operator, left: Forwarded, right: Forwarded) -> Option<Forwarded> {
        use Forwarded::Constant;
        use Literal::{Integer, Size};
        let value = match (op, left, right) {
            (Operator::Add, Constant(Integer(a)), Constant(Integer(b))) => {
                Integer(a.wrapping_add(b))
            }
            (Operator::Subtract, Constant(Integer(a)), Constant(Integer(b))) => {
                Integer(a.wrapping_sub(b))
            }
            (Operator::SizeAdd, Constant(Size { size: a }), Constant(Size { size: b })) => Size {
                size: a.wrapping_add(b),
            },
            (Operator::SizeSubtract, Constant(Size { size: a }), Constant(Size { size: b })) => {
                Size {
                    size: a.wrapping_sub(b),
                }
            }
            (Operator::Add | Operator::Subtract, _, Constant(Integer(0)))
            | (Operator::SizeAdd | Operator::SizeSubtract, _, Constant(Size { size: 0 })) => {
                return Some(left);
            }
            (Operator::Add, Constant(Integer(0)), _)
            | (Operator::SizeAdd, Constant(Size { size: 0 }), _) => return Some(right),
            _ => return None,
        };
        Some(Constant(value))
    }
}
