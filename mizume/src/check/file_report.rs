//! Verify the value and field associations of a generated file-report wrapper.
use super::{byte_report::Report, signature_matches};
use crate::model::{FileReportOutput, Graph, Id, Node, Type};

pub(crate) const REJECTED: i32 = 65;

pub(super) fn supports(graph: &Graph, ty: Type, output: &FileReportOutput) -> bool {
    let Type::Record(record) = ty else {
        return false;
    };
    let Some(fields) = graph.record_fields(record) else {
        return false;
    };
    let member = |field, ty| {
        fields.contains(&field)
            && matches!(graph.nodes.get(&field), Some(Node::RecordField { ty: actual, .. }) if *actual == ty)
    };
    member(output.accept, Type::Bool) && output.fields.iter().all(|&field| member(field, Type::I32))
}

pub(super) fn matched_update(
    graph: &Graph,
    wrapper: Id,
    report: &Report,
    buffer: u32,
    layout: &FileReportOutput,
) -> Option<Id> {
    if !supports(graph, report.result, layout)
        || !signature_matches(
            graph,
            wrapper,
            Type::I32,
            [Type::Path, Type::Path].into_iter(),
        )
    {
        return None;
    }
    let Some(Node::Function {
        params,
        body,
        result,
        ..
    }) = graph.nodes.get(&wrapper)
    else {
        return None;
    };
    let &[input, destination] = params.as_slice() else {
        return None;
    };
    let Some(Node::Block { statements }) = graph.nodes.get(body) else {
        return None;
    };
    let &[data, status, branch] = statements.as_slice() else {
        return None;
    };
    let Some(Node::Let { ty, value, .. }) = graph.nodes.get(&data) else {
        return None;
    };
    if *ty != report.result {
        return None;
    }
    let update = report.traversal_update(graph, input, *value, buffer)?;
    let Some(Node::Let {
        ty: Type::I32,
        value: rejected,
        ..
    }) = graph.nodes.get(&status)
    else {
        return None;
    };
    if !matches!(
        graph.nodes.get(rejected),
        Some(Node::I32 { value: REJECTED })
    ) || !reads(graph, *result, status)
    {
        return None;
    }
    let Some(Node::If {
        condition,
        then_block,
        else_block,
    }) = graph.nodes.get(&branch)
    else {
        return None;
    };
    if !projected(graph, *condition, data, layout.accept)
        || !matches!(graph.nodes.get(else_block), Some(Node::Block{statements}) if statements.is_empty())
    {
        return None;
    }
    let Some(Node::Block { statements }) = graph.nodes.get(then_block) else {
        return None;
    };
    let [buffer, lines @ .., save, ok] = statements.as_slice() else {
        return None;
    };
    (matches!(
        graph.nodes.get(buffer),
        Some(Node::ByteBuffer {
            source: None,
            range: None,
            relative: None,
            ..
        })
    )
        && lines.len() == 2 * layout.fields.len()
        && lines.chunks_exact(2).zip(&layout.fields).all(|(pair, &field)| {
            matches!(graph.nodes.get(&pair[0]), Some(Node::AppendI32 { buffer: out, value })
                if out == buffer && projected(graph, *value, data, field))
            && matches!(graph.nodes.get(&pair[1]), Some(Node::AppendByte { buffer: out, value })
                if out == buffer && matches!(graph.nodes.get(value), Some(Node::I32 { value: 10 })))
        })
        && matches!(graph.nodes.get(save),
            Some(Node::SaveBytes { buffer: out, path, protect_inputs, regular_destination: false })
            if protect_inputs.is_empty() && out == buffer && reads(graph, *path, destination))
        && matches!(graph.nodes.get(ok), Some(Node::Set { binding, value })
            if *binding == status && matches!(graph.nodes.get(value), Some(Node::I32 { value: 0 }))))
        .then_some(update)
}

fn reads(graph: &Graph, expression: Id, binding: Id) -> bool {
    matches!(graph.nodes.get(&expression), Some(Node::Read { binding: target }) if *target == binding)
}

fn projected(graph: &Graph, expression: Id, binding: Id, field: Id) -> bool {
    matches!(graph.nodes.get(&expression), Some(Node::RecordGet { value, field: observed })
        if *observed == field && reads(graph, *value, binding))
}
