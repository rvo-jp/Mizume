use crate::model::{EdgeKind, Graph, Id, Node, Operator, Type};
use std::collections::BTreeSet;

pub(super) struct Loop {
    index: Id,
    views: BTreeSet<(Id, u64)>,
}

impl Loop {
    pub(super) fn from_guard(graph: &Graph, condition: Id, index: Id, end: Id) -> Option<Self> {
        let count = read_binding(graph, end)?;
        if !immutable_size(graph, count) {
            return None;
        }

        let mut views = BTreeSet::new();
        let mut maximum = u64::MAX;
        let mut pending = vec![condition];
        while let Some(clause) = pending.pop() {
            let Node::Binary { op, left, right } = graph.nodes[&clause] else {
                continue;
            };
            match op {
                Operator::And => pending.extend([left, right]),
                Operator::SizeLessThan if read_binding(graph, left) == Some(count) => {
                    if let Node::Size { value } = graph.nodes[&right] {
                        maximum = maximum.min(value.checked_sub(1)?);
                    }
                }
                Operator::SizeEqual => {
                    if let Some(view) = exact_length(graph, count, left, right)
                        .or_else(|| exact_length(graph, count, right, left))
                    {
                        views.insert(view);
                    }
                }
                _ => {}
            }
        }
        // Size arithmetic wraps. The accepted bound must prove that count * stride
        // is exact before it can also prove the offset and whole load of each element.
        views.retain(|&(_, stride)| maximum.checked_mul(stride).is_some());
        (!views.is_empty()).then_some(Self { index, views })
    }

    pub(super) fn proves(&self, graph: &Graph, view: Id, offset: Id, width: u64) -> bool {
        let Some(binding) = read_binding(graph, view) else {
            return false;
        };
        let Some((stride, lane)) = indexed_offset(graph, offset, self.index) else {
            return false;
        };
        self.views.contains(&(binding, stride))
            && stride.checked_sub(width).is_some_and(|last| lane <= last)
    }
}

fn exact_length(graph: &Graph, count: Id, length: Id, extent: Id) -> Option<(Id, u64)> {
    let Node::ViewLen { view } = graph.nodes[&length] else {
        return None;
    };
    let binding = read_binding(graph, view)?;
    if !matches!(
        graph.nodes[&binding],
        Node::Parameter {
            ty: Type::ByteView,
            ..
        }
    ) {
        return None;
    }
    let stride = multiple(graph, immutable_value(graph, extent, count), count)?;
    (stride != 0).then_some((binding, stride))
}

fn read_binding(graph: &Graph, expression: Id) -> Option<Id> {
    match graph.nodes[&expression] {
        Node::Read { binding } => Some(binding),
        _ => None,
    }
}

fn immutable_size(graph: &Graph, binding: Id) -> bool {
    match graph.nodes[&binding] {
        Node::Parameter { ty: Type::Size, .. } => true,
        // Some nodes write results into bindings without using a Set node.
        Node::Let { ty: Type::Size, .. } => graph.incoming().to(binding).iter().all(|edge| {
            edge.kind == EdgeKind::Containment
                || matches!(graph.nodes[&edge.source], Node::Read { binding: read } if read == binding)
        }),
        _ => false,
    }
}

fn immutable_value(graph: &Graph, expression: Id, index: Id) -> Id {
    if let Some(local) = read_binding(graph, expression)
        && local != index
        && let Node::Let { value, .. } = graph.nodes[&local]
        && immutable_size(graph, local)
    {
        return value;
    }
    expression
}

fn indexed_offset(graph: &Graph, expression: Id, index: Id) -> Option<(u64, u64)> {
    let expression = immutable_value(graph, expression, index);
    if let Node::Binary {
        op: Operator::SizeAdd,
        left,
        right,
    } = graph.nodes[&expression]
    {
        return [(left, right), (right, left)]
            .into_iter()
            .find_map(|(base, lane)| {
                Some((multiple(graph, base, index)?, size_literal(graph, lane)?))
            });
    }
    Some((multiple(graph, expression, index)?, 0))
}

fn size_literal(graph: &Graph, expression: Id) -> Option<u64> {
    match graph.nodes[&expression] {
        Node::Size { value } => Some(value),
        _ => None,
    }
}

fn multiple(graph: &Graph, expression: Id, index: Id) -> Option<u64> {
    if read_binding(graph, expression) == Some(index) {
        return Some(1);
    }
    let Node::Binary {
        op: Operator::SizeMultiply,
        left,
        right,
    } = graph.nodes[&expression]
    else {
        return None;
    };
    [(left, right), (right, left)]
        .into_iter()
        .find_map(|(read, factor)| {
            if read_binding(graph, read) != Some(index) {
                return None;
            }
            size_literal(graph, factor)
        })
}
