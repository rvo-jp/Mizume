//! Keep the tag and payload representation private to native lowering.
use super::{Function, artifacts, emit_buffer_view, llvm_type};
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

/// Extract the candidate payload and emit the Boolean that guards its use.
pub(crate) fn emit_payload_check(
    graph: &Graph,
    ir: &mut String,
    sum: Id,
    variant: Id,
    result: &str,
    payload: &str,
) -> String {
    let sum_type = llvm_type(Type::Sum(sum));
    let (position, _) = payload_position(graph, sum, variant);
    let matches = format!("%{payload}_matches");
    writeln!(
        ir,
        "  %{payload}_tag = extractvalue {sum_type} {result}, 0\n  {matches} = icmp eq i32 %{payload}_tag, {variant}\n  %{payload} = extractvalue {sum_type} {result}, {position}"
    )
    .unwrap();
    matches
}

pub(super) fn emit_variant(
    graph: &Graph,
    body: &mut String,
    sum: Id,
    variant: Id,
    payload: Option<&str>,
    target: &str,
) {
    let ty = llvm_type(Type::Sum(sum));
    if let Some(payload) = payload {
        let (position, data) = payload_position(graph, sum, variant);
        writeln!(body, "  {target}_tagged = insertvalue {ty} zeroinitializer, i32 {variant}, 0\n  {target} = insertvalue {ty} {target}_tagged, {} {payload}, {position}", llvm_type(data)).unwrap();
    } else {
        writeln!(
            body,
            "  {target} = insertvalue {ty} zeroinitializer, i32 {variant}, 0"
        )
        .unwrap();
    }
}

impl Function<'_> {
    pub(super) fn sum_value(&mut self, id: Id, sum: Id, variant: Id, payload: Option<Id>) {
        let payload = payload.map(|value| self.expression(value));
        emit_variant(
            self.graph,
            &mut self.body,
            sum,
            variant,
            payload.as_deref(),
            &format!("%v_{id}"),
        );
    }

    pub(super) fn match_sum(&mut self, id: Id, sum: Id, value: Id, returns: Type, arms: &[SumArm]) {
        let value = self.expression(value);
        let ty = llvm_type(Type::Sum(sum));
        let returns = llvm_type(returns);
        let owned = self.graph.owned_variant(sum);
        if let Some((variant, _)) = owned {
            let (position, _) = payload_position(self.graph, sum, variant);
            writeln!(
                self.body,
                "  %owned_match_{id} = extractvalue {ty} {value}, {position}"
            )
            .unwrap();
        }
        writeln!(self.body, "  %variant_{id} = extractvalue {ty} {value}, 0\n  switch i32 %variant_{id}, label %unreachable_{id} [").unwrap();
        for arm in arms {
            for variant in arm.variants() {
                let destination = if arm.binding.is_some() && !arm.alternatives.is_empty() {
                    format!("payload_{id}_{variant}")
                } else {
                    format!("match_{id}_{}", arm.variant)
                };
                writeln!(self.body, "    i32 {variant}, label %{destination}").unwrap();
            }
        }
        writeln!(self.body, "  ]\nunreachable_{id}:\n  unreachable").unwrap();
        let mut values = Vec::with_capacity(arms.len());
        for arm in arms {
            let variant = arm.variant;
            self.match_payload(id, sum, &value, arm);
            let result = self.expression(arm.result);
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
        if let Some((variant, ty)) = owned {
            writeln!(
                self.body,
                r#"  %owns_match_{id} = icmp eq i32 %variant_{id}, {variant}
  br i1 %owns_match_{id}, label %drop_match_{id}, label %match_done_{id}
drop_match_{id}:"#
            )
            .unwrap();
            match ty {
                Type::OwnedBytes => writeln!(
                    self.body,
                    "  call void @mizume_bytes_drop(ptr %owned_match_{id})"
                )
                .unwrap(),
                Type::OwnedArtifact => artifacts::drop_owned_value(
                    &mut self.body,
                    &format!("%owned_match_{id}"),
                    &format!("%drop_owner_{id}"),
                ),
                _ => unreachable!("only owned resources require disposal"),
            }
            writeln!(self.body, "  br label %match_done_{id}\nmatch_done_{id}:").unwrap();
        }
    }

    fn match_payload(&mut self, id: Id, sum: Id, value: &str, arm: &SumArm) {
        let variant = arm.variant;
        let branch = format!("match_{id}_{variant}");
        let Some(binding) = arm.binding else {
            writeln!(self.body, "{branch}:").unwrap();
            return;
        };
        let ty = llvm_type(Type::Sum(sum));
        let (position, payload_type) = payload_position(self.graph, sum, variant);
        if payload_type == Type::OwnedBytes {
            writeln!(self.body, "{branch}:").unwrap();
            emit_buffer_view(
                &mut self.body,
                &format!("%owned_match_{id}"),
                &format!("%param_{binding}"),
            );
            return;
        }
        if payload_type == Type::OwnedArtifact {
            writeln!(self.body, "{branch}:").unwrap();
            artifacts::emit_owned_view(
                &mut self.body,
                &format!("%owned_match_{id}"),
                &format!("param_{binding}"),
            );
            return;
        }
        if arm.alternatives.is_empty() {
            writeln!(
                self.body,
                "{branch}:\n  %param_{binding} = extractvalue {ty} {value}, {position}"
            )
            .unwrap();
            return;
        }
        let mut incoming = Vec::new();
        for selected in arm.variants() {
            let label = format!("payload_{id}_{selected}");
            let (position, _) = payload_position(self.graph, sum, selected);
            writeln!(self.body, "{label}:\n  %value_{id}_{selected} = extractvalue {ty} {value}, {position}\n  br label %{branch}").unwrap();
            incoming.push(format!("[ %value_{id}_{selected}, %{label} ]"));
        }
        writeln!(
            self.body,
            "{branch}:\n  %param_{binding} = phi {} {}",
            llvm_type(payload_type),
            incoming.join(", ")
        )
        .unwrap();
    }
}
