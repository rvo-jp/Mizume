use super::{EdgeKind, Id, NodeTable};

#[derive(Debug)]
pub(crate) struct IncomingEdge {
    target: Id,
    pub(crate) source: Id,
    pub(crate) kind: EdgeKind,
    pub(crate) may_write: bool,
}

/// Reverse dependencies and containment parents for one immutable node table.
#[derive(Debug)]
pub(crate) struct Incoming {
    edges: Vec<IncomingEdge>,
    parents: Vec<(Id, Id)>,
}

impl Incoming {
    pub(super) fn new(nodes: &NodeTable) -> Self {
        let mut edges = Vec::new();
        let mut parents = Vec::new();
        for (&source, node) in nodes {
            node.edges(|target, kind, may_write| {
                edges.push(IncomingEdge {
                    target,
                    source,
                    kind,
                    may_write,
                });
                if kind == EdgeKind::Containment {
                    parents.push((target, source));
                }
            });
        }
        edges.sort_unstable_by_key(|edge| (edge.target, edge.source, edge.kind));
        edges.dedup_by(|duplicate, kept| {
            if (duplicate.target, duplicate.source) != (kept.target, kept.source) {
                return false;
            }
            kept.may_write |= duplicate.may_write;
            true
        });
        parents.sort_unstable();
        Self { edges, parents }
    }

    pub(crate) fn to(&self, target: Id) -> &[IncomingEdge] {
        let first = self.edges.partition_point(|edge| edge.target < target);
        let rest = &self.edges[first..];
        &rest[..rest.partition_point(|edge| edge.target == target)]
    }

    pub(crate) fn parent(&self, id: Id) -> Option<Id> {
        let index = self.parents.partition_point(|&(child, _)| child <= id);
        index
            .checked_sub(1)
            .and_then(|at| self.parents.get(at))
            .filter(|&&(child, _)| child == id)
            .map(|&(_, parent)| parent)
    }
}
