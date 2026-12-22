//! Derive a finite machine from a typed, total byte update and a literal seed.
mod compare;
mod interpret;
pub(crate) mod schedule;
pub(crate) mod view;
pub(super) use compare::{Relation, compare, compare_with};

use crate::{
    check::{byte_report::ByteStep, signature_matches},
    model::{FileEmission, Graph, Id, Literal, Node, ReturnValue, Type},
};
use interpret::{Affine, Bindings, Interpreter, Value};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

const MODE_LIMIT: usize = 64;
const FIELD_LIMIT: usize = 16;
const EVALUATION_LIMIT: usize = 4_000_000;
const MAX_MODE_FIELDS: usize = 3;

pub(crate) struct IdentityRun {
    pub(crate) state: bool,
    pub(crate) exceptional_byte: Option<u8>,
}

pub(crate) fn identity_run(
    graph: &Graph,
    state: Id,
    byte: Id,
    update: Id,
    output: &[FileEmission],
) -> Option<IdentityRun> {
    if !matches!(
        graph.nodes.get(&state),
        Some(Node::Parameter { ty: Type::Bool, .. })
    ) {
        return None;
    }
    let mut remaining = EVALUATION_LIMIT;
    let mut interpreter = Interpreter::new(graph, 0, &mut remaining);
    [false, true].into_iter().find_map(|mode| {
        let mut exceptional_byte = None;
        let unchanged = Value::Flag(mode);
        for octet in 0..=u8::MAX {
            let input = u32::from(octet);
            let bindings = Bindings::from([
                (state, unchanged.clone()),
                (byte, Value::Word(Affine::constant(0, input))),
            ]);
            let identity = interpreter.expression(update, &bindings)? == unchanged
                && copies_octet(&mut interpreter, output, &bindings, input)?;
            if !identity && exceptional_byte.replace(octet).is_some() {
                return None;
            }
        }
        Some(IdentityRun {
            state: mode,
            exceptional_byte,
        })
    })
}

fn copies_octet(
    interpreter: &mut Interpreter<'_>,
    output: &[FileEmission],
    bindings: &Bindings,
    input: u32,
) -> Option<bool> {
    let mut copied = false;
    for emission in output {
        if let Some(condition) = emission.when {
            match interpreter.expression(condition, bindings)? {
                Value::Flag(false) => continue,
                Value::Flag(true) => {}
                _ => return None,
            }
        }
        let Value::Word(value) = interpreter.expression(emission.value, bindings)? else {
            return None;
        };
        if copied || value.literal()? != input {
            return Some(false);
        }
        copied = true;
    }
    Some(copied)
}

pub(super) struct Seeded {
    pub(super) step: ByteStep,
    pub(super) record: Id,
    pub(super) mode: Vec<Id>,
    pub(super) initial_mode: usize,
    pub(super) numbers: BTreeMap<Id, i32>,
}

#[derive(Clone, Copy)]
pub(super) enum Readout {
    Field(Id),
    Finalizer { function: Id, field: Option<Id> },
    State,
}

// Initial state can reference a shared pure initializer. Only a literal
// result from an empty, parameterless function supplies an exact seed.
fn literal_seed(graph: &Graph, value: Id) -> Option<&Node> {
    let value = graph.nodes.get(&value)?;
    let Node::Call { function, args } = value else {
        return Some(value);
    };
    let Node::Function {
        params,
        body,
        result,
        ..
    } = graph.nodes.get(function)?
    else {
        return None;
    };
    if !args.is_empty()
        || !params.is_empty()
        || !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty())
    {
        return None;
    }
    graph.nodes.get(result)
}

impl Seeded {
    pub(super) fn at(graph: &Graph, step: ByteStep, seed: Id) -> Option<Self> {
        let Node::RecordValue { record, fields } = literal_seed(graph, seed)? else {
            return None;
        };
        let state = Type::Record(*record);
        if !signature_matches(
            graph,
            step.function,
            state,
            step.in_signature_order([state, Type::I32]).into_iter(),
        ) {
            return None;
        }
        let mut numbers = BTreeMap::new();
        let mut mode = Vec::new();
        let mut initial_mode = 0;
        let explicit = fields.iter().map(|slot| {
            Some((
                slot.field,
                Literal::from_node(graph.nodes.get(&slot.value)?)?,
            ))
        });
        for initial in explicit.chain(graph.omitted_record_defaults(*record, fields).map(Some)) {
            let (field, initial) = initial?;
            match initial {
                Literal::Boolean(value) if mode.len() < MAX_MODE_FIELDS => {
                    initial_mode |= usize::from(value) << mode.len();
                    mode.push(field);
                }
                Literal::Integer(value) => {
                    numbers.insert(field, value);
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
        })
    }
}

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
        fields: BTreeMap<Id, ResultForm>,
    },
}

impl ResultForm {
    fn from(
        value: Value,
        ty: Type,
        graph: &Graph,
        selected: Option<&BTreeSet<Id>>,
    ) -> Option<Self> {
        match (value, ty) {
            (Value::Record(mut values), Type::Record(record)) => {
                let fields = graph
                    .record_fields(record)?
                    .iter()
                    .filter(|field| selected.is_none_or(|wanted| wanted.contains(field)))
                    .map(|&field| {
                        let Node::RecordField { ty, .. } = graph.nodes.get(&field)? else {
                            return None;
                        };
                        Some((field, Self::from(values.remove(&field)?, *ty, graph, None)?))
                    })
                    .collect::<Option<BTreeMap<_, _>>>()?;
                if selected.is_some_and(|wanted| wanted.len() != fields.len()) {
                    return None;
                }
                Some(Self::Record { record, fields })
            }
            (value, _) if selected.is_none() => Scalar::from(value, ty).map(Self::Scalar),
            _ => None,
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
        match self {
            Self::Scalar(Scalar::Word(word)) => include(keep, word),
            Self::Scalar(_) => {}
            Self::Record { fields, .. } => fields.values().for_each(|field| field.include(keep)),
        }
    }

    fn reduce(&mut self, keep: &[bool]) {
        match self {
            Self::Scalar(Scalar::Word(word)) => word.reduce(keep),
            Self::Scalar(_) => {}
            Self::Record { fields, .. } => fields.values_mut().for_each(|field| field.reduce(keep)),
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
        table: impl IntoIterator<Item = (usize, i32)>,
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
                    .map(|(mode, increment)| {
                        let update = initial
                            .iter()
                            .map(|_| Affine {
                                factors: vec![1],
                                offset: increment as u32,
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
        Self {
            modes,
            initial,
            start,
        }
    }

    pub(super) fn derive(
        graph: &Graph,
        source: &Seeded,
        readout: Readout,
        returns: Type,
        selected: Option<&BTreeSet<Id>>,
    ) -> Option<Self> {
        if source.numbers.len() + source.mode.len() > FIELD_LIMIT {
            return None;
        }
        let choices = std::iter::once(None).chain(source.numbers.keys().copied().map(Some));
        let mut budget = EVALUATION_LIMIT;
        for finite_word in choices {
            if let Some(model) = Self::layout(
                graph,
                source,
                finite_word,
                (readout, returns, selected),
                &mut budget,
            ) {
                return Some(model);
            }
        }
        None
    }

    fn layout(
        graph: &Graph,
        source: &Seeded,
        finite_word: Option<Id>,
        (readout, returns, selected): (Readout, Type, Option<&BTreeSet<Id>>),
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
            let result = match readout {
                Readout::Field(field) => state.get(&field)?.clone(),
                Readout::State => Value::Record(state.clone()),
                Readout::Finalizer { function, field } => {
                    let result = evaluator.call(function, vec![Value::Record(state.clone())])?;
                    if let Some(field) = field {
                        let Value::Record(mut values) = result else {
                            return None;
                        };
                        values.remove(&field)?
                    } else {
                        result
                    }
                }
            };
            finish.push(ResultForm::from(result, returns, graph, selected)?);
            let mut row = Vec::new();
            for byte in 0..=u8::MAX {
                let octet = Value::Word(Affine::constant(words.len(), u32::from(byte)));
                let Value::Record(mut output) = evaluator.call(
                    source.step.function,
                    source
                        .step
                        .in_signature_order([Value::Record(state.clone()), octet])
                        .into(),
                )?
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

fn byte_classes<'a>(
    modes: impl Iterator<Item = &'a Mode> + Clone,
    limit: usize,
) -> Option<(Vec<u8>, Vec<u8>)> {
    let mut seen = BTreeMap::new();
    let mut bytes = Vec::new();
    let mut classes = Vec::new();
    for byte in 0..=u8::MAX {
        let key = modes
            .clone()
            .map(|mode| &mode.transitions[usize::from(byte)])
            .collect::<Vec<_>>();
        let class = *seen.entry(key).or_insert_with(|| {
            let next = bytes.len() as u8;
            bytes.push(byte);
            next
        });
        if bytes.len() > limit {
            return None;
        }
        classes.push(class);
    }
    Some((classes, bytes))
}

fn include(kept: &mut [bool], word: &Affine) {
    kept.iter_mut()
        .zip(&word.factors)
        .for_each(|(include, factor)| *include |= *factor != 0);
}
