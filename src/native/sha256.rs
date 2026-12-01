//! Select an exact portable SHA-256 compression recipe for a native replacement.

use super::Host;
use crate::{
    digest::{Sha256Io, encode_sha256},
    model::{Graph, Id, Node, Type},
};
use std::collections::BTreeMap;

// Reviewed with the portable SPG rooted at sha256_compress. A different recipe
// remains portable until its native equivalence has been evaluated.
const PORTABLE_COMPRESSION_SHA256: &str =
    "30322070e89c66e49a2cb4831e54d1eb09ab688e6b2a7cab25776f8d4542ec35";
const MAX_RECIPE_NODES: usize = 512;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Dispatch {
    Direct,
    Executable,
    SharedLibrary,
}

pub(crate) struct Plan {
    pub(crate) function: Id,
    pub(crate) record: Id,
    pub(crate) round_constants: [i32; 64],
    pub(crate) dispatch: Dispatch,
}

impl Plan {
    pub(crate) fn for_library<'a>(
        graph: &'a Graph,
        nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
        shared: bool,
    ) -> Option<Self> {
        let dispatch = match Host::current()? {
            Host::MacArm64 => Dispatch::Direct,
            Host::LinuxAarch64Gnu if shared => Dispatch::SharedLibrary,
            _ => return None,
        };
        Self::select(graph, nodes, dispatch)
    }

    pub(super) fn select<'a>(
        graph: &'a Graph,
        nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
        dispatch: Dispatch,
    ) -> Option<Self> {
        for (&function, node) in nodes {
            let Node::Function {
                params,
                returns: Type::Record(record),
                ..
            } = node
            else {
                continue;
            };
            let [state, view, padding] = params[..] else {
                continue;
            };
            if !graph.nodes.get(record).is_some_and(recipe_node) {
                continue;
            }
            let expects = |id, ty| matches!(graph.nodes.get(&id), Some(Node::Parameter { ty: actual, .. }) if *actual == ty);
            if !expects(state, Type::Record(*record))
                || !expects(view, Type::ByteView)
                || !expects(padding, Type::I32)
            {
                continue;
            }
            if let Some((digest, round_constants)) = compression_recipe(graph, function)
                && digest == PORTABLE_COMPRESSION_SHA256
            {
                return Some(Self {
                    function,
                    record: *record,
                    round_constants,
                    dispatch,
                });
            }
        }
        None
    }
}

fn compression_recipe(graph: &Graph, function: Id) -> Option<(String, [i32; 64])> {
    let mut order = vec![function];
    let mut indices = BTreeMap::from([(function, Id(1))]);
    let mut canonical = Vec::new();
    let mut round_constants = None;
    while let Some(id) = order.get(canonical.len()) {
        if order.len() > MAX_RECIPE_NODES {
            return None;
        }
        let node = graph.nodes.get(id)?;
        if !recipe_node(node) {
            return None;
        }
        if let Node::I32Table { values, .. } = node
            && round_constants
                .replace(values.as_slice().try_into().ok()?)
                .is_some()
        {
            return None;
        }
        let mut node = node.clone();
        match &mut node {
            Node::Function { name, .. }
            | Node::RecordType { name, .. }
            | Node::RecordField { name, .. }
            | Node::Parameter { name, .. }
            | Node::Let { name, .. }
            | Node::Array { name, .. } => name.clear(),
            _ => {}
        }
        // First reference order keeps sharing and edge order while discarding
        // identifiers assigned by import, editing, or serialization.
        node.map_ids(|reference| {
            *indices.entry(reference).or_insert_with(|| {
                order.push(reference);
                Id(order.len() as u32)
            })
        });
        canonical.push(node);
    }
    let mut digest = Sha256Io::new(std::io::sink());
    serde_json::to_writer(&mut digest, &("mizume.sha256_compression.v1", canonical)).ok()?;
    Some((encode_sha256(digest.finish()), round_constants?))
}

fn recipe_node(node: &Node) -> bool {
    // Bound the amount copied and serialized for an unrelated candidate.
    // Only the fingerprint can accept a recipe.
    match node {
        Node::Function { params, .. } => params.len() <= 4,
        Node::Call { args, .. } => args.len() <= 4,
        Node::RecordType { fields, .. } => fields.len() == 10,
        Node::RecordUpdate { fields, .. } => fields.len() <= 10,
        Node::Array { elements, .. } => elements.len() <= 64,
        Node::Block { statements } => statements.len() <= 32,
        Node::I32Table { values, .. } => values.len() == 64,
        Node::Binary { .. }
        | Node::Bool { .. }
        | Node::ForRange { .. }
        | Node::I32 { .. }
        | Node::IfValue { .. }
        | Node::Let { .. }
        | Node::LoadElement { .. }
        | Node::Parameter { .. }
        | Node::Read { .. }
        | Node::RecordField { .. }
        | Node::RecordGet { .. }
        | Node::Set { .. }
        | Node::Size { .. }
        | Node::SizeLowI32 { .. }
        | Node::StoreElement { .. }
        | Node::ViewByte { .. }
        | Node::ViewLen { .. }
        | Node::ViewWord { .. } => true,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognizes_the_reviewed_portable_recipe() {
        let graph: Graph =
            serde_json::from_str(include_str!("../../stdlib/sha256.spg.json")).unwrap();
        let function = *graph
            .nodes
            .iter()
            .find_map(|(id, node)| match node {
                Node::Function { name, .. } if name == "sha256_compress" => Some(id),
                _ => None,
            })
            .unwrap();
        let (digest, _) = compression_recipe(&graph, function).unwrap();
        assert_eq!(digest, PORTABLE_COMPRESSION_SHA256);
        let remap = |id: Id| Id(id.0 + 1000);
        let mut renumbered = Graph::default();
        for (&id, original) in graph.nodes.iter() {
            let mut node = original.clone();
            node.map_ids(remap);
            if id == function
                && let Node::Function { name, .. } = &mut node
            {
                *name = "renamed".to_owned();
            }
            renumbered.nodes.insert(remap(id), node);
        }
        assert_eq!(
            compression_recipe(&renumbered, remap(function)).unwrap().0,
            PORTABLE_COMPRESSION_SHA256
        );

        let (table, mut changed) = renumbered
            .nodes
            .iter()
            .find_map(|(&id, node)| {
                matches!(node, Node::I32Table { values, .. } if values.len() == 64)
                    .then(|| (id, node.clone()))
            })
            .unwrap();
        let Node::I32Table { values, .. } = &mut changed else {
            unreachable!()
        };
        values[9] ^= 1;
        renumbered.nodes.insert(table, changed);
        assert_ne!(
            compression_recipe(&renumbered, remap(function)).unwrap().0,
            PORTABLE_COMPRESSION_SHA256
        );
    }
}
