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

pub(super) fn check_owned_layouts(graph: &Graph, analysis: &mut Analysis) {
    let mut layouts = BTreeMap::new();
    let mut path = Vec::new();
    for (&record, node) in &graph.nodes {
        if matches!(node, Node::RecordType { .. })
            && let Err((code, message)) = layout(graph, record, &mut path, &mut layouts)
        {
            analysis.error(code, record, message);
            return;
        }
    }
    for (&sum, node) in &graph.nodes {
        if !matches!(node, Node::SumType { .. }) {
            continue;
        }
        let size = graph.sum_payloads(sum).fold(1usize, |total, (_, ty)| {
            total
                + match ty {
                    Type::Record(record) => 1 + layouts[&record].fields,
                    _ => 1,
                }
        });
        if size > MAX_EXPANDED_FIELDS {
            analysis.error(
                "sum_layout_limit",
                sum,
                "a sum and its payloads may have at most 4096 expanded fields",
            );
        }
    }
}

fn layout(
    graph: &Graph,
    record: Id,
    path: &mut Vec<Id>,
    layouts: &mut BTreeMap<Id, Layout>,
) -> Result<Layout, (&'static str, &'static str)> {
    if let Some(&saved) = layouts.get(&record) {
        return Ok(saved);
    }
    if path.contains(&record) {
        return Err((
            "cyclic_record_type",
            "record fields must have an acyclic value layout",
        ));
    }
    let limit = (
        "record_layout_limit",
        "nested records may have at most 16 levels and 4096 expanded fields",
    );
    if path.len() >= MAX_DEPTH {
        return Err(limit);
    }
    path.push(record);
    let fields = graph
        .record_fields(record)
        .expect("record types were validated");
    if fields.len() > MAX_EXPANDED_FIELDS {
        return Err(limit);
    }
    let mut result = Layout {
        depth: 1,
        fields: fields.len(),
    };
    for field in fields {
        let Node::RecordField {
            ty: Type::Record(child),
            ..
        } = graph.nodes[field]
        else {
            continue;
        };
        let inner = layout(graph, child, path, layouts)?;
        result.depth = result.depth.max(inner.depth + 1);
        result.fields = result.fields.saturating_add(inner.fields);
        if result.depth > MAX_DEPTH || result.fields > MAX_EXPANDED_FIELDS {
            return Err(limit);
        }
    }
    path.pop();
    layouts.insert(record, result);
    Ok(result)
}
