use super::MAX_DEPTH;
use crate::model::{Delegation, Graph, Id, Literal, Node, Operator};
use std::collections::BTreeMap;

/// Check explicit forwarding after resolving local aliases and constant arguments.
pub(super) fn satisfies(graph: &Graph, wrapper: Id, expected: &Delegation) -> bool {
    let Some(Node::Function {
        body,
        result,
        params,
        ..
    }) = graph.nodes.get(&wrapper)
    else {
        return false;
    };
    if wrapper == expected.function() {
        return false;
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
                && matches!(args.as_slice(), [result] if
                    matches!(graph.nodes.get(result), Some(Node::Call { function: delegate, args })
                        if delegate == function && bindings.forwards(params, args)))
        }
        (
            Delegation::Field { function, field },
            Some(Node::RecordGet {
                value,
                field: projected,
            }),
        ) => {
            projected == field
                && matches!(graph.nodes.get(value), Some(Node::Call { function: delegate, args })
                if delegate == function && bindings.forwards(params, args))
        }
        _ => false,
    }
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

    fn forwards(&self, params: &[Id], args: &[Id]) -> bool {
        args.len() == params.len()
            && args
                .iter()
                .zip(params)
                .all(|(&arg, &param)| self.value(arg, 0) == Some(Forwarded::Parameter(param)))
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
