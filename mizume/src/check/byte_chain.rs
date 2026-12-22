use super::{byte_fold_state, byte_walk_state};
use crate::model::{Graph, Id, Node};
use std::collections::BTreeSet;

pub(crate) const MAX_VIEWS: usize = 15;

pub(crate) struct ByteCall {
    pub(crate) function: Id,
    pub(crate) view: usize,
}

pub(crate) fn valid_views(views: &[usize], count: usize) -> bool {
    let mut found = BTreeSet::new();
    views.iter().all(|&view| view < count && found.insert(view))
}

/// Recognize a chain which threads the seed through one call per selected view.
pub(crate) fn calls(graph: &Graph, function: Id) -> Option<Vec<ByteCall>> {
    let state = byte_walk_state(graph, function)?;
    let Node::Function {
        params,
        body,
        result,
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let (&seed, inputs) = params.split_first()?;
    let Node::Block { statements } = graph.nodes.get(body)? else {
        return None;
    };
    let mut calls = Vec::new();
    let mut binding = seed;
    for &statement in statements {
        let Node::Let { ty, value, .. } = graph.nodes.get(&statement)? else {
            return None;
        };
        if *ty != state {
            return None;
        }
        append_calls(graph, *value, binding, inputs, &mut calls)?;
        binding = statement;
    }
    append_calls(graph, *result, binding, inputs, &mut calls)?;
    calls
        .iter()
        .all(|call| byte_fold_state(graph, call.function) == Some(state))
        .then_some(calls)
}

fn append_calls(
    graph: &Graph,
    mut expression: Id,
    seed: Id,
    inputs: &[Id],
    calls: &mut Vec<ByteCall>,
) -> Option<()> {
    let start = calls.len();
    loop {
        match graph.nodes.get(&expression)? {
            Node::Read { binding } if *binding == seed => break,
            Node::Call { function, args } => {
                let invocation = graph.invocation(*function, args)?;
                let &[previous, bytes] = invocation.arguments.as_ref() else {
                    return None;
                };
                let Node::Read { binding } = graph.nodes.get(&bytes)? else {
                    return None;
                };
                let view = inputs.iter().position(|id| id == binding)?;
                if calls.iter().any(|call| call.view == view) {
                    return None;
                }
                calls.push(ByteCall {
                    function: *function,
                    view,
                });
                expression = previous;
            }
            _ => return None,
        }
    }
    calls[start..].reverse();
    Some(())
}
