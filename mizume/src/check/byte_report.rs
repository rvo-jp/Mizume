//! Recognize ordered view folds and reports shared with file traversal.
use super::{byte_fold_state, fold, signature_matches};
use crate::model::{FoldInput, FoldSource, Graph, Id, Node, Operator, Type};

/// The two logical operands of a byte update, in the implementation's slots.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) struct ByteStep {
    pub(crate) function: Id,
    state_first: bool,
}

impl ByteStep {
    pub(crate) fn state_then_octet(function: Id) -> Self {
        Self {
            function,
            state_first: true,
        }
    }

    pub(crate) fn uses_state_first(self) -> bool {
        self.state_first
    }

    fn state_and_octet(self, args: &[Id]) -> Option<(Id, Id)> {
        let &[first, second] = args else {
            return None;
        };
        if self.state_first {
            Some((first, second))
        } else {
            Some((second, first))
        }
    }

    pub(crate) fn in_signature_order<T>(self, [state, octet]: [T; 2]) -> [T; 2] {
        if self.state_first {
            [state, octet]
        } else {
            [octet, state]
        }
    }

    pub(crate) fn call(self, state: Id, octet: Id) -> Node {
        Node::call(
            self.function,
            self.in_signature_order([state, octet]).into(),
        )
    }
}

pub(crate) struct ByteUpdate {
    pub(crate) call: Id,
    pub(crate) step: ByteStep,
}

pub(crate) fn byte_update(graph: &Graph, function: Id) -> Option<ByteUpdate> {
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
    let node = |id| graph.nodes.get(&id);
    let reads = |expression, binding| matches!(node(expression), Some(Node::Read { binding: id }) if *id == binding);
    let Node::Block { statements } = node(*body)? else {
        return None;
    };
    let &[state, index, walk] = statements.as_slice() else {
        return None;
    };
    let Node::Let {
        ty, value: initial, ..
    } = node(state)?
    else {
        return None;
    };
    let Node::Let {
        ty: Type::Size,
        value: start,
        ..
    } = node(index)?
    else {
        return None;
    };
    if *ty != state_type
        || !reads(*initial, seed)
        || !reads(*result, state)
        || !matches!(node(*start), Some(Node::Size { value: 0 }))
    {
        return None;
    }
    let Node::While { condition, body } = node(walk)? else {
        return None;
    };
    let Node::Binary {
        op: Operator::SizeLessThan,
        left,
        right,
    } = node(*condition)?
    else {
        return None;
    };
    let Node::ViewLen { view } = node(*right)? else {
        return None;
    };
    if !reads(*left, index) || !reads(*view, bytes) {
        return None;
    }

    let Node::Block { statements } = node(*body)? else {
        return None;
    };
    let &[update, increment] = statements.as_slice() else {
        return None;
    };
    let Node::Set { binding, value } = node(increment)? else {
        return None;
    };
    let Node::Binary {
        op: Operator::SizeAdd,
        left,
        right,
    } = node(*value)?
    else {
        return None;
    };
    if *binding != index
        || !reads(*left, index)
        || !matches!(node(*right), Some(Node::Size { value: 1 }))
    {
        return None;
    }
    let Node::Set { binding, value } = node(update)? else {
        return None;
    };
    let Node::Call {
        function: step,
        args,
    } = node(*value)?
    else {
        return None;
    };
    let invocation = graph.invocation(*step, args)?;
    let &[a, b] = invocation.arguments.as_ref() else {
        return None;
    };
    let state_first = reads(a, state);
    let (previous, byte) = if state_first { (a, b) } else { (b, a) };
    let Node::ViewByte { view, index: at } = node(byte)? else {
        return None;
    };
    (*binding == state && reads(previous, state) && reads(*view, bytes) && reads(*at, index))
        .then_some(ByteUpdate {
            call: *value,
            step: ByteStep {
                function: *step,
                state_first,
            },
        })
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Readout {
    State,
    Field(Id),
    Finalizer(Id),
}

pub(crate) struct Report {
    pub(crate) update: ByteUpdate,
    pub(crate) initial: Id,
    pub(crate) state: Type,
    pub(crate) result: Type,
    pub(crate) readout: Readout,
}

impl Report {
    pub(crate) fn from_view(graph: &Graph, function: Id) -> Option<Self> {
        let (input, expression, result) = expression_result(graph, function, Type::ByteView)?;
        let (readout, folded) = match graph.nodes.get(&expression)? {
            Node::RecordGet { value, field } => (Readout::Field(*field), *value),
            Node::Call { function, args } if args.len() == 1 => (
                Readout::Finalizer(*function),
                graph.call_arguments(expression)?[0],
            ),
            _ => (Readout::State, expression),
        };
        let ((update, initial, state), readout) = match view_fold(graph, folded, input) {
            Some(walk) => (walk, readout),
            None if folded != expression => (view_fold(graph, expression, input)?, Readout::State),
            None => return None,
        };
        let valid = match readout {
            Readout::State => state == result,
            Readout::Field(field) => {
                let Type::Record(record) = state else {
                    return None;
                };
                graph.record_fields(record)?.contains(&field)
                    && matches!(graph.nodes.get(&field),
                    Some(Node::RecordField { ty, .. }) if *ty == result)
            }
            Readout::Finalizer(function) => {
                signature_matches(graph, function, result, [state].into_iter())
            }
        };
        valid.then_some(Self {
            update,
            initial,
            state,
            result,
            readout,
        })
    }

    pub(crate) fn shared_initializer(&self, graph: &Graph) -> Option<Id> {
        let Node::Call { function, args } = graph.nodes.get(&self.initial)? else {
            return None;
        };
        if !args.is_empty()
            || !signature_matches(graph, *function, self.state, std::iter::empty())
            || fold::unsupported(graph, *function).is_some()
            || matches!(self.readout, Readout::Finalizer(result) if fold::unsupported(graph, result).is_some())
        {
            return None;
        }
        Some(*function)
    }

    pub(super) fn file_update(&self, graph: &Graph, file: Id, capacity: u32) -> Option<Id> {
        let Some((input, expression, result)) = expression_result(graph, file, Type::Path) else {
            return None;
        };
        if result != self.result {
            return None;
        }
        self.traversal_update(graph, input, expression, capacity)
    }

    pub(super) fn traversal_update(
        &self,
        graph: &Graph,
        input: Id,
        expression: Id,
        capacity: u32,
    ) -> Option<Id> {
        let shared = self.shared_initializer(graph);
        let folded = match (self.readout, graph.nodes.get(&expression)) {
            (Readout::State, _) => expression,
            (
                Readout::Field(field),
                Some(Node::RecordGet {
                    value,
                    field: observed,
                }),
            ) if field == *observed => *value,
            (
                Readout::Finalizer(function),
                Some(Node::Call {
                    function: observed,
                    args,
                }),
            ) if function == *observed && args.len() == 1 => {
                let Some(args) = graph.call_arguments(expression) else {
                    return None;
                };
                args[0]
            }
            _ => return None,
        };
        let node = graph.nodes.get(&folded)?;
        let Node::FoldFile {
            state,
            initial,
            update,
            max_buffer_bytes,
            status: None,
            until: None,
            output: None,
            ..
        } = node
        else {
            return None;
        };
        let FoldSource::Path {
            path,
            stdin_max_bytes: None,
        } = FoldSource::selected(node)?
        else {
            return None;
        };
        let FoldInput::Byte(byte) = FoldInput::selected(node)? else {
            return None;
        };
        let reads = |id, binding| matches!(graph.nodes.get(&id), Some(Node::Read { binding: target }) if *target == binding);
        (*max_buffer_bytes == capacity
            && reads(path, input)
            && matches!((shared, graph.nodes.get(initial)),
                (Some(function), Some(Node::Call { function: actual, args })) if function == *actual && args.is_empty())
            && matches!(graph.nodes.get(update), Some(Node::Call { function, .. }) if *function == self.update.step.function)
            && graph
                .call_arguments(*update)
                .and_then(|args| self.update.step.state_and_octet(args))
                .is_some_and(|(value, octet)| reads(value, *state) && reads(octet, byte)))
            .then_some(*update)
    }
}

fn expression_result(graph: &Graph, function: Id, input_type: Type) -> Option<(Id, Id, Type)> {
    let Node::Function {
        params,
        body,
        result,
        returns,
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let &[input] = params.as_slice() else {
        return None;
    };
    if !signature_matches(graph, function, *returns, [input_type].into_iter())
        || !matches!(graph.nodes.get(body)?, Node::Block { statements } if statements.is_empty())
    {
        return None;
    }
    Some((input, *result, *returns))
}

fn view_fold(graph: &Graph, expression: Id, input: Id) -> Option<(ByteUpdate, Id, Type)> {
    let reads = |expression, input| matches!(graph.nodes.get(&expression), Some(Node::Read { binding }) if *binding == input);
    let Node::Call { function, .. } = graph.nodes.get(&expression)? else {
        return None;
    };
    let args = graph.call_arguments(expression)?;
    let (fold, args, input) = match args {
        [argument] if reads(*argument, input) => {
            let (forwarded, result, _) = expression_result(graph, *function, Type::ByteView)?;
            let Node::Call { function, .. } = graph.nodes.get(&result)? else {
                return None;
            };
            (*function, graph.call_arguments(result)?, forwarded)
        }
        _ => (*function, args, input),
    };
    let &[seed, bytes] = args else {
        return None;
    };
    if !reads(bytes, input) {
        return None;
    }
    Some((
        byte_update(graph, fold)?,
        seed,
        byte_fold_state(graph, fold)?,
    ))
}
