//! Compare one public scalar across changes to the private fold state.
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
    mode: Vec<Id>,
    initial_mode: usize,
    visible: Visible,
}

#[derive(Clone, Copy)]
enum Visible {
    Counter { field: Id, initial: i32 },
    Flag(usize),
}

impl Visible {
    fn counter(self) -> Option<Id> {
        match self {
            Self::Counter { field, .. } => Some(field),
            Self::Flag(_) => None,
        }
    }

    fn initial_count(self) -> i32 {
        match self {
            Self::Counter { initial, .. } => initial,
            Self::Flag(_) => 0,
        }
    }

    fn result(self, mode: usize, count: i32) -> Literal {
        match self {
            Self::Counter { .. } => Literal::Integer(count),
            Self::Flag(bit) => Literal::Boolean(mode & (1 << bit) != 0),
        }
    }
}

#[derive(Clone, Copy)]
pub(super) struct Transition {
    pub(super) mode: usize,
    pub(super) increment: i32,
}

impl Projection {
    pub(super) fn recognize(graph: &Graph, target: Id) -> Option<Self> {
        let (input, result, returns) = forwarding_result(graph, target)?;
        if !matches!(returns, Type::I32 | Type::Bool) {
            return None;
        }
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
        let mut visible = None;
        let mut mode = Vec::new();
        let mut initial_mode = 0;
        for slot in fields {
            match graph.nodes.get(&slot.value)? {
                Node::Bool { value } if mode.len() < MAX_MODE_FIELDS => {
                    if slot.field == field {
                        visible = Some(Visible::Flag(mode.len()));
                    }
                    initial_mode |= usize::from(*value) << mode.len();
                    mode.push(slot.field);
                }
                Node::I32 { value } => {
                    if slot.field == field {
                        visible = Some(Visible::Counter {
                            field,
                            initial: *value,
                        });
                    }
                }
                _ => return None,
            }
        }
        Some(Self {
            step,
            record: *record,
            mode,
            initial_mode,
            visible: visible?,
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
            fields: self
                .visible
                .counter()
                .map(|field| (field, Literal::Integer(0)))
                .into_iter()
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
                let increment = match self.visible.counter() {
                    Some(field) => {
                        let Literal::Integer(value) = *fields.get(&field)? else {
                            return None;
                        };
                        value
                    }
                    None => 0,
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
                self.visible.counter(),
                &table,
            )
        })?;
        if !valid {
            return Err("unproved_fold_projection");
        }
        Ok(Machine {
            table,
            mode: self.initial_mode,
            visible: self.visible,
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
    visible: Visible,
}

impl Machine {
    fn transition(&self, mode: usize, byte: u8) -> Transition {
        self.table[mode * OCTETS + usize::from(byte)]
    }

    fn result(&self, data: &[u8]) -> Literal {
        let (mut mode, mut count) = (self.mode, self.visible.initial_count());
        for &byte in data {
            let next = self.transition(mode, byte);
            mode = next.mode;
            count = count.wrapping_add(next.increment);
        }
        self.visible.result(mode, count)
    }

    /// Every prefix returns a value. Once equal counts reach two modes, a
    /// differing increment is already a witness at the next byte. For a
    /// flag the current modes alone determine the output.
    fn distinguish(&self, other: &Self) -> Option<Vec<u8>> {
        if self.result(&[]) != other.result(&[]) {
            return Some(vec![]);
        }
        let initial = (self.mode, other.mode);
        let mut seen = BTreeSet::from([initial]);
        let mut queue = VecDeque::from([(initial, Vec::new())]);
        while let Some(((left, right), prefix)) = queue.pop_front() {
            for byte in 0..=u8::MAX {
                let a = self.transition(left, byte);
                let b = other.transition(right, byte);
                if a.increment != b.increment
                    || self.visible.result(a.mode, 0) != other.visible.result(b.mode, 0)
                {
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
    if before.visible.counter().is_some() != after.visible.counter().is_some() {
        return Err(unproved("public_result_type_changed"));
    }
    let before = before.derive(prior).map_err(unproved)?;
    let after = after.derive(candidate).map_err(unproved)?;
    Ok(before.distinguish(&after).map(|input| Counterexample {
        outputs: [&before, &after]
            .map(|machine| machine.result(&input).into())
            .into(),
        inputs: vec![Input::Bytes(input.into())],
    }))
}
