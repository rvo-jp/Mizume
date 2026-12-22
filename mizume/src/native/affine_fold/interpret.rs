//! Evaluate total SPG expressions on a known octet and symbolic state words.
use crate::model::{Graph, Id, Literal, Node, Operator};
use std::collections::BTreeMap;

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Affine {
    pub(super) factors: Vec<u32>,
    pub(super) offset: u32,
}

impl Affine {
    pub(super) fn value(&self, arguments: &[u32]) -> u32 {
        self.factors
            .iter()
            .zip(arguments)
            .fold(self.offset, |sum, (&factor, &word)| {
                sum.wrapping_add(factor.wrapping_mul(word))
            })
    }

    pub(super) fn constant(words: usize, value: u32) -> Self {
        Self {
            factors: vec![0; words],
            offset: value,
        }
    }

    pub(super) fn variable(words: usize, index: usize) -> Self {
        let mut value = Self::constant(words, 0);
        value.factors[index] = 1;
        value
    }

    pub(super) fn literal(&self) -> Option<u32> {
        self.factors
            .iter()
            .all(|&factor| factor == 0)
            .then_some(self.offset)
    }

    fn combine(mut self, other: Self, operation: impl Fn(u32, u32) -> u32) -> Self {
        debug_assert_eq!(self.factors.len(), other.factors.len());
        for (left, right) in self.factors.iter_mut().zip(other.factors) {
            *left = operation(*left, right);
        }
        self.offset = operation(self.offset, other.offset);
        self
    }

    fn scale(mut self, factor: u32) -> Self {
        for coefficient in &mut self.factors {
            *coefficient = coefficient.wrapping_mul(factor);
        }
        self.offset = self.offset.wrapping_mul(factor);
        self
    }

    pub(super) fn reduce(&mut self, retains: &[bool]) {
        let mut position = 0;
        self.factors.retain(|_| {
            let keep = retains[position];
            position += 1;
            keep
        });
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Value {
    Word(Affine),
    Flag(bool),
    Record(Bindings),
    Unknown,
}

impl Value {
    fn join(&self, other: &Self) -> Self {
        match (self, other) {
            (Self::Record(a), Self::Record(b)) => Self::Record(
                a.iter()
                    .map(|(&field, value)| (field, value.join(&b[&field])))
                    .collect(),
            ),
            (a, b) if a == b => a.clone(),
            _ => Self::Unknown,
        }
    }
}

pub(super) type Bindings = BTreeMap<Id, Value>;

pub(super) struct Interpreter<'a> {
    graph: &'a Graph,
    words: usize,
    // Includes nested pure helper calls and all mode layout attempts.
    remaining: &'a mut usize,
    calls: Vec<Id>,
}

impl<'a> Interpreter<'a> {
    pub(super) fn new(graph: &'a Graph, words: usize, remaining: &'a mut usize) -> Self {
        Self {
            graph,
            words,
            remaining,
            calls: Vec::new(),
        }
    }

    pub(super) fn call(&mut self, id: Id, args: Vec<Value>) -> Option<Value> {
        if self.calls.len() >= 64 || self.calls.contains(&id) {
            return None;
        }
        let graph = self.graph;
        let Node::Function {
            params,
            body,
            result,
            ..
        } = graph.nodes.get(&id)?
        else {
            return None;
        };
        if params.len() != args.len() {
            return None;
        }
        let mut bindings = params.iter().copied().zip(args).collect::<Bindings>();
        self.calls.push(id);
        let value = self
            .block(*body, &mut bindings)
            .and_then(|()| self.expression(*result, &bindings));
        self.calls.pop();
        value
    }

    fn visit(&mut self) -> Option<()> {
        *self.remaining = self.remaining.checked_sub(1)?;
        Some(())
    }

    fn block(&mut self, id: Id, env: &mut Bindings) -> Option<()> {
        self.visit()?;
        let graph = self.graph;
        let Node::Block { statements } = graph.nodes.get(&id)? else {
            return None;
        };
        for &statement in statements {
            self.visit()?;
            match graph.nodes.get(&statement)? {
                Node::Let { value, .. } if env.len() < 256 => {
                    let value = self.expression(*value, env)?;
                    env.insert(statement, value);
                }
                Node::Set { binding, value } => {
                    let value = self.expression(*value, env)?;
                    *env.get_mut(binding)? = value;
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    let test = self.expression(*condition, env)?;
                    let mut yes = env.clone();
                    match test {
                        Value::Flag(condition) => {
                            self.block(
                                if condition { *then_block } else { *else_block },
                                &mut yes,
                            )?;
                            for (&binding, value) in env.iter_mut() {
                                *value = yes.remove(&binding)?;
                            }
                        }
                        Value::Unknown => {
                            let mut no = env.clone();
                            self.block(*then_block, &mut yes)?;
                            self.block(*else_block, &mut no)?;
                            for (&binding, value) in env.iter_mut() {
                                *value = yes.get(&binding)?.join(no.get(&binding)?);
                            }
                        }
                        _ => return None,
                    }
                }
                _ => return None,
            }
        }
        Some(())
    }

    pub(super) fn expression(&mut self, id: Id, env: &Bindings) -> Option<Value> {
        self.visit()?;
        let graph = self.graph;
        Some(match graph.nodes.get(&id)? {
            Node::I32 { value } => Value::Word(Affine::constant(self.words, *value as u32)),
            Node::Choose { variant, .. } => {
                let (_, _, code) = graph.choice_variant(*variant)?;
                Value::Word(Affine::constant(self.words, code as u32))
            }
            Node::ChoiceCode { value } => self.expression(*value, env)?,
            Node::ChoiceIs { value, variant, .. } => {
                let left = self.expression(*value, env)?;
                let (_, _, code) = graph.choice_variant(*variant)?;
                self.binary(
                    Operator::Equal,
                    left,
                    Value::Word(Affine::constant(self.words, code as u32)),
                )?
            }
            Node::ChoiceFromCode {
                value,
                choice,
                fallback,
            } => match self.expression(*value, env)? {
                Value::Word(word) => word.literal().map_or(Value::Unknown, |code| {
                    let known = graph.choice_for_code(*choice, code as i32).is_some();
                    let fallback =
                        graph.choice_variant(*fallback).expect("checked fallback").2 as u32;
                    Value::Word(Affine::constant(
                        self.words,
                        if known { code } else { fallback },
                    ))
                }),
                Value::Unknown => Value::Unknown,
                _ => return None,
            },
            Node::Bool { value } => Value::Flag(*value),
            Node::Read { binding } => env.get(binding)?.clone(),
            Node::RecordValue { record, fields } => {
                let mut values: Bindings = fields
                    .iter()
                    .map(|slot| Some((slot.field, self.expression(slot.value, env)?)))
                    .collect::<Option<_>>()?;
                for (field, literal) in graph.omitted_record_defaults(*record, fields) {
                    let value = match literal {
                        Literal::Boolean(value) => Value::Flag(value),
                        Literal::Integer(value) => {
                            Value::Word(Affine::constant(self.words, value as u32))
                        }
                        Literal::Choice(choice) => Value::Word(Affine::constant(
                            self.words,
                            graph.code_for_choice(choice)? as u32,
                        )),
                        _ => return None,
                    };
                    values.insert(field, value);
                }
                Value::Record(values)
            }
            Node::RecordUpdate { base, fields, .. } => {
                let Value::Record(mut record) = self.expression(*base, env)? else {
                    return None;
                };
                for field in fields {
                    record.insert(field.field, self.expression(field.value, env)?);
                }
                Value::Record(record)
            }
            Node::RecordGet { value, field } => match self.expression(*value, env)? {
                Value::Record(mut fields) => fields.remove(field)?,
                Value::Unknown => Value::Unknown,
                _ => return None,
            },
            Node::Call { function, args } => {
                let invocation = graph.invocation(*function, args)?;
                let args = invocation
                    .evaluate(|id| self.expression(id, env).ok_or(()))
                    .ok()?;
                self.call(*function, args)?
            }
            Node::I32Table {
                index,
                values,
                default,
            } => match self.expression(*index, env)? {
                Value::Word(row) => row.literal().map_or(Value::Unknown, |index| {
                    let item = *values.get(index as usize).unwrap_or(default);
                    Value::Word(Affine::constant(self.words, item as u32))
                }),
                Value::Unknown => Value::Unknown,
                _ => return None,
            },
            Node::IfValue {
                condition,
                when_true,
                when_false,
                ..
            } => match self.expression(*condition, env)? {
                Value::Flag(true) => self.expression(*when_true, env)?,
                Value::Flag(false) => self.expression(*when_false, env)?,
                Value::Unknown => Value::Unknown,
                _ => return None,
            },
            Node::Binary { op, left, right } => {
                let left = self.expression(*left, env)?;
                let right = self.expression(*right, env)?;
                self.binary(*op, left, right)?
            }
            _ => return None,
        })
    }

    fn binary(&self, op: Operator, left: Value, right: Value) -> Option<Value> {
        use Value::{Flag, Unknown, Word};
        match (op, &left, &right) {
            (Operator::And, Flag(false), _) | (Operator::And, _, Flag(false)) => {
                return Some(Flag(false));
            }
            (Operator::And, Flag(true), Flag(true)) => return Some(Flag(true)),
            (Operator::Or, Flag(true), _) | (Operator::Or, _, Flag(true)) => {
                return Some(Flag(true));
            }
            (Operator::Or, Flag(false), Flag(false)) => return Some(Flag(false)),
            (_, Unknown, _) | (_, _, Unknown) => return Some(Unknown),
            _ => {}
        }
        let (Word(left), Word(right)) = (left, right) else {
            return None;
        };
        Some(match op {
            Operator::Add => Word(left.combine(right, u32::wrapping_add)),
            Operator::Subtract => Word(left.combine(right, u32::wrapping_sub)),
            Operator::Equal => left
                .combine(right, u32::wrapping_sub)
                .literal()
                .map_or(Unknown, |delta| Flag(delta == 0)),
            Operator::Multiply => {
                if let Some(factor) = left.literal() {
                    Word(right.scale(factor))
                } else if let Some(factor) = right.literal() {
                    Word(left.scale(factor))
                } else {
                    Unknown
                }
            }
            Operator::LessThan
            | Operator::BitAnd
            | Operator::BitXor
            | Operator::LogicalShiftRight
            | Operator::RotateLeft => match (left.literal(), right.literal()) {
                (Some(a), Some(b)) => match op {
                    Operator::LessThan => Flag((a as i32) < (b as i32)),
                    Operator::BitAnd => Word(Affine::constant(self.words, a & b)),
                    Operator::BitXor => Word(Affine::constant(self.words, a ^ b)),
                    Operator::LogicalShiftRight => {
                        Word(Affine::constant(self.words, a.wrapping_shr(b)))
                    }
                    Operator::RotateLeft => Word(Affine::constant(self.words, a.rotate_left(b))),
                    _ => unreachable!(),
                },
                _ => Unknown,
            },
            _ => return None,
        })
    }
}
