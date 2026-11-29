//! Exhaustive finite transitions over byte inputs and a nominal state.
use super::{Affine, Bindings, EVALUATION_LIMIT, Interpreter, Value, literal_seed};
use crate::model::{Graph, Id, Node, Type};
use std::collections::BTreeMap;

pub(crate) struct Table {
    pub(crate) codes: Vec<i32>,
    pub(crate) initial: usize,
    pub(crate) transitions: Vec<u8>,
}

impl Table {
    pub(crate) fn prefix_breaks(&self) -> Vec<[u8; 2]> {
        let row = &self.transitions[self.initial * 256..][..256];
        byte_ranges(
            (0..=u8::MAX)
                .zip(row)
                .filter_map(|(byte, &next)| (usize::from(next) != self.initial).then_some(byte)),
        )
    }
}

fn byte_ranges(bytes: impl IntoIterator<Item = u8>) -> Vec<[u8; 2]> {
    let mut ranges: Vec<[u8; 2]> = Vec::new();
    for byte in bytes {
        if let Some(last) = ranges.last_mut()
            && last[1].checked_add(1) == Some(byte)
        {
            last[1] = byte;
        } else {
            ranges.push([byte, byte]);
        }
    }
    ranges
}

pub(crate) fn predicate_ranges(graph: &Graph, byte: Id, predicate: Id) -> Option<Vec<[u8; 2]>> {
    let mut remaining = EVALUATION_LIMIT;
    let mut interpreter = Interpreter::new(graph, 0, &mut remaining);
    let mut matched = Vec::new();
    for octet in 0..=u8::MAX {
        let bindings = Bindings::from([(byte, Value::Word(Affine::constant(0, u32::from(octet))))]);
        match interpreter.expression(predicate, &bindings)? {
            Value::Flag(true) => matched.push(octet),
            Value::Flag(false) => {}
            _ => return None,
        }
    }
    Some(byte_ranges(matched))
}

pub(crate) fn table(graph: &Graph, state: Id, initial: Id, byte: Id, update: Id) -> Option<Table> {
    let Node::Parameter {
        ty: Type::Choice(choice),
        ..
    } = graph.nodes.get(&state)?
    else {
        return None;
    };
    let Node::Choose { variant, .. } = literal_seed(graph, initial)? else {
        return None;
    };
    let codes: Vec<_> = graph
        .choice_variants(*choice)?
        .iter()
        .map(|&id| graph.choice_variant(id).map(|(_, _, code)| code))
        .collect::<Option<_>>()?;
    if !(1..=16).contains(&codes.len()) {
        return None;
    }
    let positions = codes
        .iter()
        .enumerate()
        .map(|(index, &code)| (code, index as u8))
        .collect::<BTreeMap<_, _>>();
    let initial_code = graph.choice_variant(*variant)?.2;
    let initial = usize::from(*positions.get(&initial_code)?);
    let mut remaining = EVALUATION_LIMIT;
    let mut interpreter = Interpreter::new(graph, 0, &mut remaining);
    let mut transitions = Vec::with_capacity(codes.len() * 256);
    for &code in &codes {
        for octet in 0..=255 {
            let bindings = Bindings::from([
                (state, Value::Word(Affine::constant(0, code as u32))),
                (byte, Value::Word(Affine::constant(0, octet))),
            ]);
            let Value::Word(result) = interpreter.expression(update, &bindings)? else {
                return None;
            };
            transitions.push(*positions.get(&(result.literal()? as i32))?);
        }
    }
    Some(Table {
        codes,
        initial,
        transitions,
    })
}
