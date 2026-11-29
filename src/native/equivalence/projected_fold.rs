//! Compare a public byte counter across changes to the private fold state.
use super::{
    Equivalence, byte_fold, prove_byte_condition, smt,
    solver::{Counterexample, Purpose},
};
use crate::{
    check::signature_matches,
    model::{Graph, Id, Input, Literal, Node, ReturnValue, Type},
    native::returns,
};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

const OCTETS: usize = 256;
// Bound each compiled observation batch to 2,048 calls.
const MAX_MODE_FIELDS: usize = 3;

pub(super) struct Projection {
    step: Id,
    record: Id,
    field: Id,
    mode: Vec<Id>,
    initial_mode: usize,
    initial_count: i32,
}

#[derive(Clone, Copy)]
pub(super) struct Transition {
    pub(super) mode: usize,
    pub(super) increment: i32,
}

impl Projection {
    pub(super) fn recognize(graph: &Graph, target: Id) -> Option<Self> {
        let (input, result, Type::I32) = forwarding_result(graph, target)? else {
            return None;
        };
        let Node::RecordGet { value, field } = *graph.nodes.get(&result)? else {
            return None;
        };
        let (step, seed) = seeded_walk(graph, value, input)?;
        let Node::RecordValue { record, fields } = graph.nodes.get(&seed)? else {
            return None;
        };
        let state_type = Type::Record(*record);
        if !signature_matches(graph, step, state_type, [state_type, Type::I32].into_iter()) {
            return None;
        }
        let mut initial_count = None;
        let mut mode = Vec::new();
        let mut initial_mode = 0;
        for slot in fields {
            match graph.nodes.get(&slot.value)? {
                Node::Bool { value } if mode.len() < MAX_MODE_FIELDS => {
                    initial_mode |= usize::from(*value) << mode.len();
                    mode.push(slot.field);
                }
                Node::I32 { value } => {
                    if slot.field == field {
                        initial_count = Some(*value);
                    }
                }
                _ => return None,
            }
        }
        Some(Self {
            step,
            record: *record,
            field,
            mode,
            initial_mode,
            initial_count: initial_count?,
        })
    }

    fn derive(&self, graph: &Graph) -> Result<Machine, &'static str> {
        if !smt::can_lower_function(graph, self.step) {
            return Err("unsupported_fold_step");
        }
        let fields = graph.record_fields(self.record).expect("validated record");
        let mut inputs = Vec::new();
        for index in 0..1 << self.mode.len() {
            let fields = fields
                .iter()
                .map(|&field| {
                    let value = self
                        .mode
                        .iter()
                        .position(|&id| id == field)
                        .map_or(Literal::Integer(0), |bit| {
                            Literal::Boolean(index & (1 << bit) != 0)
                        });
                    (field, value)
                })
                .collect::<BTreeMap<_, _>>();
            let seed = Input::Record {
                record: self.record,
                fields,
            };
            inputs.extend((0..OCTETS as i32).map(|byte| [seed.clone(), Input::I32(byte)]));
        }
        let expected = ReturnValue::Record {
            record: self.record,
            fields: std::iter::once((self.field, Literal::Integer(0)))
                .chain(
                    self.mode
                        .iter()
                        .map(|&field| (field, Literal::Boolean(false))),
                )
                .collect(),
        };
        let target = [self.step];
        let examples: Vec<_> = inputs
            .iter()
            .map(|args| (self.step, target.as_slice(), args.as_slice(), &expected))
            .collect();
        let samples = returns::probe_group(graph, &examples).map_err(|_| "unobserved_fold_step")?;
        let table = samples
            .into_iter()
            .map(|sample| {
                let ReturnValue::Record { fields, .. } = sample.result.actual? else {
                    return None;
                };
                let Some(Literal::Integer(increment)) = fields.get(&self.field).copied() else {
                    return None;
                };
                let mut mode = 0;
                for (bit, id) in self.mode.iter().enumerate() {
                    let Some(&Literal::Boolean(value)) = fields.get(id) else {
                        return None;
                    };
                    mode |= usize::from(value) << bit;
                }
                Some(Transition { mode, increment })
            })
            .collect::<Option<Vec<_>>>()
            .filter(|table| table.len() == inputs.len())
            .ok_or("unobserved_fold_step")?;
        // The samples propose a table. The proof checks it with arbitrary
        // values for both the projected counter and the other integer fields.
        let valid = prove_byte_condition(graph, self.step, Purpose::Verification, |signature| {
            smt::record_projection_query(
                graph,
                self.step,
                self.record,
                signature,
                &self.mode,
                self.field,
                &table,
            )
        })?;
        if !valid {
            return Err("unproved_fold_projection");
        }
        Ok(Machine {
            table,
            mode: self.initial_mode,
            count: self.initial_count,
        })
    }
}

// An empty-body wrapper passes its sole input through without side effects.
fn forwarding_result(graph: &Graph, function: Id) -> Option<(Id, Id, Type)> {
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
    if !signature_matches(graph, function, *returns, [Type::ByteView].into_iter())
        || !matches!(graph.nodes.get(body)?, Node::Block { statements } if statements.is_empty())
    {
        return None;
    }
    Some((input, *result, *returns))
}

fn seeded_walk(graph: &Graph, expression: Id, input: Id) -> Option<(Id, Id)> {
    let reads = |expression, input| matches!(graph.nodes.get(&expression), Some(Node::Read { binding }) if *binding == input);
    let Node::Call { function, args } = graph.nodes.get(&expression)? else {
        return None;
    };
    // The literal seed can live in a shared forwarding function.
    let (fold, args, input) = match args.as_slice() {
        [argument] if reads(*argument, input) => {
            let (forwarded, result, Type::Record(_)) = forwarding_result(graph, *function)? else {
                return None;
            };
            let Node::Call { function, args } = graph.nodes.get(&result)? else {
                return None;
            };
            (*function, args, forwarded)
        }
        _ => (*function, args, input),
    };
    let &[seed, bytes] = args.as_slice() else {
        return None;
    };
    if !reads(bytes, input) {
        return None;
    }
    Some((byte_fold::byte_update(graph, fold)?.step, seed))
}

struct Machine {
    table: Vec<Transition>,
    mode: usize,
    count: i32,
}

impl Machine {
    fn transition(&self, mode: usize, byte: u8) -> Transition {
        self.table[mode * OCTETS + usize::from(byte)]
    }

    fn count(&self, data: &[u8]) -> i32 {
        let (mut mode, mut count) = (self.mode, self.count);
        for &byte in data {
            let next = self.transition(mode, byte);
            mode = next.mode;
            count = count.wrapping_add(next.increment);
        }
        count
    }

    /// Every prefix returns a value. Once equal counts reach two modes, a
    /// differing increment is already a witness at the next byte.
    fn distinguish(&self, other: &Self) -> Option<Vec<u8>> {
        if self.count != other.count {
            return Some(vec![]);
        }
        let initial = (self.mode, other.mode);
        let mut seen = BTreeSet::from([initial]);
        let mut queue = VecDeque::from([(initial, Vec::new())]);
        while let Some(((left, right), prefix)) = queue.pop_front() {
            for byte in 0..=u8::MAX {
                let a = self.transition(left, byte);
                let b = other.transition(right, byte);
                if a.increment != b.increment {
                    let mut witness = prefix;
                    witness.push(byte);
                    return Some(witness);
                }
                let pair = (a.mode, b.mode);
                if seen.insert(pair) {
                    let mut path = prefix.clone();
                    path.push(byte);
                    queue.push_back((pair, path));
                }
            }
        }
        None
    }
}

pub(super) fn compare(
    (prior, before): (&Graph, Projection),
    (candidate, after): (&Graph, Projection),
) -> Result<Option<Counterexample>, Equivalence> {
    let unproved = |reason| Equivalence::Inconclusive { reason };
    let before = before.derive(prior).map_err(unproved)?;
    let after = after.derive(candidate).map_err(unproved)?;
    Ok(before.distinguish(&after).map(|input| Counterexample {
        outputs: [&before, &after]
            .map(|machine| Literal::Integer(machine.count(&input)).into())
            .into(),
        inputs: vec![Input::Bytes(input.into())],
    }))
}
