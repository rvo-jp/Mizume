//! Recognize a sequential byte fold whose only changing state is an i32 accumulator.
use crate::{
    check::signature_matches,
    model::{Graph, Id, Node, Operator, Type},
};

pub(crate) struct ByteUpdate<'a> {
    pub(crate) call: Id,
    pub(crate) step: Id,
    pub(crate) args: &'a [Id],
}

pub(crate) fn byte_update(graph: &Graph, function: Id) -> Option<ByteUpdate<'_>> {
    if !signature_matches(
        graph,
        function,
        Type::I32,
        [Type::I32, Type::ByteView].into_iter(),
    ) {
        return None;
    }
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
        ty: Type::I32,
        value: initial,
        ..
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
    if !reads(*initial, seed)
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
