//! Recognize a sequential byte fold whose only changing state is a value accumulator.
use crate::check::byte_report::{ByteStep, byte_update};
use crate::{
    check::{byte_chain, byte_walk_state},
    kernel::{Outcome, insert_node},
    model::{Graph, Id, Node, Type},
};
use std::{borrow::Cow, collections::BTreeSet};

#[derive(Clone, Copy)]
pub(super) struct Segment {
    pub(super) input: usize,
    pub(super) step: ByteStep,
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

/// Prove the same relation after projecting a step to (state, octet).
/// The temporary adapter belongs to the step's module to keep private calls legal.
pub(super) fn canonical_step(
    graph: &Graph,
    step: ByteStep,
    state_type: Type,
) -> Outcome<(Cow<'_, Graph>, Id)> {
    if step.uses_state_first() {
        return Ok((Cow::Borrowed(graph), step.function));
    }
    let membership = graph
        .function_memberships()
        .get(&step.function)
        .map(|owner| owner.module);
    let mut trial = graph.clone();
    let state = insert_node(&mut trial, Node::parameter("state".into(), state_type))?;
    let octet = insert_node(&mut trial, Node::parameter("octet".into(), Type::I32))?;
    let a = insert_node(&mut trial, Node::Read { binding: state })?;
    let b = insert_node(&mut trial, Node::Read { binding: octet })?;
    let result = insert_node(&mut trial, step.call(a, b))?;
    let body = insert_node(&mut trial, Node::Block { statements: vec![] })?;
    let name = format!("fold_step_{}", trial.next_id);
    let function = insert_node(
        &mut trial,
        Node::Function {
            name,
            params: vec![state, octet],
            body,
            result,
            returns: state_type,
            borrows_from: None,
        },
    )?;
    if let Some(module) = membership
        && let Some(Node::Module { functions, .. }) = trial.nodes.get_mut(&module)
    {
        functions.push(function);
    }
    Ok((Cow::Owned(trial), function))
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
        Node::parameter("seed".into(), composition.state),
    )?;
    let mut params = vec![seed];
    for &input in positions {
        params.push(insert_node(
            &mut scratch,
            Node::parameter(format!("byte{input}"), Type::I32),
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
            result = insert_node(&mut scratch, segment.step.call(result, byte))?;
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
