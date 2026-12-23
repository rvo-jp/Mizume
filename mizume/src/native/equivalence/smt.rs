//! Translate total, effect-free computations into bit-vector proof obligations.
mod determination;
mod modular;
use super::{
    affine_table_columns,
    projected_fold::Transition,
    shape::{Boundary, ValueShape, field_symbol},
    solver::Strategy,
};
use crate::{
    check::byte_report::ByteStep,
    model::{
        DomainDirection, EdgeKind, Graph, Id, Literal, Node, Operator, PredicateArgument, Type,
    },
};
pub(super) use determination::{
    EstablishedDetermination, Query as DeterminationQuery, determination_query,
    smallest_open_region,
};
pub(crate) use modular::AbstractCaller;
use std::{
    borrow::Cow,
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

#[derive(Eq, Ord, PartialEq, PartialOrd)]
struct Signature {
    params: Vec<Type>,
    returns: Type,
}

impl Signature {
    fn read(graph: &Graph, id: Id) -> Lowered<Self> {
        let Some(Node::Function {
            params, returns, ..
        }) = graph.nodes.get(&id)
        else {
            return Unsupported::at(id, "missing_function");
        };
        if params.len() > MAX_PARAMETERS {
            return Unsupported::at(id, "parameter_limit");
        }
        if !supported_type(*returns) {
            return Unsupported::at(id, "non_scalar_return");
        }
        let params = params
            .iter()
            .map(|&param| match graph.nodes.get(&param) {
                Some(Node::Parameter { ty, .. }) if supported_type(*ty) => Ok(*ty),
                _ => Unsupported::at(param, "non_scalar_parameter"),
            })
            .collect::<Lowered<_>>()?;
        Ok(Self {
            params,
            returns: *returns,
        })
    }
}

/// An entry into a proof uses either declared parameter order or the two
/// logical operands of a recognized byte update.
#[derive(Clone, Copy)]
pub(super) struct ComparisonFunction<'a> {
    pub(super) graph: &'a Graph,
    pub(super) id: Id,
    reverse_pair: bool,
}

impl<'a> From<(&'a Graph, Id)> for ComparisonFunction<'a> {
    fn from((graph, id): (&'a Graph, Id)) -> Self {
        Self {
            graph,
            id,
            reverse_pair: false,
        }
    }
}

impl<'a> From<(&'a Graph, ByteStep)> for ComparisonFunction<'a> {
    fn from((graph, step): (&'a Graph, ByteStep)) -> Self {
        Self {
            graph,
            id: step.function,
            reverse_pair: !step.uses_state_first(),
        }
    }
}

impl ComparisonFunction<'_> {
    pub(super) fn boundary(self) -> Lowered<Boundary> {
        let mut boundary = Boundary::for_function(self.graph, self.id)?;
        if self.reverse_pair {
            boundary.params.swap(0, 1);
        }
        Ok(boundary)
    }
}

impl Boundary {
    pub(super) fn for_function(graph: &Graph, id: Id) -> Lowered<Self> {
        let signature = Signature::read(graph, id)?;
        let params: Vec<_> = signature
            .params
            .into_iter()
            .map(|ty| ValueShape::for_type(graph, ty))
            .collect();
        let returns = ValueShape::for_type(graph, signature.returns);
        let mut choices = BTreeMap::new();
        for shape in params.iter().chain([&returns]) {
            for (_, ty) in shape.scalars("") {
                if sort(ty).is_none() {
                    return Unsupported::at(id, "unsupported_value_type");
                }
                if let Type::Choice(choice) = ty {
                    choices.entry(choice).or_insert_with(|| {
                        graph
                            .choice_variants(choice)
                            .expect("checked choice type")
                            .iter()
                            .map(|&variant| {
                                let Node::ChoiceVariant { code, .. } = graph.nodes[&variant] else {
                                    unreachable!("checked choice variant");
                                };
                                (code, variant)
                            })
                            .collect()
                    });
                }
            }
        }
        Ok(Self {
            params,
            returns,
            choices,
        })
    }
}

fn supported_type(ty: Type) -> bool {
    sort(ty).is_some() || matches!(ty, Type::Record(_))
}

fn sort(ty: Type) -> Option<&'static str> {
    match ty {
        Type::Bool => Some("Bool"),
        Type::I32 | Type::Choice(_) => Some("(_ BitVec 32)"),
        Type::Size | Type::I64 | Type::F64 => Some("(_ BitVec 64)"),
        _ => None,
    }
}

pub(super) fn bit_vector(value: u64, width: u32) -> String {
    format!("(_ bv{value} {width})")
}

fn literal(value: Literal) -> String {
    match value {
        Literal::Integer(i) => bit_vector(u64::from(i as u32), 32),
        Literal::Boolean(b) => b.to_string(),
        Literal::Size { size } => bit_vector(size, 64),
        Literal::I64 { i64 } => bit_vector(i64 as u64, 64),
        Literal::Choice(_) => unreachable!("choice constants use the module declaration"),
        Literal::F64 { f64 } => bit_vector(f64.bits(), 64),
    }
}

type Environment = BTreeMap<Id, String>;

#[derive(Default, Eq, Ord, PartialEq, PartialOrd)]
struct Body {
    bindings: Vec<(String, String)>,
    calls: Option<Vec<modular::AbstractCall>>,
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
    integer_holes: &'a [Id],
    phase: &'a str,
    active: BTreeSet<Id>,
    defined: BTreeSet<Id>,
    definitions: String,
    visits: usize,
    uses_tables: bool,
    record_widths: BTreeMap<Id, u32>,
    packed_fields: BTreeMap<Id, PackedField>,
    determinations: Option<determination::Premises<'a>>,
}

#[derive(Clone, Copy)]
struct PackedField {
    ty: Type,
    offset: u32,
    width: u32,
}

impl PackedField {
    fn extract(self, source: &str) -> String {
        let highest = self.offset + self.width - 1;
        let extracted = format!("((_ extract {highest} {}) {source})", self.offset);
        if self.ty == Type::Bool {
            format!("(= {extracted} #b1)")
        } else {
            extracted
        }
    }
}

fn bit_term(ty: Type, term: String) -> String {
    if ty == Type::Bool {
        format!("(ite {term} #b1 #b0)")
    } else {
        term
    }
}

fn pack(terms: Vec<String>) -> String {
    match terms.as_slice() {
        [] => "#b0".to_owned(),
        [single] => single.clone(),
        _ => format!("(concat {})", terms.join(" ")),
    }
}

impl<'a> Lower<'a> {
    fn new(graph: &'a Graph, phase: &'a str) -> Self {
        Self {
            graph,
            integer_holes: &[],
            phase,
            active: BTreeSet::new(),
            defined: BTreeSet::new(),
            definitions: String::new(),
            visits: 0,
            uses_tables: false,
            record_widths: BTreeMap::new(),
            packed_fields: BTreeMap::new(),
            determinations: None,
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
        let graph = self.graph;
        let fields = graph.record_fields(record).expect("record was validated");
        let mut offset = 0;
        // The last declared component occupies the least significant bits.
        for &field in fields.iter().rev() {
            let Node::RecordField { ty, .. } = self.graph.nodes[&field] else {
                unreachable!("record field was validated");
            };
            let width = match ty {
                Type::I32 | Type::Choice(_) => 32,
                Type::Bool => 1,
                Type::Size | Type::I64 | Type::F64 => 64,
                Type::Record(inner) => self.record_width(inner)?,
                Type::Sum(_) => {
                    return Unsupported::at(field, "unsupported_value_type");
                }
                _ => unreachable!("record fields have validated value types"),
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
        self.function_in_order(id, depth, false)
    }

    fn function_in_order(&mut self, id: Id, depth: usize, reverse_pair: bool) -> Lowered<()> {
        self.visit(id, depth)?;
        if self.defined.contains(&id) {
            return Ok(());
        }
        if !self.active.insert(id) {
            return Unsupported::at(id, "recursive_call");
        }
        let premise = self
            .determinations
            .as_ref()
            .filter(|_| depth != 0)
            .and_then(|premises| premises.for_function(id));
        let result = match premise {
            Some(requirements) => self.define_determined_function(id, requirements),
            None => self.define_function(id, depth, reverse_pair),
        };
        self.active.remove(&id);
        if result.is_ok() {
            self.defined.insert(id);
        }
        result
    }

    fn define_function(&mut self, id: Id, depth: usize, reverse_pair: bool) -> Lowered<()> {
        let mut signature = Signature::read(self.graph, id)?;
        let Node::Function {
            params,
            body,
            result,
            ..
        } = &self.graph.nodes[&id]
        else {
            unreachable!("signature was checked");
        };
        let mut params = Cow::Borrowed(params.as_slice());
        if reverse_pair {
            // The comparison root has two operands. Its callees still use their
            // usual order, and a recursive call to the root is rejected.
            signature.params.swap(0, 1);
            params.to_mut().swap(0, 1);
        }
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
        write_definition(
            &mut self.definitions,
            &name,
            &formals,
            &formal_sorts,
            &return_sort,
            |output| {
                slots.write(output, &result);
            },
        );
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
                Node::Let { ty, value, .. } if supported_type(ty) => {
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
            Node::Choose { variant, .. } => {
                let (_, _, code) = self
                    .graph
                    .choice_variant(*variant)
                    .expect("checked choice variant");
                return Ok(literal(Literal::Integer(code)));
            }
            Node::ChoiceIs { value, variant, .. } => {
                let value = self.expression(*value, env, values, depth + 1)?;
                let (_, _, code) = self
                    .graph
                    .choice_variant(*variant)
                    .expect("checked choice variant");
                format!("(= {value} {})", literal(Literal::Integer(code)))
            }
            Node::ChoiceFromCode {
                value,
                choice,
                fallback,
            } => {
                let value = self.expression(*value, env, values, depth + 1)?;
                let cases: Vec<_> = self
                    .graph
                    .choice_variants(*choice)
                    .expect("checked choice type")
                    .iter()
                    .map(|&variant| {
                        let (_, _, code) = self
                            .graph
                            .choice_variant(variant)
                            .expect("checked choice variant");
                        format!("(= {value} {})", literal(Literal::Integer(code)))
                    })
                    .collect();
                let (_, _, fallback) = self
                    .graph
                    .choice_variant(*fallback)
                    .expect("checked fallback");
                format!(
                    "(ite (or {}) {value} {})",
                    cases.join(" "),
                    literal(Literal::Integer(fallback))
                )
            }
            Node::ChoiceCode { value } => return self.expression(*value, env, values, depth + 1),
            Node::I32 { value } => return Ok(literal(Literal::Integer(*value))),
            Node::Bool { value } => return Ok(literal(Literal::Boolean(*value))),
            Node::Size { value } => return Ok(literal(Literal::Size { size: *value })),
            Node::I64 { value } => return Ok(literal(Literal::I64 { i64: *value })),
            Node::F64 { value } => return Ok(literal(Literal::F64 { f64: *value })),
            Node::Hole { ty: Type::I32 } => {
                let Some(position) = self.integer_holes.iter().position(|&hole| hole == id) else {
                    return Unsupported::at(id, "unsupported_expression");
                };
                return Ok(format!("arg{position}"));
            }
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
            Node::I64FromSizeBits { value } | Node::SizeFromI64Bits { value } => {
                return self.expression(*value, env, values, depth + 1);
            }
            Node::SizeFromU32 { value } => {
                let term = self.expression(*value, env, values, depth + 1)?;
                format!("((_ zero_extend 32) {term})")
            }
            Node::I32Table {
                index,
                values: table,
                default,
            } => {
                // Evaluate the index even for an empty table. It may call a
                // function outside the total fragment.
                let index = self.expression(*index, env, values, depth + 1)?;
                self.visits += table.len();
                if self.visits > MAX_VISITS {
                    return Unsupported::at(id, "translation_limit");
                }
                let default = literal(Literal::Integer(*default));
                if table.is_empty() {
                    return Ok(default);
                }
                self.uses_tables = true;
                let end = bit_vector(table.len() as u64, 32);
                let selected = match affine_table_columns(table) {
                    Some(columns) => affine_table_value(&index, table[0], &columns),
                    None => table_value(&index, table, 0),
                };
                format!("(ite (bvult {index} {end}) {selected} {default})")
            }
            Node::RecordValue { record, fields } => {
                self.record_width(*record)?;
                let mut items = BTreeMap::new();
                for field in fields {
                    let term = self.expression(field.value, env, values, depth + 1)?;
                    items.insert(
                        field.field,
                        bit_term(self.packed_fields[&field.field].ty, term),
                    );
                }
                for (field, default) in self.graph.omitted_record_defaults(*record, fields) {
                    let value = match default {
                        Literal::Choice(choice) => literal(Literal::Integer(
                            self.graph
                                .code_for_choice(choice)
                                .expect("checked choice default"),
                        )),
                        _ => literal(default),
                    };
                    items.insert(field, bit_term(default.ty(), value));
                }
                let order = self
                    .graph
                    .record_fields(*record)
                    .expect("record was validated");
                let terms = order
                    .iter()
                    .map(|field| items.remove(field).expect("validated field"))
                    .collect();
                pack(terms)
            }
            Node::RecordUpdate {
                record,
                base,
                fields,
            } => {
                self.record_width(*record)?;
                let base = self.expression(*base, env, values, depth + 1)?;
                let mut items = BTreeMap::new();
                for field in fields {
                    let term = self.expression(field.value, env, values, depth + 1)?;
                    items.insert(
                        field.field,
                        bit_term(self.packed_fields[&field.field].ty, term),
                    );
                }
                let order = self
                    .graph
                    .record_fields(*record)
                    .expect("record was validated");
                pack(
                    order
                        .iter()
                        .map(|field| {
                            items.remove(field).unwrap_or_else(|| {
                                let projection = &self.packed_fields[field];
                                bit_term(projection.ty, projection.extract(&base))
                            })
                        })
                        .collect(),
                )
            }
            Node::RecordGet { value, field } => {
                let term = self.expression(*value, env, values, depth + 1)?;
                self.packed_fields[field].extract(&term)
            }
            Node::IfValue {
                condition,
                when_true,
                when_false,
                ..
            } => {
                let condition = self.expression(*condition, env, values, depth + 1)?;
                let yes = self.expression(*when_true, env, values, depth + 1)?;
                let no = self.expression(*when_false, env, values, depth + 1)?;
                format!("(ite {condition} {yes} {no})")
            }
            Node::IntegerDivision {
                operation,
                dividend,
                divisor,
                otherwise,
                ty,
            } => {
                use crate::model::DivisionOperation::{Quotient, Remainder};

                let numerator = self.expression(*dividend, env, values, depth + 1)?;
                let denominator = self.expression(*divisor, env, values, depth + 1)?;
                let fallback = self.expression(*otherwise, env, values, depth + 1)?;
                let signed_minimum = ty.signed_minimum();
                let instruction = match (signed_minimum.is_some(), operation) {
                    (true, Quotient) => "bvsdiv",
                    (true, Remainder) => "bvsrem",
                    (false, Quotient) => "bvudiv",
                    (false, Remainder) => "bvurem",
                };
                let width = ty.integer_width().expect("validated integer division type");
                let zero = bit_vector(0, width);
                let invalid = if let Some(minimum) = signed_minimum {
                    let mask = u64::MAX >> (64 - width);
                    let minimum = bit_vector(minimum as u64 & mask, width);
                    let minus_one = bit_vector(mask, width);
                    format!(
                        "(or (= {denominator} {zero}) (and (= {numerator} {minimum}) (= {denominator} {minus_one})))"
                    )
                } else {
                    format!("(= {denominator} {zero})")
                };
                format!("(ite {invalid} {fallback} ({instruction} {numerator} {denominator}))")
            }
            Node::Binary { op, left, right } => {
                if op.operand() == Type::F64 {
                    return Unsupported::at(id, "unsupported_expression");
                }
                // Temporary names follow evaluation order. Sort stable nodes
                // only for commutative operators in this total fragment.
                let (left, right) = if right < left
                    && matches!(
                        op,
                        Operator::Add
                            | Operator::SizeAdd
                            | Operator::SizeMultiply
                            | Operator::Multiply
                            | Operator::BitAnd
                            | Operator::BitXor
                            | Operator::Equal
                            | Operator::SizeEqual
                            | Operator::I64Add
                            | Operator::I64Multiply
                            | Operator::I64Equal
                            | Operator::And
                            | Operator::Or
                    ) {
                    (right, left)
                } else {
                    (left, right)
                };
                let left = self.expression(*left, env, values, depth + 1)?;
                let right = self.expression(*right, env, values, depth + 1)?;
                binary(*op, &left, &right)
            }
            Node::Call { function, args } => {
                let Some(invocation) = self.graph.invocation(*function, args) else {
                    return Unsupported::at(id, "invalid_call_bindings");
                };
                let args =
                    invocation.evaluate(|arg| self.expression(arg, env, values, depth + 1))?;
                if let Some(calls) = &mut values.calls {
                    if calls.len() == modular::MAX_CALLS {
                        return Unsupported::at(id, "abstract_call_limit");
                    }
                    let signature = Signature::read(self.graph, *function)?;
                    let sort = self.type_sort(signature.returns)?;
                    let result = format!("abstract_{}", calls.len());
                    calls.push(modular::AbstractCall {
                        function: *function,
                        args,
                        result: result.clone(),
                        sort,
                    });
                    result
                } else {
                    self.function(*function, depth + 1)?;
                    invoke(&self.symbol(*function), &args)
                }
            }
            _ => return Unsupported::at(id, "unsupported_expression"),
        };
        Ok(values.bind(expression))
    }
}

fn write_definition(
    output: &mut String,
    symbol: &str,
    formals: &[String],
    sorts: &[String],
    returns: &str,
    body: impl FnOnce(&mut String),
) {
    write!(output, "(define-fun {symbol} (").unwrap();
    for (name, sort) in formals.iter().zip(sorts) {
        write!(output, "({name} {sort})").unwrap();
    }
    writeln!(output, ") {returns}").unwrap();
    body(output);
    output.push_str(")\n");
}

fn affine_table_value(index: &str, baseline: i32, columns: &[u32]) -> String {
    let mut value = literal(Literal::Integer(baseline));
    for (bit, &column) in columns.iter().enumerate() {
        if column != 0 {
            let vector = bit_vector(u64::from(column), 32);
            value = format!(
                "(bvxor {value} (ite (= ((_ extract {bit} {bit}) {index}) #b1) {vector} (_ bv0 32)))"
            );
        }
    }
    value
}

// Callers already excluded indices outside the table. Unsigned comparison
// at the outer guard also excludes every negative i32 index.
fn table_value(index: &str, values: &[i32], start: u64) -> String {
    if let [value] = values {
        return literal(Literal::Integer(*value));
    }
    let middle = values.len() / 2;
    let (left, right) = values.split_at(middle);
    let right_start = start + middle as u64;
    let split = bit_vector(right_start, 32);
    let left = table_value(index, left, start);
    let right = table_value(index, right, right_start);
    format!("(ite (bvult {index} {split}) {left} {right})")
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
        Operator::Add | Operator::I64Add | Operator::SizeAdd => "bvadd",
        Operator::Subtract | Operator::I64Subtract | Operator::SizeSubtract => "bvsub",
        Operator::Multiply | Operator::I64Multiply | Operator::SizeMultiply => "bvmul",
        Operator::BitAnd => "bvand",
        Operator::BitXor => "bvxor",
        Operator::LessThan | Operator::I64LessThan => "bvslt",
        Operator::SizeLessThan => "bvult",
        Operator::Equal | Operator::I64Equal | Operator::SizeEqual => "=",
        Operator::And => "and",
        Operator::Or => "or",
        Operator::LogicalShiftRight => {
            return format!("(bvlshr {left} (bvand {right} (_ bv31 32)))");
        }
        Operator::SizeShiftRight => {
            return format!("(bvlshr {left} (bvand {right} (_ bv63 64)))");
        }
        Operator::RotateLeft => {
            return format!(
                "(let ((shift (bvand {right} (_ bv31 32)))) (bvor (bvshl {left} shift) (bvlshr {left} (bvsub (_ bv32 32) shift))))"
            );
        }
        Operator::F64Add | Operator::F64Multiply | Operator::F64Equal => {
            unreachable!("the SMT fragment excludes floats")
        }
    };
    format!("({op} {left} {right})")
}

pub(super) const BEFORE: &str = "output_before";
pub(super) const AFTER: &str = "output_after";

pub(super) fn arguments(signature: &Boundary) -> Vec<String> {
    (0..signature.params.len())
        .map(|index| format!("arg{index}"))
        .collect()
}

fn input_term(lower: &Lower<'_>, name: &str, shape: &ValueShape) -> String {
    match shape {
        ValueShape::Scalar(_) => name.to_owned(),
        ValueShape::Record { id, fields } => {
            let order = lower
                .graph
                .record_fields(*id)
                .expect("record was validated");
            let terms = order
                .iter()
                .map(|field| {
                    let shape = &fields[field];
                    bit_term(
                        shape.ty(),
                        input_term(lower, &field_symbol(name, *field), shape),
                    )
                })
                .collect();
            pack(terms)
        }
    }
}

fn output_terms(
    query: &mut String,
    name: &str,
    lower: &mut Lower<'_>,
    function: Id,
    signature: &Boundary,
    args: &[String],
    field: Option<Id>,
) -> Lowered<()> {
    let inputs: Vec<_> = args
        .iter()
        .zip(&signature.params)
        .map(|(arg, shape)| input_term(lower, arg, shape))
        .collect();
    let call = invoke(&lower.symbol(function), &inputs);
    let output = if let Some(field) = field {
        let layout = lower.packed_fields.get(&field).ok_or(Unsupported {
            node: field,
            reason: "result_field_unavailable",
        })?;
        layout.extract(&call)
    } else {
        call
    };
    define_output(query, name, lower, &signature.returns, &output)
}

fn define_output(
    query: &mut String,
    name: &str,
    lower: &mut Lower<'_>,
    shape: &ValueShape,
    output: &str,
) -> Lowered<()> {
    let output_sort = lower.type_sort(shape.ty())?;
    match shape {
        ValueShape::Scalar(_) => {
            writeln!(query, "(define-fun {name} () {output_sort} {output})").unwrap();
        }
        ValueShape::Record { fields, .. } => {
            let raw = format!("{name}_record");
            writeln!(query, "(define-fun {raw} () {output_sort} {output})").unwrap();
            for (&field, shape) in fields {
                let symbol = field_symbol(name, field);
                let value = lower.packed_fields[&field].extract(&raw);
                define_output(query, &symbol, lower, shape, &value)?;
            }
        }
    }
    Ok(())
}

pub(super) enum Domain {
    All,
    BytesAfterSeed,
}

pub(super) fn modular_byte_query(
    graph: &Graph,
    function: Id,
    signature: &Boundary,
    derive_multiplier: bool,
) -> Lowered<(String, Strategy)> {
    let mut lower = Lower::new(graph, "step");
    lower.function(function, 0)?;
    let args = arguments(signature);
    let [state, byte] = args.as_slice() else {
        unreachable!("the file update takes a state and an octet");
    };
    let mut query = preamble(signature, &args, &[&lower.definitions]);
    let step = lower.symbol(function);
    let offset = format!("({step} (_ bv0 32) {byte})");
    let carried = if derive_multiplier {
        format!("(bvmul {state} (bvsub ({step} (_ bv1 32) {byte}) {offset}))")
    } else {
        state.clone()
    };
    writeln!(
        query,
        "(assert (bvult {byte} (_ bv256 32)))\n\
         (define-fun {BEFORE} () (_ BitVec 32) ({step} {state} {byte}))\n\
         (define-fun {AFTER} () (_ BitVec 32) (bvadd {carried} {offset}))\n\
         (assert (distinct {BEFORE} {AFTER}))"
    )
    .unwrap();
    Ok((
        query,
        if lower.uses_tables {
            Strategy::BitBlast
        } else {
            Strategy::Equality
        },
    ))
}

pub(super) fn record_byte_query(
    graph: &Graph,
    function: Id,
    record: Id,
    signature: &Boundary,
    mode: &[Id],
    reset_mode: Option<Id>,
) -> Lowered<(String, Strategy)> {
    let mut lower = Lower::new(graph, "step");
    lower.function(function, 0)?;
    let fields = graph
        .record_fields(record)
        .expect("validated update record");
    let sort = lower.type_sort(Type::Record(record))?;
    let args = arguments(signature);
    let [state, byte] = args.as_slice() else {
        unreachable!("the record update takes a state and an octet");
    };
    let mut before = String::new();
    output_terms(
        &mut before,
        BEFORE,
        &mut lower,
        function,
        signature,
        &args,
        None,
    )?;
    let mut query = preamble(signature, &args, &[&lower.definitions]);
    writeln!(query, "(assert (bvult {byte} (_ bv256 32)))").unwrap();
    query.push_str(&before);
    let step = lower.symbol(function);
    if !mode.is_empty() {
        let reset = pack(
            fields
                .iter()
                .map(|&field| {
                    if reset_mode == Some(field) {
                        bit_vector(0, 1)
                    } else if mode.contains(&field) {
                        bit_term(Type::Bool, field_symbol(state, field))
                    } else {
                        bit_vector(0, 32)
                    }
                })
                .collect(),
        );
        writeln!(
            query,
            "(define-fun basis0 () {sort} ({step} {reset} {byte}))"
        )
        .unwrap();
    } else {
        for row in 0..=fields.len() {
            let basis = pack(
                (1..=fields.len())
                    .map(|col| bit_vector(u64::from(row == col), 32))
                    .collect(),
            );
            writeln!(
                query,
                "(define-fun basis{row} () {sort} ({step} {basis} {byte}))"
            )
            .unwrap();
        }
    }
    let mut different = Vec::new();
    for &field in fields {
        let layout = lower.packed_fields[&field];
        let origin = layout.extract("basis0");
        let mode_field = mode.contains(&field);
        let expected = if mode.is_empty() {
            fields
                .iter()
                .enumerate()
                .fold(origin.clone(), |expected, (index, &source)| {
                    let basis = layout.extract(&format!("basis{}", index + 1));
                    let input = field_symbol(state, source);
                    format!("(bvadd {expected} (bvmul {input} (bvsub {basis} {origin})))")
                })
        } else if mode_field {
            origin
        } else {
            format!("(bvadd {} {origin})", field_symbol(state, field))
        };
        let actual = field_symbol(BEFORE, field);
        let after = field_symbol(AFTER, field);
        let output_sort = if mode_field { "Bool" } else { "(_ BitVec 32)" };
        writeln!(query, "(define-fun {after} () {output_sort} {expected})").unwrap();
        if reset_mode.is_none() || mode_field {
            different.push(format!("(distinct {actual} {after})"));
        }
    }
    writeln!(query, "(assert (or {}))", different.join(" ")).unwrap();
    let strategy = if lower.uses_tables {
        Strategy::BitBlast
    } else {
        Strategy::Equality
    };
    Ok((query, strategy))
}

fn mode_index(state: &str, mode: &[Id], width: u64, base: String) -> String {
    mode.iter().enumerate().fold(base, |index, (bit, &field)| {
        let flag = field_symbol(state, field);
        let offset = bit_vector(width << bit, 32);
        format!("(bvadd {index} (ite {flag} {offset} (_ bv0 32)))")
    })
}

pub(super) fn record_finalizer_query(
    graph: &Graph,
    function: Id,
    signature: &Boundary,
    mode: &[Id],
    counter: Option<Id>,
    results: &[Literal],
) -> Lowered<(String, Strategy)> {
    let mut lower = Lower::new(graph, "finalizer");
    lower.function(function, 0)?;
    let args = arguments(signature);
    let [state] = args.as_slice() else {
        unreachable!("a record finalizer takes only the state");
    };
    let mut before = String::new();
    output_terms(
        &mut before,
        BEFORE,
        &mut lower,
        function,
        signature,
        &args,
        None,
    )?;
    let mut query = preamble(signature, &args, &[&lower.definitions]);
    query.push_str(&before);
    let index = mode_index(state, mode, 1, "(_ bv0 32)".to_owned());
    writeln!(query, "(define-fun mode_index () (_ BitVec 32) {index})").unwrap();
    let values: Vec<_> = results
        .iter()
        .map(|value| match *value {
            Literal::Integer(number) => number,
            Literal::Boolean(flag) => i32::from(flag),
            _ => unreachable!("the finalizer returns an i32 or bool"),
        })
        .collect();
    let table = table_value("mode_index", &values, 0);
    let expected = match (results[0], counter) {
        (Literal::Boolean(_), _) => format!("(= {table} (_ bv1 32))"),
        (Literal::Integer(_), Some(counter)) => {
            let value = field_symbol(state, counter);
            format!("(bvadd {value} {table})")
        }
        _ => table,
    };
    let result_sort = sort(results[0].ty()).expect("a public result has a scalar sort");
    writeln!(
        query,
        "(define-fun {AFTER} () {result_sort} {expected})
(assert (distinct {BEFORE} {AFTER}))"
    )
    .unwrap();
    Ok((query, Strategy::BitBlast))
}

pub(super) fn record_projection_query(
    graph: &Graph,
    step: ByteStep,
    record: Id,
    signature: &Boundary,
    mode: &[Id],
    projected: Option<Id>,
    table: &[Transition],
) -> Lowered<(String, Strategy)> {
    let mut lower = Lower::new(graph, "projected_step");
    let function = step.function;
    lower.function(function, 0)?;
    let fields = graph
        .record_fields(record)
        .expect("validated projection record");
    let args = arguments(signature);
    let [first, second] = args.as_slice() else {
        unreachable!("a projected record update takes its state and a byte");
    };
    let [state, byte] = if step.uses_state_first() {
        [first, second]
    } else {
        [second, first]
    };
    let mut before = String::new();
    output_terms(
        &mut before,
        BEFORE,
        &mut lower,
        function,
        signature,
        &args,
        None,
    )?;
    let mut query = preamble(signature, &args, &[&lower.definitions]);
    writeln!(query, "(assert (bvult {byte} (_ bv256 32)))").unwrap();
    query.push_str(&before);

    let index = mode_index(state, mode, 256, byte.clone());
    writeln!(query, "(define-fun mode_byte () (_ BitVec 32) {index})").unwrap();
    let next: Vec<_> = table.iter().map(|row| row.mode as i32).collect();
    let next = table_value("mode_byte", &next, 0);
    writeln!(query, "(define-fun projected_mode () (_ BitVec 32) {next})").unwrap();
    if projected.is_some() {
        let deltas: Vec<_> = table.iter().map(|row| row.increment).collect();
        let delta = table_value("mode_byte", &deltas, 0);
        writeln!(
            query,
            "(define-fun projected_delta () (_ BitVec 32) {delta})"
        )
        .unwrap();
    }
    let mut differences = Vec::new();
    for &field in fields {
        let actual = field_symbol(BEFORE, field);
        let after = field_symbol(AFTER, field);
        let layout = lower.packed_fields[&field];
        let field_sort = sort(layout.ty).expect("projection uses scalar state");
        let expected = if Some(field) == projected {
            let value = field_symbol(state, field);
            format!("(bvadd {value} projected_delta)")
        } else if let Some(bit) = mode.iter().position(|&id| id == field) {
            format!("(= ((_ extract {bit} {bit}) projected_mode) #b1)")
        } else {
            actual.clone()
        };
        writeln!(query, "(define-fun {after} () {field_sort} {expected})").unwrap();
        if Some(field) == projected || mode.contains(&field) {
            differences.push(format!("(distinct {actual} {after})"));
        }
    }
    writeln!(query, "(assert (or {}))", differences.join(" ")).unwrap();
    Ok((query, Strategy::BitBlast))
}

pub(super) fn query(
    before: ComparisonFunction<'_>,
    after: ComparisonFunction<'_>,
    signature: &Boundary,
    domain: Domain,
    field: Option<Id>,
) -> Result<Option<(String, Strategy)>, (&'static str, Unsupported)> {
    let Some((mut query, strategy)) =
        paired_query((before, signature), (after, signature), domain, field)?
    else {
        return Ok(None);
    };
    let different = differing_outputs(&signature.returns, &signature.returns);
    writeln!(query, "(assert {different})").unwrap();
    Ok(Some((query, strategy)))
}

pub(super) fn domain_query(
    before: (&Graph, Id, &Boundary),
    after: (&Graph, Id, &Boundary),
    accept: Id,
    direction: DomainDirection,
) -> Result<Option<(String, Strategy)>, (&'static str, Unsupported)> {
    let Some((mut query, strategy)) = paired_query(
        ((before.0, before.1).into(), before.2),
        ((after.0, after.1).into(), after.2),
        Domain::All,
        None,
    )?
    else {
        return Ok(None);
    };
    let protected = match direction {
        DomainDirection::Extend => BEFORE,
        DomainDirection::Restrict => AFTER,
    };
    let accepts = field_symbol(protected, accept);
    let different = differing_outputs(&before.2.returns, &after.2.returns);
    writeln!(query, "(assert (and {accepts} {different}))").unwrap();
    Ok(Some((query, strategy)))
}

pub(super) fn record_frame_query(
    graph: &Graph,
    function: Id,
    signature: &Boundary,
    from: usize,
    retained: &[Id],
) -> Lowered<String> {
    let mut lower = Lower::new(graph, "frame");
    lower.function(function, 0)?;
    let arguments = arguments(signature);
    let mut query = preamble(signature, &arguments, &[&lower.definitions]);
    output_terms(
        &mut query, AFTER, &mut lower, function, signature, &arguments, None,
    )?;
    let ValueShape::Record { fields, .. } = &signature.returns else {
        unreachable!("a checked record frame returns the same record as its input");
    };
    let mut differences = Vec::new();
    for field in retained {
        let input = field_symbol(&arguments[from], *field);
        let output = field_symbol(AFTER, *field);
        differences.extend(distinct_values(
            fields[field].scalars(&input),
            fields[field].scalars(&output),
        ));
    }
    if differences.is_empty() {
        query.push_str("(assert false)\n");
    } else {
        writeln!(query, "(assert (or {}))", differences.join(" ")).unwrap();
    }
    Ok(query)
}

fn differing_outputs(before: &ValueShape, after: &ValueShape) -> String {
    let different: Vec<_> = distinct_values(before.scalars(BEFORE), after.scalars(AFTER)).collect();
    match different.as_slice() {
        [] => "false".to_owned(),
        [output] => output.clone(),
        _ => format!("(or {})", different.join(" ")),
    }
}

fn distinct_values(
    before: Vec<(String, Type)>,
    after: Vec<(String, Type)>,
) -> impl Iterator<Item = String> {
    before
        .into_iter()
        .zip(after)
        .map(|((prior, _), (next, _))| format!("(distinct {prior} {next})"))
}

fn paired_query(
    (prior, before_signature): (ComparisonFunction<'_>, &Boundary),
    (candidate, after_signature): (ComparisonFunction<'_>, &Boundary),
    domain: Domain,
    field: Option<Id>,
) -> Result<Option<(String, Strategy)>, (&'static str, Unsupported)> {
    let mut before = Lower::new(prior.graph, "before");
    let mut after = Lower::new(candidate.graph, "after");
    before
        .function_in_order(prior.id, 0, prior.reverse_pair)
        .map_err(|failure| ("baseline", failure))?;
    after
        .function_in_order(candidate.id, 0, candidate.reverse_pair)
        .map_err(|failure| ("candidate", failure))?;

    let args = arguments(before_signature);
    let mut before_outputs = String::new();
    let mut after_outputs = String::new();
    output_terms(
        &mut before_outputs,
        BEFORE,
        &mut before,
        prior.id,
        before_signature,
        &args,
        field,
    )
    .map_err(|failure| ("baseline", failure))?;
    output_terms(
        &mut after_outputs,
        AFTER,
        &mut after,
        candidate.id,
        after_signature,
        &args,
        field,
    )
    .map_err(|failure| ("candidate", failure))?;

    // Lower gives functions only generated names (phase_f<ID>). Compare
    // both definitions and public projections after renaming those symbols.
    // Projections also describe the physical ordering of record fields.
    if before.definitions == after.definitions.replace("after_f", "before_f")
        && before_outputs
            == after_outputs
                .replace("after_f", "before_f")
                .replace(AFTER, BEFORE)
    {
        return Ok(None);
    }

    let mut query = preamble(
        before_signature,
        &args,
        &[&before.definitions, &after.definitions],
    );
    if matches!(domain, Domain::BytesAfterSeed) {
        // An octet is zero-extended by the native view read.
        for arg in &args[1..] {
            writeln!(query, "(assert (bvult {arg} (_ bv256 32)))").unwrap();
        }
    }
    query.push_str(&before_outputs);
    query.push_str(&after_outputs);
    let strategy = if before.uses_tables || after.uses_tables {
        Strategy::BitBlast
    } else {
        Strategy::Equality
    };
    Ok(Some((query, strategy)))
}

// Any difference can choose a witnessing value for the shared input.
pub(super) fn scalar_group_query(
    before_graph: &Graph,
    after_graph: &Graph,
    functions: &[Id],
    signature: &Boundary,
) -> Lowered<Option<(String, Strategy)>> {
    let mut before = Lower::new(before_graph, "before");
    let mut after = Lower::new(after_graph, "after");
    let args = arguments(signature);
    let mut differences = String::new();
    for &id in functions {
        if &Boundary::for_function(before_graph, id)? != signature
            || &Boundary::for_function(after_graph, id)? != signature
        {
            return Unsupported::at(id, "different_group_signature");
        }
        before.function(id, 0)?;
        after.function(id, 0)?;
        let left = invoke(&before.symbol(id), &args);
        let right = invoke(&after.symbol(id), &args);
        write!(differences, " (distinct {left} {right})").unwrap();
    }
    if before.definitions == after.definitions.replace("after_f", "before_f") {
        return Ok(None);
    }
    let mut query = preamble(signature, &args, &[&before.definitions, &after.definitions]);
    writeln!(query, "(assert (or{differences}))").unwrap();
    let strategy = if before.uses_tables || after.uses_tables {
        Strategy::BitBlast
    } else {
        Strategy::Equality
    };
    Ok(Some((query, strategy)))
}

pub(super) fn can_lower_function(graph: &Graph, function: Id) -> bool {
    Lower::new(graph, "candidate").function(function, 0).is_ok()
}

pub(super) fn split_candidates(
    graph: &Graph,
    functions: &[Id],
    signature: &Boundary,
    outputs: &[String],
) -> Lowered<(String, Strategy)> {
    let mut lower = Lower::new(graph, "choice");
    for &function in functions {
        lower.function(function, 0)?;
    }
    let args = arguments(signature);
    let mut query = preamble(signature, &args, &[&lower.definitions]);
    for (&function, name) in functions.iter().zip(outputs) {
        output_terms(
            &mut query, name, &mut lower, function, signature, &args, None,
        )?;
    }
    let raw: Vec<_> = outputs
        .iter()
        .map(|name| match signature.returns {
            ValueShape::Scalar(_) => name.clone(),
            ValueShape::Record { .. } => format!("{name}_record"),
        })
        .collect();
    let width = group_width(raw.len());
    for (index, result) in raw.iter().enumerate() {
        let mut total = bit_vector(1, width);
        let one = bit_vector(1, width);
        let zero = bit_vector(0, width);
        for (other, sibling) in raw.iter().enumerate() {
            if other != index {
                total = format!("(bvadd {total} (ite (= {result} {sibling}) {one} {zero}))");
            }
        }
        writeln!(
            query,
            "(define-fun group{index} () (_ BitVec {width}) {total})"
        )
        .unwrap();
    }
    let strategy = if lower.uses_tables {
        Strategy::BitBlast
    } else {
        Strategy::Postcondition
    };
    Ok((query, strategy))
}

pub(super) fn group_limit(query: &mut String, candidates: usize, max_remaining: usize) {
    let bound = bit_vector(max_remaining as u64, group_width(candidates));
    for index in 0..candidates {
        writeln!(query, "(assert (bvule group{index} {bound}))").unwrap();
    }
}

fn group_width(candidates: usize) -> u32 {
    usize::BITS - candidates.leading_zeros()
}

pub(super) fn postcondition_query(
    approved: &Graph,
    predicate: Id,
    candidate: &Graph,
    targets: &[Id],
    signature: &Boundary,
    observes: &[PredicateArgument],
) -> Result<String, (&'static str, Unsupported)> {
    const MAX_GROUP_QUERY_BYTES: usize = 512 * 1024;
    let grouped = targets.len() > 1;
    let check_size = |size, node| {
        if grouped && size > MAX_GROUP_QUERY_BYTES {
            Unsupported::at(node, "postcondition_group_size_limit")
                .map_err(|failure| ("candidate", failure))
        } else {
            Ok(())
        }
    };
    let mut rules = Lower::new(approved, "predicate");
    let mut implementation = Lower::new(candidate, "candidate");
    rules
        .function(predicate, 0)
        .map_err(|failure| ("predicate", failure))?;
    check_size(rules.definitions.len(), predicate)?;
    for &target in targets {
        if grouped
            && !Boundary::for_function(candidate, target).is_ok_and(|shape| &shape == signature)
        {
            return Unsupported::at(target, "different_group_signature")
                .map_err(|failure| ("candidate", failure));
        }
        implementation
            .function(target, 0)
            .map_err(|failure| ("candidate", failure))?;
        check_size(
            rules.definitions.len() + implementation.definitions.len(),
            target,
        )?;
    }
    let args = arguments(signature);
    let mut query = preamble(
        signature,
        &args,
        &[&rules.definitions, &implementation.definitions],
    );
    check_size(query.len(), predicate)?;
    let mut violations = String::new();
    for (index, &target) in targets.iter().enumerate() {
        let output = if grouped {
            format!("{AFTER}_{index}")
        } else {
            AFTER.to_owned()
        };
        output_terms(
            &mut query,
            &output,
            &mut implementation,
            target,
            signature,
            &args,
            None,
        )
        .map_err(|failure| ("candidate", failure))?;
        check_size(query.len() + violations.len(), target)?;
        let condition = invoke_predicate(
            &rules,
            predicate,
            predicate_inputs(signature, &args, &output, observes)
                .iter()
                .map(|(name, shape)| (name.as_ref(), *shape)),
        );
        if index != 0 {
            violations.push(' ');
        }
        write!(violations, "(not {condition})").unwrap();
        check_size(query.len() + violations.len(), target)?;
    }
    if grouped {
        writeln!(query, "(assert (or {violations}))").unwrap();
    } else {
        writeln!(query, "(assert {violations})").unwrap();
    }
    Ok(query)
}

fn predicate_inputs<'a>(
    signature: &'a Boundary,
    args: &'a [String],
    output: &'a str,
    observes: &[PredicateArgument],
) -> Vec<(Cow<'a, str>, &'a ValueShape)> {
    if observes.is_empty() {
        return args
            .iter()
            .map(String::as_str)
            .zip(&signature.params)
            .chain([(output, &signature.returns)])
            .map(|(name, shape)| (Cow::Borrowed(name), shape))
            .collect();
    }
    observes
        .iter()
        .map(|binding| {
            let (name, shape) = match binding.parameter {
                Some(position) => (args[position].as_str(), &signature.params[position]),
                None => (output, &signature.returns),
            };
            match (binding.field, shape) {
                (Some(field), ValueShape::Record { fields, .. }) => {
                    (Cow::Owned(field_symbol(name, field)), &fields[&field])
                }
                (None, shape) => (Cow::Borrowed(name), shape),
                _ => unreachable!("checked field binding requires a record"),
            }
        })
        .collect()
}

fn invoke_predicate<'a>(
    lower: &Lower<'_>,
    predicate: Id,
    inputs: impl Iterator<Item = (&'a str, &'a ValueShape)>,
) -> String {
    let terms: Vec<_> = inputs
        .map(|(name, shape)| input_term(lower, name, shape))
        .collect();
    invoke(&lower.symbol(predicate), &terms)
}

fn preamble(signature: &Boundary, args: &[String], definitions: &[&str]) -> String {
    declare(signature, args, definitions, "QF_BV")
}

fn declare(signature: &Boundary, args: &[String], definitions: &[&str], logic: &str) -> String {
    let mut query = format!(
        "(set-logic {logic})\n(set-option :produce-models true)\n(set-option :pp.bv-literals false)\n"
    );
    for definition in definitions {
        query.push_str(definition);
    }
    for (name, shape) in args.iter().zip(&signature.params) {
        for (symbol, ty) in shape.scalars(name) {
            writeln!(query, "(declare-const {symbol} {})", sort(ty).unwrap()).unwrap();
        }
    }
    query
}

// A parameter can be restricted to one byte if all its reads are direct
// arguments to unary functions that cannot observe the removed bits.
pub(super) fn byte_projection_query(
    draft: (&Graph, Id),
    predicate: (&Graph, Id),
    parameter_count: usize,
) -> Option<String> {
    let mut query =
        "(set-logic QF_BV)\n(set-option :rlimit 100000)\n(declare-const x (_ BitVec 32))\n"
            .to_owned();
    let mut changes = Vec::new();
    for ((graph, target), namespace) in [(draft, "left"), (predicate, "right")] {
        let Node::Function { params, .. } = graph.nodes.get(&target)? else {
            return None;
        };
        let incoming = graph.incoming();
        let mut functions = BTreeSet::new();
        for param in params.iter().take(parameter_count) {
            for edge in incoming
                .to(*param)
                .iter()
                .filter(|edge| edge.kind == EdgeKind::Binding)
            {
                let read = edge.source;
                let enclosing = incoming.parent(read)?;
                let Node::Call { function, args } = graph.nodes.get(&enclosing)? else {
                    return None;
                };
                if graph.invocation(*function, args)?.arguments.as_ref() != [read] {
                    return None;
                }
                if !matches!(graph.nodes.get(&read), Some(Node::Read { binding }) if binding == param)
                {
                    return None;
                }
                functions.insert(*function);
            }
        }
        let mut lower = Lower::new(graph, namespace);
        for function in functions {
            let signature = Signature::read(graph, function).ok()?;
            if signature.params != [Type::I32] || signature.returns != Type::I32 {
                return None;
            }
            lower.function(function, 0).ok()?;
            let name = lower.symbol(function);
            changes.push(format!(
                "(distinct ({name} x) ({name} ((_ zero_extend 24) ((_ extract 7 0) x))))"
            ));
        }
        query.push_str(&lower.definitions);
    }
    if changes.is_empty() {
        return None;
    }
    writeln!(query, "(assert (or {}))", changes.join(" ")).unwrap();
    Some(query)
}

pub(super) struct IntegerTemplate {
    definition: String,
    functions: BTreeMap<Id, String>,
    predicate: Option<String>,
}

#[derive(Eq, PartialEq)]
pub(super) struct IntegerExample {
    pub(super) function: Id,
    pub(super) inputs: Vec<i32>,
    pub(super) expected: Option<i32>,
}

impl IntegerTemplate {
    pub(super) fn lower(
        graph: &Graph,
        target: Id,
        holes: &[Id],
        approved: Option<(&Graph, Id)>,
        examples: &mut Vec<IntegerExample>,
    ) -> Lowered<Self> {
        let mut lower = Lower::new(graph, "template");
        lower.integer_holes = holes;
        lower.function(target, 0)?;
        let mut functions = BTreeMap::from([(target, lower.symbol(target))]);
        let mut unsupported = BTreeSet::new();
        examples.retain(|example| {
            let function = example.function;
            if functions.contains_key(&function) {
                return true;
            }
            if unsupported.contains(&function) {
                return false;
            }
            if Signature::read(graph, function).is_ok_and(|signature| {
                signature.returns == Type::I32 && signature.params.iter().all(|&ty| ty == Type::I32)
            }) && lower.function(function, 0).is_ok()
            {
                functions.insert(function, lower.symbol(function));
                true
            } else {
                unsupported.insert(function);
                false
            }
        });
        let mut definition = lower.definitions;
        let predicate = if let Some((graph, predicate)) = approved {
            let mut rule = Lower::new(graph, "predicate");
            rule.function(predicate, 0)?;
            definition.push_str(&rule.definitions);
            Some(rule.symbol(predicate))
        } else {
            None
        };
        Ok(Self {
            functions,
            definition,
            predicate,
        })
    }

    pub(super) fn differing_results(
        &self,
        candidate: &Graph,
        target: Id,
        parameters: usize,
        project_bytes: bool,
    ) -> Lowered<String> {
        let mut known = Lower::new(candidate, "known");
        known.function(target, 0)?;
        let symbol = known.symbol(target);
        let mut condition = known.definitions;
        let inputs: Vec<_> = (0..parameters)
            .map(|index| format!("probe_{index}"))
            .collect();
        let width = if project_bytes { 8 } else { 32 };
        for input in &inputs {
            writeln!(condition, "(declare-const {input} (_ BitVec {width}))").unwrap();
        }
        let inputs = if project_bytes {
            inputs
                .into_iter()
                .map(|name| format!("((_ zero_extend 24) {name})"))
                .collect()
        } else {
            inputs
        };
        let before = invoke(&symbol, &inputs);
        let after = invoke(&self.functions[&target], &inputs);
        writeln!(condition, "(assert (distinct {before} {after}))").unwrap();
        Ok(condition)
    }

    pub(super) fn query(
        &self,
        values: &Boundary,
        min: i32,
        max: i32,
        examples: &[IntegerExample],
        differing_results: Option<&str>,
        projection: Option<(Id, usize)>,
    ) -> String {
        let slots = arguments(values);
        let mut query = declare(
            values,
            &slots,
            &[],
            if projection.is_some() { "BV" } else { "QF_BV" },
        );
        query.push_str(&self.definition);
        let lower = literal(Literal::Integer(min));
        let upper = literal(Literal::Integer(max));
        for slot in &slots {
            writeln!(
                query,
                "(assert (and (bvsle {lower} {slot}) (bvsle {slot} {upper})))"
            )
            .unwrap();
        }
        for example in examples {
            let mut inputs: Vec<_> = example
                .inputs
                .iter()
                .map(|&input| literal(Literal::Integer(input)))
                .collect();
            let application = invoke(&self.functions[&example.function], &inputs);
            let condition = if let Some(expected) = example.expected {
                let result = literal(Literal::Integer(expected));
                format!("(= {application} {result})")
            } else {
                inputs.push(application);
                invoke(
                    self.predicate.as_deref().expect("example for a predicate"),
                    &inputs,
                )
            };
            writeln!(query, "(assert {condition})").unwrap();
        }
        if let Some((function, count)) = projection {
            let vars: Vec<_> = (0..count).map(|n| format!("octet{n}")).collect();
            let bound: Vec<_> = vars
                .iter()
                .map(|name| format!("({name} (_ BitVec 8))"))
                .collect();
            let mut inputs: Vec<_> = vars
                .iter()
                .map(|name| format!("((_ zero_extend 24) {name})"))
                .collect();
            inputs.push(invoke(&self.functions[&function], &inputs));
            let rule = invoke(
                self.predicate.as_deref().expect("selected predicate"),
                &inputs,
            );
            writeln!(query, "(assert (forall ({}) {rule}))", bound.join(" ")).unwrap();
        }
        if let Some(condition) = differing_results {
            query.push_str(condition);
        }
        query
    }
}
