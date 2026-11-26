//! Recognize a sequential byte fold whose only changing state is a value accumulator.
use crate::{
    check::{byte_fold_state, byte_walk_state},
    kernel::{Outcome, insert_node},
    model::{Graph, Id, Node, Operator, Type},
};
use std::collections::BTreeSet;

pub(crate) struct ByteUpdate<'a> {
    pub(crate) call: Id,
    pub(crate) step: Id,
    pub(crate) args: &'a [Id],
}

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
    let Node::Function {
        params,
        body,
        result,
        ..
    } = &graph.nodes[&function]
    else {
        unreachable!("the byte walk was validated")
    };
    let (&seed, inputs) = params.split_first().expect("the byte walk has a seed");
    let mut segments = Vec::new();
    if let Some(walk) = byte_update(graph, function) {
        segments.push(Segment {
            input: 1,
            step: walk.step,
        });
    } else {
        let Node::Block { statements } = &graph.nodes[body] else {
            return None;
        };
        let mut binding = seed;
        for &statement in statements {
            let Node::Let { ty, value, .. } = graph.nodes[&statement] else {
                return None;
            };
            if ty != state {
                return None;
            }
            append_walks(graph, value, binding, inputs, &mut segments)?;
            binding = statement;
        }
        append_walks(graph, *result, binding, inputs, &mut segments)?;
    }
    Some(Composition {
        state,
        parameters: params.len(),
        segments,
    })
}

fn append_walks(
    graph: &Graph,
    mut expression: Id,
    seed: Id,
    inputs: &[Id],
    segments: &mut Vec<Segment>,
) -> Option<()> {
    let start = segments.len();
    loop {
        match &graph.nodes[&expression] {
            Node::Read { binding } if *binding == seed => break,
            Node::Call { function, args } => {
                let &[previous, bytes] = args.as_slice() else {
                    return None;
                };
                let Node::Read { binding } = graph.nodes[&bytes] else {
                    return None;
                };
                let input = 1 + inputs.iter().position(|&id| id == binding)?;
                if segments.iter().any(|segment| segment.input == input) {
                    return None;
                }
                let step = byte_update(graph, *function)?.step;
                segments.push(Segment { input, step });
                expression = previous;
            }
            _ => return None,
        }
    }
    segments[start..].reverse();
    Some(())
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
            result,
        },
    )?;
    Ok((scratch, function))
}

pub(crate) fn byte_update(graph: &Graph, function: Id) -> Option<ByteUpdate<'_>> {
    let state_type = byte_fold_state(graph, function)?;
    let Node::Function {
        params,
        body,
        result,
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let &[seed, bytes] = params.as_slice() else {
        return None;
    };
    let node = |id| &graph.nodes[&id];
    let reads = |expression, binding| matches!(node(expression), Node::Read { binding: id } if *id == binding);
    let Node::Block { statements } = node(*body) else {
        return None;
    };
    let &[state, index, walk] = statements.as_slice() else {
        return None;
    };
    let Node::Let {
        ty, value: initial, ..
    } = node(state)
    else {
        return None;
    };
    let Node::Let {
        ty: Type::Size,
        value: start,
        ..
    } = node(index)
    else {
        return None;
    };
    if *ty != state_type
        || !reads(*initial, seed)
        || !reads(*result, state)
        || !matches!(node(*start), Node::Size { value: 0 })
    {
        return None;
    }
    let Node::While { condition, body } = node(walk) else {
        return None;
    };
    let Node::Binary {
        op: Operator::SizeLessThan,
        left,
        right,
    } = node(*condition)
    else {
        return None;
    };
    let Node::ViewLen { view } = node(*right) else {
        return None;
    };
    if !reads(*left, index) || !reads(*view, bytes) {
        return None;
    }

    let Node::Block { statements } = node(*body) else {
        return None;
    };
    let &[update, increment] = statements.as_slice() else {
        return None;
    };
    let Node::Set { binding, value } = node(increment) else {
        return None;
    };
    let Node::Binary {
        op: Operator::SizeAdd,
        left,
        right,
    } = node(*value)
    else {
        return None;
    };
    if *binding != index || !reads(*left, index) || !matches!(node(*right), Node::Size { value: 1 })
    {
        return None;
    }
    let Node::Set { binding, value } = node(update) else {
        return None;
    };
    let Node::Call {
        function: step,
        args,
    } = node(*value)
    else {
        return None;
    };
    let &[previous, byte] = args.as_slice() else {
        return None;
    };
    let Node::ViewByte { view, index: at } = node(byte) else {
        return None;
    };
    (*binding == state && reads(previous, state) && reads(*view, bytes) && reads(*at, index))
        .then_some(ByteUpdate {
            call: *value,
            step: *step,
            args,
        })
}
