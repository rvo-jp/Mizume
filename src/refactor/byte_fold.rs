//! Build the ordered traversal used by byte-fold construction and synthesis.
use crate::{
    check::{byte_fold_state, signature_matches, validate},
    effects::EffectIndex,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Node, Operator, Type},
};
use serde::Serialize;

#[derive(Serialize)]
pub(crate) struct Implemented {
    function: Id,
    update: Id,
    call: Id,
}

pub(crate) fn implement(graph: &mut Graph, function: Id, update: Id) -> Outcome<Implemented> {
    validate(graph)?;
    let state = byte_fold_state(graph, function).ok_or_else(|| {
        failure(
            "invalid_byte_fold_signature",
            function,
            "give the traversal a state and a byte_view, and return the same state type",
        )
    })?;
    let Node::Function {
        params,
        body,
        result,
        ..
    } = &graph.nodes[&function]
    else {
        unreachable!("a validated traversal signature belongs to a function");
    };
    if !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        || !matches!(&graph.nodes[result], Node::Hole { .. })
    {
        return Err(failure(
            "expected_byte_fold_stub",
            function,
            "select a traversal with an empty body and a return Hole",
        ));
    }
    if !signature_matches(graph, update, state, [state, Type::I32].into_iter())
        || !EffectIndex::of(graph, false).is_pure(update)
    {
        return Err(failure(
            "invalid_byte_fold_update",
            update,
            "select a complete pure function from the state and one i32 octet to the same state",
        ));
    }
    let parameters = params
        .as_slice()
        .try_into()
        .expect("a traversal has two parameters");
    let mut candidate = graph.clone();
    let (call, args) = prepare(&mut candidate, *body, *result, parameters, state)?;
    candidate.nodes.insert(
        call,
        Node::Call {
            function: update,
            args,
        },
    );
    validate(&candidate)?;
    *graph = candidate;
    Ok(Implemented {
        function,
        update,
        call,
    })
}

pub(super) fn prepare(
    graph: &mut Graph,
    body: Id,
    result: Id,
    [seed, input]: [Id; 2],
    ty: Type,
) -> Outcome<(Id, Vec<Id>)> {
    let seed = insert_node(graph, Node::Read { binding: seed })?;
    let state = insert_node(
        graph,
        Node::Let {
            name: "accumulator".into(),
            ty,
            value: seed,
        },
    )?;
    let zero = insert_node(graph, Node::Size { value: 0 })?;
    let index = insert_node(
        graph,
        Node::Let {
            name: "offset".into(),
            ty: Type::Size,
            value: zero,
        },
    )?;
    let view = insert_node(graph, Node::Read { binding: input })?;
    let length = insert_node(graph, Node::ViewLen { view })?;
    let offset = insert_node(graph, Node::Read { binding: index })?;
    let condition = insert_node(
        graph,
        Node::Binary {
            op: Operator::SizeLessThan,
            left: offset,
            right: length,
        },
    )?;

    let view = insert_node(graph, Node::Read { binding: input })?;
    let offset = insert_node(graph, Node::Read { binding: index })?;
    let byte = insert_node(
        graph,
        Node::ViewByte {
            view,
            index: offset,
        },
    )?;
    let previous = insert_node(graph, Node::Read { binding: state })?;
    let call = insert_node(graph, Node::Hole { ty })?;
    let update = insert_node(
        graph,
        Node::Set {
            binding: state,
            value: call,
        },
    )?;
    let offset = insert_node(graph, Node::Read { binding: index })?;
    let one = insert_node(graph, Node::Size { value: 1 })?;
    let advanced = insert_node(
        graph,
        Node::Binary {
            op: Operator::SizeAdd,
            left: offset,
            right: one,
        },
    )?;
    let increment = insert_node(
        graph,
        Node::Set {
            binding: index,
            value: advanced,
        },
    )?;
    let loop_body = insert_node(
        graph,
        Node::Block {
            statements: vec![update, increment],
        },
    )?;
    let walk = insert_node(
        graph,
        Node::While {
            condition,
            body: loop_body,
        },
    )?;
    graph.nodes.insert(
        body,
        Node::Block {
            statements: vec![state, index, walk],
        },
    );
    graph.nodes.insert(result, Node::Read { binding: state });
    Ok((call, vec![previous, byte]))
}
