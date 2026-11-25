//! Translate the total, effect-free scalar fragment to quantifier-free bit vectors.
use crate::model::{Graph, Id, Literal, Node, Operator, Type};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
};

const MAX_VISITS: usize = 4096;
const MAX_DEPTH: usize = 64;
const MAX_PARAMETERS: usize = 16;
const MAX_RECORD_BITS: u32 = 4096;

pub(super) type Lowered<T> = Result<T, Unsupported>;

#[derive(Clone, Copy)]
pub(super) struct Unsupported {
    pub node: Id,
    pub reason: &'static str,
}

impl Unsupported {
    fn at<T>(node: Id, reason: &'static str) -> Lowered<T> {
        Err(Self { node, reason })
    }
}

#[derive(Eq, PartialEq)]
pub(super) struct Signature {
    pub params: Vec<Type>,
    pub returns: Type,
}

impl Signature {
    pub(super) fn for_function(graph: &Graph, id: Id) -> Lowered<Self> {
        Self::read(graph, id, false)
    }

    fn read(graph: &Graph, id: Id, records: bool) -> Lowered<Self> {
        let Some(Node::Function {
            params, returns, ..
        }) = graph.nodes.get(&id)
        else {
            return Unsupported::at(id, "missing_function");
        };
        if params.len() > MAX_PARAMETERS {
            return Unsupported::at(id, "parameter_limit");
        }
        if !supported_type(*returns, records) {
            return Unsupported::at(id, "non_scalar_return");
        }
        let params = params
            .iter()
            .map(|&param| match graph.nodes.get(&param) {
                Some(Node::Parameter { ty, .. }) if supported_type(*ty, records) => Ok(*ty),
                _ => Unsupported::at(param, "non_scalar_parameter"),
            })
            .collect::<Lowered<_>>()?;
        Ok(Self {
            params,
            returns: *returns,
        })
    }
}

fn supported_type(ty: Type, records: bool) -> bool {
    ty.is_native_scalar() || records && matches!(ty, Type::Record(_))
}

fn sort(ty: Type) -> Option<&'static str> {
    match ty {
        Type::Bool => Some("Bool"),
        Type::I32 => Some("(_ BitVec 32)"),
        Type::Size => Some("(_ BitVec 64)"),
        _ => None,
    }
}

fn bit_vector(value: u64, width: u32) -> String {
    format!("(_ bv{value} {width})")
}

fn literal(value: Literal) -> String {
    match value {
        Literal::Integer(i) => bit_vector(u64::from(i as u32), 32),
        Literal::Boolean(b) => b.to_string(),
        Literal::Size { size } => bit_vector(size, 64),
    }
}

type Environment = BTreeMap<Id, String>;

#[derive(Default)]
struct Body {
    bindings: Vec<(String, String)>,
}

impl Body {
    fn bind(&mut self, expression: String) -> String {
        let name = format!("v{}", self.bindings.len());
        self.bindings.push((name.clone(), expression));
        name
    }

    fn write(&self, definitions: &mut String, result: &str) {
        for (name, expression) in &self.bindings {
            writeln!(definitions, "  (let (({name} {expression}))").unwrap();
        }
        write!(definitions, "    {result}").unwrap();
        for _ in &self.bindings {
            definitions.push(')');
        }
    }
}

struct Lower<'a> {
    graph: &'a Graph,
    phase: &'static str,
    active: BTreeSet<Id>,
    defined: BTreeSet<Id>,
    definitions: String,
    visits: usize,
    record_widths: BTreeMap<Id, u32>,
    packed_fields: BTreeMap<Id, PackedField>,
}

#[derive(Clone, Copy)]
struct PackedField {
    ty: Type,
    offset: u32,
    width: u32,
}

impl<'a> Lower<'a> {
    fn new(graph: &'a Graph, phase: &'static str) -> Self {
        Self {
            graph,
            phase,
            active: BTreeSet::new(),
            defined: BTreeSet::new(),
            definitions: String::new(),
            visits: 0,
            record_widths: BTreeMap::new(),
            packed_fields: BTreeMap::new(),
        }
    }

    fn visit(&mut self, id: Id, depth: usize) -> Lowered<()> {
        self.visits += 1;
        if depth > MAX_DEPTH || self.visits > MAX_VISITS {
            return Unsupported::at(id, "translation_limit");
        }
        Ok(())
    }

    fn symbol(&self, function: Id) -> String {
        format!("{}_f{function}", self.phase)
    }

    fn record_width(&mut self, record: Id) -> Lowered<u32> {
        if let Some(&width) = self.record_widths.get(&record) {
            return Ok(width);
        }
        let fields = self
            .graph
            .record_fields(record)
            .expect("record was validated");
        let mut offset = 0;
        // The last declared component occupies the least significant bits.
        for &field in fields.iter().rev() {
            let Node::RecordField { ty, .. } = self.graph.nodes[&field] else {
                unreachable!("record field was validated");
            };
            let width = match ty {
                Type::I32 => 32,
                Type::Bool => 1,
                Type::Size => 64,
                _ => unreachable!("record fields are validated scalars"),
            };
            if offset + width > MAX_RECORD_BITS {
                return Unsupported::at(record, "record_width_limit");
            }
            self.packed_fields
                .insert(field, PackedField { ty, offset, width });
            offset += width;
        }
        let width = offset.max(1); // The empty record has one possible value.
        self.record_widths.insert(record, width);
        Ok(width)
    }

    fn type_sort(&mut self, ty: Type) -> Lowered<String> {
        if let Type::Record(record) = ty {
            Ok(format!("(_ BitVec {})", self.record_width(record)?))
        } else {
            Ok(sort(ty).expect("function signature was checked").to_owned())
        }
    }

    fn function(&mut self, id: Id, depth: usize) -> Lowered<()> {
        self.visit(id, depth)?;
        if self.defined.contains(&id) {
            return Ok(());
        }
        if !self.active.insert(id) {
            return Unsupported::at(id, "recursive_call");
        }
        let signature = Signature::read(self.graph, id, true)?;
        let Node::Function {
            params,
            body,
            result,
            ..
        } = &self.graph.nodes[&id]
        else {
            unreachable!("signature was checked");
        };
        let formals: Vec<_> = (0..params.len())
            .map(|position| format!("p{position}"))
            .collect();
        let formal_sorts = signature
            .params
            .iter()
            .map(|&ty| self.type_sort(ty))
            .collect::<Lowered<Vec<_>>>()?;
        let return_sort = self.type_sort(signature.returns)?;
        let mut env = params
            .iter()
            .copied()
            .zip(formals.iter().cloned())
            .collect();
        let mut slots = Body::default();
        self.block(*body, &mut env, &mut slots, depth + 1)?;
        let result = self.expression(*result, &env, &mut slots, depth + 1)?;
        let name = self.symbol(id);
        write!(&mut self.definitions, "(define-fun {name} (").unwrap();
        for (name, sort) in formals.iter().zip(formal_sorts) {
            write!(&mut self.definitions, "({name} {sort})").unwrap();
        }
        writeln!(&mut self.definitions, ") {return_sort}").unwrap();
        slots.write(&mut self.definitions, &result);
        self.definitions.push_str(")\n");
        self.active.remove(&id);
        self.defined.insert(id);
        Ok(())
    }

    fn block(
        &mut self,
        id: Id,
        env: &mut Environment,
        values: &mut Body,
        depth: usize,
    ) -> Lowered<()> {
        self.visit(id, depth)?;
        let Node::Block { statements } = &self.graph.nodes[&id] else {
            unreachable!("block was validated");
        };
        for &statement in statements {
            self.visit(statement, depth)?;
            match self.graph.nodes[&statement] {
                Node::Let { ty, value, .. } if supported_type(ty, true) => {
                    let initialized = self.expression(value, env, values, depth + 1)?;
                    env.insert(statement, initialized);
                }
                Node::Set { binding, value } => {
                    let assigned = self.expression(value, env, values, depth + 1)?;
                    env.insert(binding, assigned);
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    let guard = self.expression(condition, env, values, depth + 1)?;
                    let mut then_env = env.clone();
                    let mut else_env = env.clone();
                    self.block(then_block, &mut then_env, values, depth + 1)?;
                    self.block(else_block, &mut else_env, values, depth + 1)?;
                    for (&binding, value) in env.iter_mut() {
                        let a = &then_env[&binding];
                        let b = &else_env[&binding];
                        *value = if a == b {
                            a.clone()
                        } else {
                            values.bind(format!("(ite {guard} {a} {b})"))
                        };
                    }
                }
                _ => return Unsupported::at(statement, "unsupported_statement"),
            }
        }
        Ok(())
    }

    fn expression(
        &mut self,
        id: Id,
        env: &Environment,
        values: &mut Body,
        depth: usize,
    ) -> Lowered<String> {
        self.visit(id, depth)?;
        let expression = match &self.graph.nodes[&id] {
            Node::I32 { value } => return Ok(literal(Literal::Integer(*value))),
            Node::Bool { value } => return Ok(literal(Literal::Boolean(*value))),
            Node::Size { value } => return Ok(literal(Literal::Size { size: *value })),
            Node::Read { binding } => {
                return env.get(binding).cloned().ok_or(Unsupported {
                    node: id,
                    reason: "non_scalar_binding",
                });
            }
            Node::SizeLowI32 { value } => {
                let term = self.expression(*value, env, values, depth + 1)?;
                format!("((_ extract 31 0) {term})")
            }
            Node::RecordValue { record, fields } => {
                self.record_width(*record)?;
                let mut items = BTreeMap::new();
                for field in fields {
                    let term = self.expression(field.value, env, values, depth + 1)?;
                    let term = if self.packed_fields[&field.field].ty == Type::Bool {
                        format!("(ite {term} #b1 #b0)")
                    } else {
                        term
                    };
                    items.insert(field.field, term);
                }
                let order = self
                    .graph
                    .record_fields(*record)
                    .expect("record was validated");
                match order {
                    [] => return Ok("#b0".to_owned()),
                    [field] => items.remove(field).expect("field was validated"),
                    fields => {
                        let ordered: Vec<_> = fields.iter().map(|id| items[id].as_str()).collect();
                        format!("(concat {})", ordered.join(" "))
                    }
                }
            }
            Node::RecordGet { value, field } => {
                let term = self.expression(*value, env, values, depth + 1)?;
                let layout = self.packed_fields[field];
                let highest = layout.offset + layout.width - 1;
                let extracted = format!("((_ extract {highest} {}) {term})", layout.offset);
                if layout.ty == Type::Bool {
                    format!("(= {extracted} #b1)")
                } else {
                    extracted
                }
            }
            Node::Binary { op, left, right } => {
                let left = self.expression(*left, env, values, depth + 1)?;
                let right = self.expression(*right, env, values, depth + 1)?;
                binary(*op, &left, &right)
            }
            Node::Call { function, args } => {
                let args = args
                    .iter()
                    .map(|arg| self.expression(*arg, env, values, depth + 1))
                    .collect::<Lowered<Vec<_>>>()?;
                self.function(*function, depth + 1)?;
                invoke(&self.symbol(*function), &args)
            }
            _ => return Unsupported::at(id, "unsupported_expression"),
        };
        Ok(values.bind(expression))
    }
}

fn invoke(name: &str, args: &[String]) -> String {
    if args.is_empty() {
        name.to_owned()
    } else {
        format!("({name} {})", args.join(" "))
    }
}

fn binary(operator: Operator, left: &str, right: &str) -> String {
    let op = match operator {
        Operator::Add | Operator::SizeAdd => "bvadd",
        Operator::Subtract | Operator::SizeSubtract => "bvsub",
        Operator::Multiply => "bvmul",
        Operator::BitXor => "bvxor",
        Operator::LessThan => "bvslt",
        Operator::SizeLessThan => "bvult",
        Operator::Equal => "=",
        Operator::And => "and",
        Operator::Or => "or",
        Operator::LogicalShiftRight => {
            return format!("(bvlshr {left} (bvand {right} (_ bv31 32)))");
        }
        Operator::RotateLeft => {
            return format!(
                "(let ((shift (bvand {right} (_ bv31 32)))) (bvor (bvshl {left} shift) (bvlshr {left} (bvsub (_ bv32 32) shift))))"
            );
        }
    };
    format!("({op} {left} {right})")
}

pub(super) const BEFORE: &str = "output_before";
pub(super) const AFTER: &str = "output_after";

pub(super) fn arguments(signature: &Signature) -> Vec<String> {
    (0..signature.params.len())
        .map(|index| format!("arg{index}"))
        .collect()
}

pub(super) fn query(
    prior: &Graph,
    candidate: &Graph,
    prior_target: Id,
    target: Id,
    signature: &Signature,
) -> Result<String, (&'static str, Unsupported)> {
    let mut before = Lower::new(prior, "before");
    let mut after = Lower::new(candidate, "after");
    before
        .function(prior_target, 0)
        .map_err(|failure| ("baseline", failure))?;
    after
        .function(target, 0)
        .map_err(|failure| ("candidate", failure))?;
    let args = arguments(signature);
    let mut query = "(set-logic QF_BV)\n(set-option :produce-models true)\n(set-option :pp.bv-literals false)\n".to_owned();
    query.push_str(&before.definitions);
    query.push_str(&after.definitions);
    for (name, ty) in args.iter().zip(&signature.params) {
        writeln!(query, "(declare-const {name} {})", sort(*ty).unwrap()).unwrap();
    }
    let ty = sort(signature.returns).unwrap();
    for (output, implementation, function) in
        [(BEFORE, &before, prior_target), (AFTER, &after, target)]
    {
        let call = invoke(&implementation.symbol(function), &args);
        writeln!(query, "(define-fun {output} () {ty} {call})").unwrap();
    }
    writeln!(query, "(assert (distinct {BEFORE} {AFTER}))").unwrap();
    Ok(query)
}
