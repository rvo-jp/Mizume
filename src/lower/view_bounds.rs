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
        // Size arithmetic wraps. The accepted bound must prove that count * width
        // is exact before it can also prove each index * width and its whole load.
        views.retain(|&(_, width)| maximum.checked_mul(width).is_some());
        (!views.is_empty()).then_some(Self { index, views })
    }

    pub(super) fn proves(&self, graph: &Graph, view: Id, offset: Id, width: u64) -> bool {
        read_binding(graph, view).is_some_and(|binding| {
            self.views.contains(&(binding, width))
                && stride(graph, offset, self.index) == Some(width)
        })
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
    let width = stride(graph, extent, count)?;
    matches!(width, 1 | 2 | 4).then_some((binding, width))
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

fn stride(graph: &Graph, expression: Id, index: Id) -> Option<u64> {
    if read_binding(graph, expression) == Some(index) {
        return Some(1);
    }
    let mut expression = expression;
    if let Some(local) = read_binding(graph, expression) {
        let Node::Let { value, .. } = graph.nodes[&local] else {
            return None;
        };
        if !immutable_size(graph, local) {
            return None;
        }
        expression = value;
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
            match graph.nodes[&factor] {
                Node::Size { value } => Some(value),
                _ => None,
            }
        })
}
