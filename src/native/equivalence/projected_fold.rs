//! Compare one public scalar across changes to the private fold state.
use super::{
    Equivalence, byte_fold, prove_condition, smt,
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
    numbers: BTreeMap<Id, i32>,
    readout: Readout,
    returns: Type,
}

#[derive(Clone, Copy)]
enum Readout {
    Field(Id),
    Finalizer(Id),
}

struct Observed {
    count: Option<Id>,
    finish: Vec<Literal>,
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
        let (value, readout) = match graph.nodes.get(&result)? {
            Node::RecordGet { value, field } => (*value, Readout::Field(*field)),
            Node::Call { function, args } => {
                let &[value] = args.as_slice() else {
                    return None;
                };
                (value, Readout::Finalizer(*function))
            }
            _ => return None,
        };
        let (step, seed) = seeded_walk(graph, value, input)?;
        let Node::RecordValue { record, fields } = graph.nodes.get(&seed)? else {
            return None;
        };
        let state_type = Type::Record(*record);
        if !signature_matches(graph, step, state_type, [state_type, Type::I32].into_iter()) {
            return None;
        }
        if let Readout::Finalizer(function) = readout
            && !signature_matches(graph, function, returns, [state_type].into_iter())
        {
            return None;
        }
        let mut numbers = BTreeMap::new();
        let mut mode = Vec::new();
        let mut initial_mode = 0;
        for slot in fields {
            match graph.nodes.get(&slot.value)? {
                Node::Bool { value } if mode.len() < MAX_MODE_FIELDS => {
                    initial_mode |= usize::from(*value) << mode.len();
                    mode.push(slot.field);
                }
                Node::I32 { value } => {
                    numbers.insert(slot.field, *value);
                }
                _ => return None,
            }
        }
        Some(Self {
            step,
            record: *record,
            mode,
            initial_mode,
            numbers,
            readout,
            returns,
        })
    }

    fn seed(&self, mode: usize, one: Option<Id>) -> Input {
        let fields = self
            .numbers
            .keys()
            .map(|&field| (field, Literal::Integer(i32::from(one == Some(field)))))
            .chain(
                self.mode
                    .iter()
                    .enumerate()
                    .map(|(bit, &field)| (field, Literal::Boolean(mode & (1 << bit) != 0))),
            )
            .collect();
        Input::Record {
            record: self.record,
            fields,
        }
    }

    fn observe(&self, graph: &Graph) -> Result<Observed, &'static str> {
        let modes = 1 << self.mode.len();
        let function = match self.readout {
            Readout::Field(field) => {
                return if let Some(bit) = self.mode.iter().position(|&id| id == field) {
                    let finish = (0..modes)
                        .map(|mode| Literal::Boolean(mode & (1 << bit) != 0))
                        .collect();
                    Ok(Observed {
                        count: None,
                        finish,
                    })
                } else {
                    let count = self.numbers.contains_key(&field).then_some(field);
                    if count.is_none() {
                        return Err("unsupported_fold_field");
                    }
                    Ok(Observed {
                        count,
                        finish: vec![Literal::Integer(0); modes],
                    })
                };
            }
            Readout::Finalizer(function) => function,
        };
        if !smt::can_lower_function(graph, function) {
            return Err("unsupported_fold_finalizer");
        }
        let mut args: Vec<_> = (0..modes).map(|mode| [self.seed(mode, None)]).collect();
        let wanted = match self.returns {
            Type::I32 => {
                args.extend(self.numbers.keys().map(|&id| [self.seed(0, Some(id))]));
                Literal::Integer(0)
            }
            Type::Bool => Literal::Boolean(false),
            _ => unreachable!("the finalizer returns an i32 or bool"),
        };
        let target = [function];
        let expected = wanted.into();
        let examples = args
            .iter()
            .map(|args| (function, target.as_slice(), args.as_slice(), &expected))
            .collect::<Vec<_>>();
        let actual = returns::probe_group(graph, &examples)
            .map_err(|_| "unobserved_fold_finalizer")?
            .into_iter()
            .map(|sample| match sample.result.actual {
                Some(ReturnValue::Scalar(value)) if value.ty() == self.returns => Some(value),
                _ => None,
            })
            .collect::<Option<Vec<_>>>()
            .filter(|actual| actual.len() == args.len())
            .ok_or("unobserved_fold_finalizer")?;
        let (finish, probes) = actual.split_at(modes);
        let mut count = None;
        if let Literal::Integer(base) = finish[0] {
            for (&field, &result) in self.numbers.keys().zip(probes) {
                if result != Literal::Integer(base) {
                    if result != Literal::Integer(base.wrapping_add(1)) || count.is_some() {
                        return Err("unproved_fold_finalizer");
                    }
                    count = Some(field);
                }
            }
        }
        // One-hot probes propose an optional counter. All integer field values
        // still participate in the symbolic check of the selected result.
        let valid = prove_condition(graph, function, Purpose::Verification, |signature| {
            smt::record_finalizer_query(graph, function, signature, &self.mode, count, finish)
        })?;
        if !valid {
            return Err("unproved_fold_finalizer");
        }
        Ok(Observed {
            count,
            finish: finish.to_vec(),
        })
    }

    fn derive(&self, graph: &Graph) -> Result<Machine, &'static str> {
        if !smt::can_lower_function(graph, self.step) {
            return Err("unsupported_fold_step");
        }
        let observed = self.observe(graph)?;
        if self.mode.is_empty() && observed.count.is_none() {
            return Ok(Machine {
                table: vec![
                    Transition {
                        mode: 0,
                        increment: 0
                    };
                    OCTETS
                ],
                mode: 0,
                count: 0,
                finish: observed.finish,
            });
        }
        let mut inputs = Vec::new();
        for index in 0..1 << self.mode.len() {
            let seed = self.seed(index, None);
            inputs.extend((0..OCTETS as i32).map(|byte| [seed.clone(), Input::I32(byte)]));
        }
        let expected = ReturnValue::Record {
            record: self.record,
            fields: observed
                .count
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
                let increment = match observed.count {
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
        let valid = prove_condition(graph, self.step, Purpose::Verification, |signature| {
            smt::record_projection_query(
                graph,
                self.step,
                self.record,
                signature,
                &self.mode,
                observed.count,
                &table,
            )
        })?;
        if !valid {
            return Err("unproved_fold_projection");
        }
        Ok(Machine {
            table,
            mode: self.initial_mode,
            count: observed.count.map_or(0, |field| self.numbers[&field]),
            finish: observed.finish,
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
    finish: Vec<Literal>,
}

impl Machine {
    fn transition(&self, mode: usize, byte: u8) -> Transition {
        self.table[mode * OCTETS + usize::from(byte)]
    }

    fn result(&self, data: &[u8]) -> Literal {
        let (mut mode, mut count) = (self.mode, self.count);
        for &byte in data {
            let next = self.transition(mode, byte);
            mode = next.mode;
            count = count.wrapping_add(next.increment);
        }
        match self.finish[mode] {
            Literal::Integer(delta) => Literal::Integer(count.wrapping_add(delta)),
            flag => flag,
        }
    }

    fn observed_step(&self, from: usize, step: Transition) -> Literal {
        match (self.finish[from], self.finish[step.mode]) {
            (Literal::Integer(before), Literal::Integer(after)) => {
                Literal::Integer(step.increment.wrapping_add(after).wrapping_sub(before))
            }
            (_, flag) => flag,
        }
    }

    /// Every prefix returns a value. From equal outputs, the next byte must
    /// either preserve equal flag results or change both integer outputs by
    /// the same amount, including the change in their final adjustments.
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
                if self.observed_step(left, a) != other.observed_step(right, b) {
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
    if before.returns != after.returns {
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
