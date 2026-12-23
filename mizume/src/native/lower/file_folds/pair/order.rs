use crate::{
    model::{Graph, Id, PairedLineInput, PairedLineOrder, Type},
    native::lower::{FieldLayout, FileFoldCode, Function, LINE_DATA_ERROR, llvm_type, sums},
};
use std::{collections::BTreeMap, fmt::Write};

pub(super) struct OrderContext<'a> {
    order: &'a PairedLineOrder,
    key: Type,
    index: usize,
}

impl<'a> OrderContext<'a> {
    pub(super) fn new(graph: &Graph, order: &'a PairedLineOrder, index: usize) -> Self {
        Self {
            order,
            key: order.key_type(graph).expect("checked ordered key type"),
            index,
        }
    }

    pub(super) fn layout(&self) -> String {
        format!("[2 x {}]", self.slot_type())
    }

    fn slot_type(&self) -> String {
        format!("{{ i1, {} }}", llvm_type(self.key))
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
        module.push_str(&code.constants);
        writeln!(
            module,
            r#"
define internal i1 @mizume.line_pair.key.{fold}(ptr %slot, {view} %param_{row}) {{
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
  ret i1 true
reject:
  ret i1 false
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
                r#"  %{label}_slot = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 {side}
  %{label}_fresh = icmp ne i32 %{label}_advanced, 0
  %{label}_parse = and i1 %param_{present}, %{label}_fresh
  br i1 %{label}_parse, label %{label}_parse_key, label %{label}_key_ready
{label}_parse_key:
  %{label}_key_valid = call i1 @mizume.line_pair.key.{fold}(ptr %{label}_slot, {view} %param_{row})
  br i1 %{label}_key_valid, label %{label}_key_ready, label %invalid_ordered_key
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
            r#"  br label %align_keys
invalid_ordered_key:
  ret i32 {LINE_DATA_ERROR}
align_keys:
  %left_at_least_as_early = icmp {comparison}le {key} %left_key, %right_key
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
