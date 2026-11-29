//! Compare finite control with affine updates to the observable state words.
use super::{
    Projection, Readout,
    interpret::{Affine, Bindings, Interpreter, Value},
};
use crate::{
    model::{Graph, Id, Input, Literal, Node, ReturnValue, Type},
    native::{equivalence::solver::Counterexample, invert_odd_u32},
};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

const MODE_LIMIT: usize = 64;
const FIELD_LIMIT: usize = 16;
const EVALUATION_LIMIT: usize = 4_000_000;
const GENERATOR_LIMIT: usize = 4096;
const EDGE_LIMIT: usize = 250_000;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
enum Symbol {
    Flag(bool),
    Word(u32),
}

impl Symbol {
    fn from(value: &Value) -> Option<Self> {
        match value {
            Value::Flag(flag) => Some(Self::Flag(*flag)),
            Value::Word(row) => row.literal().map(Self::Word),
            _ => None,
        }
    }

    fn value(self, words: usize) -> Value {
        match self {
            Self::Flag(flag) => Value::Flag(flag),
            Self::Word(word) => Value::Word(Affine::constant(words, word)),
        }
    }
}

enum Scalar {
    Flag(bool),
    Word(Affine),
}

impl Scalar {
    fn evaluate(&self, values: &[u32]) -> Literal {
        match self {
            Self::Flag(flag) => Literal::Boolean(*flag),
            Self::Word(word) => Literal::Integer(word.value(values) as i32),
        }
    }

    fn from(value: Value, ty: Type) -> Option<Self> {
        match (value, ty) {
            (Value::Flag(flag), Type::Bool) => Some(Self::Flag(flag)),
            (Value::Word(word), Type::I32) => Some(Self::Word(word)),
            _ => None,
        }
    }
}

enum ResultForm {
    Scalar(Scalar),
    Record {
        record: Id,
        fields: BTreeMap<Id, Scalar>,
    },
}

impl ResultForm {
    fn from(value: Value, ty: Type, graph: &Graph) -> Option<Self> {
        match (value, ty) {
            (Value::Record(mut values), Type::Record(record)) => {
                let fields = graph
                    .record_fields(record)?
                    .iter()
                    .map(|&field| {
                        let Node::RecordField { ty, .. } = graph.nodes.get(&field)? else {
                            return None;
                        };
                        Some((field, Scalar::from(values.remove(&field)?, *ty)?))
                    })
                    .collect::<Option<_>>()?;
                Some(Self::Record { record, fields })
            }
            (value, _) => Scalar::from(value, ty).map(Self::Scalar),
        }
    }

    fn evaluate(&self, values: &[u32]) -> ReturnValue {
        match self {
            Self::Scalar(word) => word.evaluate(values).into(),
            Self::Record { record, fields } => ReturnValue::Record {
                record: *record,
                fields: fields
                    .iter()
                    .map(|(&field, scalar)| (field, scalar.evaluate(values)))
                    .collect(),
            },
        }
    }

    fn include(&self, keep: &mut [bool]) {
        let mut add = |result: &Scalar| {
            if let Scalar::Word(word) = result {
                include(keep, word);
            }
        };
        match self {
            Self::Scalar(one) => add(one),
            Self::Record { fields, .. } => fields.values().for_each(add),
        }
    }

    fn reduce(&mut self, keep: &[bool]) {
        let remove = |result: &mut Scalar| {
            if let Scalar::Word(word) = result {
                word.reduce(keep);
            }
        };
        match self {
            Self::Scalar(one) => remove(one),
            Self::Record { fields, .. } => fields.values_mut().for_each(remove),
        }
    }
}

#[derive(Debug, Eq, Ord, PartialEq, PartialOrd)]
struct Transition {
    mode: usize,
    update: Vec<Affine>,
}

struct Mode {
    transitions: Vec<Transition>,
    finish: ResultForm,
}

pub(super) struct Machine {
    modes: Vec<Mode>,
    initial: Vec<u32>,
    start: usize,
}

impl Machine {
    pub(super) fn from_scalar_table(
        table: Vec<super::Transition>,
        start: usize,
        initial: Option<i32>,
        finish: Vec<Literal>,
    ) -> Self {
        let initial: Vec<_> = initial.into_iter().map(|word| word as u32).collect();
        let mut table = table.into_iter();
        let modes = finish
            .into_iter()
            .map(|finish| {
                let finish = ResultForm::Scalar(match finish {
                    Literal::Boolean(value) => Scalar::Flag(value),
                    Literal::Integer(offset) => Scalar::Word(Affine {
                        factors: vec![1; initial.len()],
                        offset: offset as u32,
                    }),
                    _ => unreachable!("the verified table returns a flag or a wrapping word"),
                });
                let transitions = table
                    .by_ref()
                    .take(256)
                    .map(|transition| {
                        let update = initial
                            .iter()
                            .map(|_| Affine {
                                factors: vec![1],
                                offset: transition.increment as u32,
                            })
                            .collect();
                        Transition {
                            mode: transition.mode,
                            update,
                        }
                    })
                    .collect();
                Mode {
                    transitions,
                    finish,
                }
            })
            .collect();
        Self {
            modes,
            initial,
            start,
        }
    }

    pub(super) fn derive(graph: &Graph, source: &Projection) -> Option<Self> {
        if source.numbers.len() + source.mode.len() > FIELD_LIMIT {
            return None;
        }
        let choices = std::iter::once(None).chain(source.numbers.keys().copied().map(Some));
        let mut budget = EVALUATION_LIMIT;
        for finite_word in choices {
            if let Some(model) = Self::layout(graph, source, finite_word, &mut budget) {
                return Some(model);
            }
        }
        None
    }

    fn layout(
        graph: &Graph,
        source: &Projection,
        finite_word: Option<Id>,
        budget: &mut usize,
    ) -> Option<Self> {
        let words = source
            .numbers
            .keys()
            .copied()
            .filter(|&id| Some(id) != finite_word)
            .collect::<Vec<_>>();
        let controls = source
            .mode
            .iter()
            .copied()
            .chain(finite_word)
            .collect::<Vec<_>>();
        let basis = words
            .iter()
            .enumerate()
            .map(|(index, &field)| (field, Value::Word(Affine::variable(words.len(), index))))
            .collect::<Bindings>();
        let initial_mode = source
            .mode
            .iter()
            .enumerate()
            .map(|(bit, _)| Symbol::Flag(source.initial_mode & (1 << bit) != 0))
            .chain(finite_word.map(|id| Symbol::Word(source.numbers[&id] as u32)))
            .collect::<Vec<_>>();
        let mut discovered = BTreeMap::from([(initial_mode.clone(), 0)]);
        let mut waiting = VecDeque::from([initial_mode]);
        let mut evaluator = Interpreter::new(graph, words.len(), budget);
        let mut finish = Vec::new();
        let mut edges = Vec::new();
        while let Some(current) = waiting.pop_front() {
            let mut state = basis.clone();
            state.extend(
                controls
                    .iter()
                    .copied()
                    .zip(current.into_iter().map(|value| value.value(words.len()))),
            );
            let result = match source.readout {
                Readout::Field(field) => state.get(&field)?.clone(),
                Readout::Finalizer(function) => {
                    evaluator.call(function, vec![Value::Record(state.clone())])?
                }
            };
            finish.push(ResultForm::from(result, source.returns, graph)?);
            let mut row = Vec::new();
            for byte in 0..=u8::MAX {
                let octet = Value::Word(Affine::constant(words.len(), u32::from(byte)));
                let Value::Record(mut output) =
                    evaluator.call(source.step, vec![Value::Record(state.clone()), octet])?
                else {
                    return None;
                };
                let next = controls
                    .iter()
                    .map(|id| Symbol::from(output.get(id)?))
                    .collect::<Option<Vec<_>>>()?;
                let count = discovered.len();
                let mode = *discovered.entry(next.clone()).or_insert_with(|| {
                    waiting.push_back(next);
                    count
                });
                if discovered.len() > MODE_LIMIT {
                    return None;
                }
                let update = words
                    .iter()
                    .map(|field| match output.remove(field) {
                        Some(Value::Word(word)) => Some(word),
                        _ => None,
                    })
                    .collect::<Vec<_>>();
                row.push((mode, update));
            }
            edges.push(row);
        }

        // Ignore private words when nothing observable can depend on them.
        // Keep all words used by the final result, then close that set over
        // every reachable-mode transition before accepting the abstraction.
        let mut keep = vec![false; words.len()];
        for result in &finish {
            result.include(&mut keep);
        }
        loop {
            let mut next = keep.clone();
            for (_, updates) in edges.iter().flatten() {
                for (&used, update) in keep.iter().zip(updates) {
                    if used {
                        include(&mut next, update.as_ref()?);
                    }
                }
            }
            if next == keep {
                break;
            }
            keep = next;
        }
        let modes = finish
            .into_iter()
            .zip(edges)
            .map(|(mut finish, transitions)| {
                finish.reduce(&keep);
                let transitions = transitions
                    .into_iter()
                    .map(|(mode, update)| {
                        let update = update
                            .into_iter()
                            .zip(&keep)
                            .filter(|(_, used)| **used)
                            .map(|(word, _)| {
                                let mut word = word.expect("observable updates were proven affine");
                                word.reduce(&keep);
                                word
                            })
                            .collect();
                        Transition { mode, update }
                    })
                    .collect();
                Mode {
                    transitions,
                    finish,
                }
            })
            .collect();
        let initial = words
            .iter()
            .zip(&keep)
            .filter(|(_, used)| **used)
            .map(|(id, _)| source.numbers[id] as u32)
            .collect();
        Some(Self {
            modes,
            initial,
            start: 0,
        })
    }
}

fn include(kept: &mut [bool], word: &Affine) {
    kept.iter_mut()
        .zip(&word.factors)
        .for_each(|(include, factor)| *include |= *factor != 0);
}

/// Incremental span over wrapping 32-bit words. A pivot of 2^k can only
/// eliminate its multiples. Its annihilator can itself add a tail basis row.
struct Basis(Vec<Option<Vec<u32>>>);

impl Basis {
    fn insert(&mut self, row: Vec<u32>) -> bool {
        let mut additions = false;
        let mut waiting = vec![row];
        while let Some(mut row) = waiting.pop() {
            for index in 0..row.len() {
                let value = row[index];
                if value == 0 {
                    continue;
                }
                let shift = value.trailing_zeros();
                if let Some(old) = &self.0[index] {
                    let prior = old[index].trailing_zeros();
                    if shift >= prior {
                        let factor = value >> prior;
                        for (left, &right) in row[index..].iter_mut().zip(&old[index..]) {
                            *left = left.wrapping_sub(right.wrapping_mul(factor));
                        }
                        continue;
                    }
                }
                let inverse = invert_odd_u32(value >> shift);
                for word in &mut row[index..] {
                    *word = word.wrapping_mul(inverse);
                }
                if shift != 0 {
                    let annihilator = 1u32 << (u32::BITS - shift);
                    waiting.push(
                        row.iter()
                            .map(|word| word.wrapping_mul(annihilator))
                            .collect(),
                    );
                }
                if let Some(old) = self.0[index].replace(row) {
                    waiting.push(old);
                }
                additions = true;
                break;
            }
        }
        additions
    }
}

type Pair = (usize, usize);
type Path = Vec<u8>;

struct Candidate {
    pair: Pair,
    left: Vec<u32>,
    right: Vec<u32>,
    path: Path,
}

impl Candidate {
    fn values(&self) -> Vec<u32> {
        self.left
            .iter()
            .chain(&self.right)
            .copied()
            .chain([1])
            .collect()
    }
}

fn alphabet(left: &Machine, right: &Machine) -> Vec<u8> {
    let mut keys = BTreeSet::new();
    let modes = left.modes.iter().chain(&right.modes);
    (0..=u8::MAX)
        .filter(|&byte| {
            keys.insert(
                modes
                    .clone()
                    .map(|mode| &mode.transitions[usize::from(byte)])
                    .collect::<Vec<_>>(),
            )
        })
        .collect()
}

pub(super) fn compare(left: Machine, right: Machine) -> Option<Option<Counterexample>> {
    let alphabet = alphabet(&left, &right);
    let width = left.initial.len() + right.initial.len() + 1;
    let mut reached = BTreeMap::new();
    let initial = Candidate {
        pair: (left.start, right.start),
        left: left.initial.clone(),
        right: right.initial.clone(),
        path: vec![],
    };
    let mut add = |state: &Candidate| {
        reached
            .entry(state.pair)
            .or_insert_with(|| Basis(vec![None; width]))
            .insert(state.values())
    };
    add(&initial);
    let mut waiting = VecDeque::from([initial]);
    // Preserve the full small scalar-proof domain even if every byte is a
    // distinct update. Wider report proofs have a tighter expansion limit.
    let small = left.modes.len().max(right.modes.len()) <= 8 && width <= 3;
    let generator_limit = if small { 8192 } else { GENERATOR_LIMIT };
    let edge_limit = if small {
        generator_limit * 256
    } else {
        EDGE_LIMIT
    };
    let mut generators = 1;
    let mut edges = 0;
    while let Some(state) = waiting.pop_front() {
        let a = &left.modes[state.pair.0];
        let b = &right.modes[state.pair.1];
        let before = a.finish.evaluate(&state.left);
        let after = b.finish.evaluate(&state.right);
        if before != after {
            return Some(Some(Counterexample {
                inputs: vec![Input::Bytes(state.path.into())],
                outputs: vec![before, after],
            }));
        }
        edges += alphabet.len();
        if edges > edge_limit {
            return None;
        }
        for &byte in &alphabet {
            let (a, b) = (
                &a.transitions[usize::from(byte)],
                &b.transitions[usize::from(byte)],
            );
            let mut next = Candidate {
                pair: (a.mode, b.mode),
                left: a.update.iter().map(|row| row.value(&state.left)).collect(),
                right: b.update.iter().map(|row| row.value(&state.right)).collect(),
                path: vec![],
            };
            if add(&next) {
                generators += 1;
                if generators > generator_limit {
                    return None;
                }
                next.path.extend_from_slice(&state.path);
                next.path.push(byte);
                waiting.push_back(next);
            }
        }
    }

    Some(None)
}

#[cfg(test)]
mod tests {
    use super::Basis;

    #[test]
    fn modular_span_keeps_the_tail_of_an_even_pivot() {
        let mut span = Basis(vec![None; 2]);
        assert!(span.insert(vec![2, 1]));
        assert!(!span.insert(vec![0, 1 << 31]));
        assert!(span.insert(vec![1, 0]));
        assert!(!span.insert(vec![0, 1]));
        assert!(!span.insert(vec![u32::MAX, u32::MAX]));
    }
}
