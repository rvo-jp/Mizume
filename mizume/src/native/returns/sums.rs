//! Encode and decode the one active alternative of a native sum observation.
use super::{parse_value_fields, print_value_fields, value_operand};
use crate::{
    model::{Graph, Id, ReturnValue, SumLiteral, Type},
    native::lower::{llvm_type, sums::payload_slots},
};
use std::{collections::BTreeSet, fmt::Write};

pub(super) fn observed_types(graph: &Graph, types: impl Iterator<Item = Type>) -> BTreeSet<Id> {
    let mut pending: Vec<_> = types.collect();
    let mut records = BTreeSet::new();
    let mut sums = BTreeSet::new();
    while let Some(ty) = pending.pop() {
        match ty {
            Type::Record(record) if records.insert(record) => {
                pending.extend(graph.owned_children(record))
            }
            Type::Sum(sum) if sums.insert(sum) => pending.extend(graph.owned_children(sum)),
            _ => {}
        }
    }
    sums
}

pub(super) fn emit_writer(graph: &Graph, ir: &mut String, sum: Id) {
    let ty = llvm_type(Type::Sum(sum));
    writeln!(
        ir,
        r#"define internal void @mizume.observe.sum.{sum}(ptr %report, {ty} %value) {{
entry:
  %tag = extractvalue {ty} %value, 0
  %number = zext i32 %tag to i64
  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr @fmt.output, i64 %number)
  switch i32 %tag, label %empty ["#
    )
    .unwrap();
    for (_, variant, _) in payload_slots(graph, sum) {
        writeln!(ir, "    i32 {variant}, label %payload_{variant}").unwrap();
    }
    ir.push_str("  ]\nempty:\n  ret void\n");
    for (position, variant, data) in payload_slots(graph, sum) {
        let value = format!("%value_{variant}");
        writeln!(
            ir,
            "payload_{variant}:\n  {value} = extractvalue {ty} %value, {position}"
        )
        .unwrap();
        print_value_fields(graph, ir, data, &value);
        ir.push_str("  ret void\n");
    }
    ir.push_str("}\n");
}

pub(super) fn operand(graph: &Graph, value: &SumLiteral) -> String {
    let mut members = vec![format!("i32 {}", value.variant)];
    for (_, variant, ty) in payload_slots(graph, value.sum) {
        let member = if variant == value.variant {
            value_operand(
                graph,
                value.payload.as_deref().expect("checked fixture payload"),
            )
        } else {
            format!("{} zeroinitializer", llvm_type(ty))
        };
        members.push(member);
    }
    format!(
        "{} {{ {} }}",
        llvm_type(Type::Sum(value.sum)),
        members.join(", ")
    )
}

pub(super) fn parse<'a>(
    graph: &Graph,
    sum: Id,
    fields: &mut impl Iterator<Item = &'a str>,
) -> Option<ReturnValue> {
    let variant: Id = Id(fields.next()?.parse().ok()?);
    let payload = match graph.sum_payload(sum, variant)? {
        Some(ty) => Some(Box::new(parse_value_fields(graph, ty, fields)?)),
        None => None,
    };
    Some(ReturnValue::Sum(SumLiteral {
        sum,
        variant,
        payload,
    }))
}
