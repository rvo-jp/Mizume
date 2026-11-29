//! Keep the tag and payload representation private to native lowering.
use super::{Function, llvm_type};
use crate::model::{Graph, Id, SumArm, Type};
use std::fmt::Write;

pub(super) fn emit_type(graph: &Graph, sum: Id, module: &mut String) {
    write!(module, "{} = type {{ i32", llvm_type(Type::Sum(sum))).unwrap();
    for (_, _, ty) in payload_slots(graph, sum) {
        write!(module, ", {}", llvm_type(ty)).unwrap();
    }
    module.push_str(" }\n");
}

pub(crate) fn payload_slots(
    graph: &Graph,
    sum: Id,
) -> impl Iterator<Item = (usize, Id, Type)> + '_ {
    // Field zero holds the selected variant. Both code generation and the fixture driver use this layout.
    graph
        .sum_payloads(sum)
        .enumerate()
        .map(|(index, (id, ty))| (index + 1, id, ty))
}

pub(crate) fn payload_position(graph: &Graph, sum: Id, variant: Id) -> (usize, Type) {
    payload_slots(graph, sum)
        .find_map(|(position, id, ty)| (id == variant).then_some((position, ty)))
        .expect("checked variant payload")
}

impl Function<'_> {
    pub(super) fn sum_value(&mut self, id: Id, sum: Id, variant: Id, payload: Option<Id>) {
        let ty = llvm_type(Type::Sum(sum));
        if let Some(payload) = payload {
            let compiled = self.expression(payload);
            let (position, data) = payload_position(self.graph, sum, variant);
            writeln!(self.body, "  %sum_{id} = insertvalue {ty} zeroinitializer, i32 {variant}, 0\n  %v_{id} = insertvalue {ty} %sum_{id}, {} {compiled}, {position}", llvm_type(data)).unwrap();
        } else {
            writeln!(
                self.body,
                "  %v_{id} = insertvalue {ty} zeroinitializer, i32 {variant}, 0"
            )
            .unwrap();
        }
    }

    pub(super) fn match_sum(&mut self, id: Id, sum: Id, value: Id, returns: Type, arms: &[SumArm]) {
        let value = self.expression(value);
        let ty = llvm_type(Type::Sum(sum));
        let returns = llvm_type(returns);
        writeln!(self.body, "  %variant_{id} = extractvalue {ty} {value}, 0\n  switch i32 %variant_{id}, label %unreachable_{id} [").unwrap();
        for arm in arms {
            let variant = arm.variant;
            writeln!(self.body, "    i32 {variant}, label %match_{id}_{variant}").unwrap();
        }
        writeln!(self.body, "  ]\nunreachable_{id}:\n  unreachable").unwrap();
        let mut values = Vec::with_capacity(arms.len());
        for &SumArm {
            variant,
            binding,
            result,
        } in arms
        {
            writeln!(self.body, "match_{id}_{variant}:").unwrap();
            if let Some(binding) = binding {
                let (position, _) = payload_position(self.graph, sum, variant);
                writeln!(
                    self.body,
                    "  %param_{binding} = extractvalue {ty} {value}, {position}"
                )
                .unwrap();
            }
            let result = self.expression(result);
            // Nested branching expressions may have ended in a new basic block.
            writeln!(self.body, "  br label %match_edge_{id}_{variant}\nmatch_edge_{id}_{variant}:\n  br label %matched_{id}").unwrap();
            values.push(format!("[ {result}, %match_edge_{id}_{variant} ]"));
        }
        writeln!(
            self.body,
            "matched_{id}:\n  %v_{id} = phi {returns} {}",
            values.join(", ")
        )
        .unwrap();
    }
}
