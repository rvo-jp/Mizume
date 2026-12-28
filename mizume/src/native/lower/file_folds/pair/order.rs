use super::super::FOLD_DATA_ERROR;
use crate::{
    model::{Graph, Id, PairedKeyError, PairedLineInput, PairedLineOrder, Type},
    native::lower::{FieldLayout, FileFoldCode, Function, llvm_type, sums},
};
use std::{collections::BTreeMap, fmt::Write};

const ISSUE_LAYOUT: &str = "{ i32, i1, i64 }";
#[derive(Clone, Copy)]
pub(super) enum KeyProblem {
    Rejected = 1,
    Duplicate = 2,
    Descending = 3,
}

impl KeyProblem {
    pub(super) const ALL: [Self; 3] = [Self::Rejected, Self::Duplicate, Self::Descending];

    pub(super) fn variant(self, error: &PairedKeyError) -> Id {
        match self {
            Self::Rejected => error.rejected,
            Self::Duplicate => error.duplicate,
            Self::Descending => error.descending,
        }
    }
}

pub(super) struct OrderContext<'a> {
    order: &'a PairedLineOrder,
    key: Type,
    index: usize,
    track_issue: bool,
}

pub(super) struct IssueValue {
    pub reason: String,
    pub right: String,
    pub ordinal: String,
}

impl<'a> OrderContext<'a> {
    pub(super) fn new(
        graph: &Graph,
        order: &'a PairedLineOrder,
        index: usize,
        track_issue: bool,
    ) -> Self {
        Self {
            order,
            key: order.key_type(graph).expect("checked ordered key type"),
            index,
            track_issue,
        }
    }

    pub(super) fn layout(&self) -> String {
        let slots = format!("[2 x {}]", self.slot_type());
        if self.track_issue {
            format!("{{ {slots}, {ISSUE_LAYOUT} }}")
        } else {
            format!("{{ {slots} }}")
        }
    }

    fn slot_type(&self) -> String {
        let ordinal = if self.track_issue { ", i64" } else { "" };
        format!("{{ i1, {}{ordinal} }}", llvm_type(self.key))
    }

    fn key_address(&self, name: &str, slot: &str) -> String {
        let ty = self.slot_type();
        format!("  %{name} = getelementptr inbounds {ty}, ptr %{slot}, i32 0, i32 1")
    }

    fn comparison(&self) -> char {
        if self.key == Type::Size { 'u' } else { 's' }
    }

    pub(super) fn selected(&self) -> [Id; 2] {
        [self.order.left_selected, self.order.right_selected]
    }

    pub(super) fn parameters(&self) -> String {
        let [left, right] = self.selected();
        let mut parameters = format!(", i1 %param_{left}, i1 %param_{right}");
        if let Some(binding) = self.order.selected_key {
            write!(parameters, ", {} %param_{binding}", llvm_type(self.key)).unwrap();
        }
        parameters
    }

    pub(super) fn initialize(&self, code: &mut Function<'_>, storage: &str, fold: Id) {
        let index = self.index;
        let layout = self.layout();
        writeln!(
            code.body,
            "  %order_{fold} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {index}\n  store {layout} zeroinitializer, ptr %order_{fold}"
        )
        .unwrap();
    }

    pub(super) fn issue_value(
        &self,
        code: &mut Function<'_>,
        storage: &str,
        fold: Id,
    ) -> Option<IssueValue> {
        if !self.track_issue {
            return None;
        }
        let index = self.index;
        let issue = format!("%key_issue_{fold}");
        let reason = format!("%key_reason_{fold}");
        let right = format!("%key_right_{fold}");
        let ordinal = format!("%key_ordinal_{fold}");
        writeln!(
            code.body,
            r#"  %key_issue_slot_{fold} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {index}, i32 1
  {issue} = load {ISSUE_LAYOUT}, ptr %key_issue_slot_{fold}
  {reason} = extractvalue {ISSUE_LAYOUT} {issue}, 0
  {right} = extractvalue {ISSUE_LAYOUT} {issue}, 1
  {ordinal} = extractvalue {ISSUE_LAYOUT} {issue}, 2"#
        )
        .unwrap();
        Some(IssueValue {
            reason,
            right,
            ordinal,
        })
    }

    // A parked row retains its parsed key. A new row must have a valid key
    // strictly greater than the one last admitted on the same input.
    pub(super) fn emit_key_reader(
        &self,
        graph: &Graph,
        fields: &BTreeMap<Id, FieldLayout>,
        fold: Id,
        module: &mut String,
    ) {
        let mut code = Function::new(graph, fields, None, FileFoldCode::default());
        let value = code.expression(self.order.key);
        let sum = self.order.sum;
        let success = self.order.success;
        let accepted = sums::emit_payload_check(graph, &mut code.body, sum, success, &value, "key");
        let key = llvm_type(self.key);
        let view = llvm_type(Type::ByteView);
        let row = self.order.row;
        let comparison = self.comparison();
        let slot = self.slot_type();
        let key_address = self.key_address("key_address", "slot");
        let rejected = KeyProblem::Rejected as i32;
        let duplicate = KeyProblem::Duplicate as i32;
        let descending = KeyProblem::Descending as i32;
        module.push_str(&code.constants);
        writeln!(
            module,
            r#"
define internal i32 @mizume.line_pair.key.{fold}(ptr %slot, {view} %param_{row}) {{
entry:
{}{}  %seen_address = getelementptr inbounds {slot}, ptr %slot, i32 0, i32 0
{key_address}
  %seen = load i1, ptr %seen_address
  %previous_key = load {key}, ptr %key_address
  %first = xor i1 %seen, true
  %increasing = icmp {comparison}lt {key} %previous_key, %key
  %ordered = or i1 %first, %increasing
  %valid = and i1 {accepted}, %ordered
  br i1 %valid, label %remember, label %reject
remember:
  store i1 true, ptr %seen_address
  store {key} %key, ptr %key_address
  ret i32 0
reject:
  %equal = icmp eq {key} %previous_key, %key
  %unordered = select i1 %equal, i32 {duplicate}, i32 {descending}
  %problem = select i1 {accepted}, i32 %unordered, i32 {rejected}
  ret i32 %problem
}}"#,
            code.allocas, code.body
        )
        .unwrap();
    }

    pub(super) fn bind_selection(
        &self,
        storage: &str,
        fold: Id,
        inputs: [&PairedLineInput; 2],
        body: &mut String,
    ) {
        let key = llvm_type(self.key);
        let view = llvm_type(Type::ByteView);
        let index = self.index;
        for (side, (label, input)) in ["left", "right"].into_iter().zip(inputs).enumerate() {
            let key_address =
                self.key_address(&format!("{label}_key_address"), &format!("{label}_slot"));
            let row = input.binding;
            let present = input.present;
            writeln!(
                body,
                r#"  %{label}_slot = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 0, i32 {side}
  %{label}_fresh = icmp ne i32 %{label}_advanced, 0
  %{label}_parse = and i1 %param_{present}, %{label}_fresh
  br i1 %{label}_parse, label %{label}_parse_key, label %{label}_key_ready
{label}_parse_key:"#
            ).unwrap();
            if self.track_issue {
                let slot = self.slot_type();
                writeln!(
                    body,
                    r#"  %{label}_line_slot = getelementptr inbounds {slot}, ptr %{label}_slot, i32 0, i32 2
  %{label}_last_line = load i64, ptr %{label}_line_slot
  %{label}_line = add i64 %{label}_last_line, 1
  store i64 %{label}_line, ptr %{label}_line_slot"#
                ).unwrap();
            }
            writeln!(
                body,
                r#"  %{label}_key_problem = call i32 @mizume.line_pair.key.{fold}(ptr %{label}_slot, {view} %param_{row})
  %{label}_key_valid = icmp eq i32 %{label}_key_problem, 0
  br i1 %{label}_key_valid, label %{label}_key_ready, label %{label}_key_error
{label}_key_error:"#
            ).unwrap();
            if self.track_issue {
                let right = side == 1;
                writeln!(
                    body,
                    r#"  %{label}_issue_slot = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 1
  %{label}_issue_reason = insertvalue {ISSUE_LAYOUT} poison, i32 %{label}_key_problem, 0
  %{label}_issue_source = insertvalue {ISSUE_LAYOUT} %{label}_issue_reason, i1 {right}, 1
  %{label}_issue = insertvalue {ISSUE_LAYOUT} %{label}_issue_source, i64 %{label}_line, 2
  store {ISSUE_LAYOUT} %{label}_issue, ptr %{label}_issue_slot"#
                )
                .unwrap();
            }
            writeln!(
                body,
                r#"  ret i32 {FOLD_DATA_ERROR}
{label}_key_ready:
{key_address}
  %{label}_key = load {key}, ptr %{label}_key_address"#
            )
            .unwrap();
        }

        let left = inputs[0].present;
        let right = inputs[1].present;
        let [take_left, take_right] = self.selected();
        let comparison = self.comparison();
        writeln!(
            body,
            r#"  %left_at_least_as_early = icmp {comparison}le {key} %left_key, %right_key
  %right_at_least_as_early = icmp {comparison}le {key} %right_key, %left_key
  %left_missing = xor i1 %param_{left}, true
  %right_missing = xor i1 %param_{right}, true
  %left_first = or i1 %right_missing, %left_at_least_as_early
  %right_first = or i1 %left_missing, %right_at_least_as_early
  %param_{take_left} = and i1 %param_{left}, %left_first
  %param_{take_right} = and i1 %param_{right}, %right_first"#
        )
        .unwrap();
        if let Some(binding) = self.order.selected_key {
            writeln!(
                body,
                "  %param_{binding} = select i1 %param_{take_left}, {key} %left_key, {key} %right_key"
            )
            .unwrap();
        }
    }
}
