use super::Analysis;
use crate::model::{Graph, Id, Node, Type};
use std::collections::BTreeMap;

const MAX_DEPTH: usize = 16;
const MAX_EXPANDED_FIELDS: usize = 4096;

#[derive(Clone, Copy)]
struct Layout {
    depth: usize,
    fields: usize,
}

#[derive(Default)]
pub(super) struct OwnedLayouts {
    fields: BTreeMap<Id, Layout>,
}

impl OwnedLayouts {
    /// The maximum alignment of owned scalar fields on the native targets is eight bytes.
    pub(super) fn array_element_bytes(&self, ty: Type) -> Option<usize> {
        match ty {
            Type::Bool => Some(1),
            Type::I32 | Type::Choice(_) => Some(4),
            Type::Size | Type::I64 | Type::F64 => Some(8),
            Type::Record(id) | Type::Sum(id) => Some(self.fields.get(&id)?.fields.max(1) * 8),
            Type::Path
            | Type::ByteView
            | Type::ByteOutput
            | Type::OwnedBytes
            | Type::OwnedArtifact
            | Type::ArrayView(_)
            | Type::ArtifactView
            | Type::ArtifactOutput
            | Type::FileView
            | Type::BorrowedRecord(_)
            | Type::LineIndexView(_) => None,
        }
    }
}

pub(super) fn check_owned_layouts(graph: &Graph, analysis: &mut Analysis) -> OwnedLayouts {
    let mut layouts = BTreeMap::new();
    let mut path = Vec::new();
    for (&id, node) in &graph.nodes {
        if matches!(node, Node::RecordType { .. } | Node::SumType { .. })
            && let Err((code, message)) = layout(graph, id, &mut path, &mut layouts)
        {
            analysis.error(code, id, message);
            return OwnedLayouts::default();
        }
    }
    OwnedLayouts { fields: layouts }
}

fn layout(
    graph: &Graph,
    id: Id,
    path: &mut Vec<Id>,
    layouts: &mut BTreeMap<Id, Layout>,
) -> Result<Layout, (&'static str, &'static str)> {
    if let Some(&saved) = layouts.get(&id) {
        return Ok(saved);
    }
    if path.contains(&id) {
        return Err((
            "cyclic_record_type",
            "owned records and sums must have an acyclic value layout",
        ));
    }

    let sum = graph.sum_variants(id).is_some();
    let limit = if sum {
        (
            "sum_layout_limit",
            "a sum and its payloads may have at most 4096 expanded fields",
        )
    } else {
        (
            "record_layout_limit",
            "nested records may have at most 16 record levels and 4096 expanded fields",
        )
    };
    // A sum payload can be scalar or record. Along any path there can be one
    // sum between consecutive records and one before or after the record path.
    if path.len() >= MAX_DEPTH * 2 + 1 {
        return Err(limit);
    }
    path.push(id);
    let record_level = usize::from(!sum);
    let mut result = Layout {
        depth: record_level,
        fields: usize::from(sum), // Include the sum's tag.
    };
    for ty in graph.owned_children(id) {
        result.fields += 1;
        if let Type::Record(child) | Type::BorrowedRecord(child) | Type::Sum(child) = ty {
            let inner = layout(graph, child, path, layouts)?;
            result.depth = result.depth.max(inner.depth + record_level);
            result.fields += inner.fields;
        }
        if result.depth > MAX_DEPTH || result.fields > MAX_EXPANDED_FIELDS {
            return Err(limit);
        }
    }
    path.pop();
    layouts.insert(id, result);
    Ok(result)
}
