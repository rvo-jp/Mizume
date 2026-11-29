//! Recognize a sequential byte fold whose only changing state is a value accumulator.
use crate::check::byte_report::byte_update;
use crate::{
    check::{byte_chain, byte_walk_state},
    kernel::{Outcome, insert_node},
    model::{Graph, Id, Node, Type},
};
use std::collections::BTreeSet;

#[derive(Clone, Copy)]
pub(super) struct Segment {
    pub(super) input: usize,
    pub(super) step: Id,
}

pub(super) struct Composition {
    pub(super) state: Type,
    pub(super) parameters: usize,
    pub(super) segments: Vec<Segment>,
}

/// Read a fixed sequence of walks over distinct, read-only input views.
/// Each walk starts with the result of the preceding one.
pub(super) fn composition(graph: &Graph, function: Id) -> Option<Composition> {
    let state = byte_walk_state(graph, function)?;
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("the byte walk was validated")
    };
    let segments = if let Some(walk) = byte_update(graph, function) {
        vec![Segment {
            input: 1,
            step: walk.step,
        }]
    } else {
        byte_chain::calls(graph, function)?
            .into_iter()
            .map(|call| {
                Some(Segment {
                    input: call.view + 1,
                    step: byte_update(graph, call.function)?.step,
                })
            })
            .collect::<Option<_>>()?
    };
    Some(Composition {
        state,
        parameters: params.len(),
        segments,
    })
}

/// For a changed walk order use one byte in each of two inverted inputs.
/// For a changed set of walks use one byte in an input visited on one side.
pub(super) fn distinguishing_inputs(before: &[usize], after: &[usize]) -> Option<Vec<usize>> {
    if before == after {
        return None;
    }
    let baseline: BTreeSet<_> = before.iter().copied().collect();
    let candidate: BTreeSet<_> = after.iter().copied().collect();
    if let Some(&one) = baseline.symmetric_difference(&candidate).next() {
        return Some(vec![one]);
    }
    let (a, b) = before.iter().zip(after).find(|(a, b)| a != b)?;
    Some(vec![*a, *b])
}

/// Form the exact scalar computation when listed inputs contain one byte each
/// and all other views are empty. The scratch graph is used only by the solver.
pub(super) fn single_byte_sample(
    graph: &Graph,
    composition: &Composition,
    positions: &[usize],
) -> Outcome<(Graph, Id)> {
    let mut scratch = graph.clone();
    let seed = insert_node(
        &mut scratch,
        Node::Parameter {
            name: "seed".into(),
            ty: composition.state,
        },
    )?;
    let mut params = vec![seed];
    for &input in positions {
        params.push(insert_node(
            &mut scratch,
            Node::Parameter {
                name: format!("byte{input}"),
                ty: Type::I32,
            },
        )?);
    }
    let mut result = insert_node(&mut scratch, Node::Read { binding: seed })?;
    for segment in &composition.segments {
        if let Some(index) = positions.iter().position(|input| *input == segment.input) {
            let byte = insert_node(
                &mut scratch,
                Node::Read {
                    binding: params[index + 1],
                },
            )?;
            result = insert_node(
                &mut scratch,
                Node::Call {
                    function: segment.step,
                    args: vec![result, byte],
                },
            )?;
        }
    }
    let body = insert_node(&mut scratch, Node::Block { statements: vec![] })?;
    let function = insert_node(
        &mut scratch,
        Node::Function {
            name: "sample".into(),
            params,
            body,
            returns: composition.state,
            borrows_from: None,
            result,
        },
    )?;
    Ok((scratch, function))
}
