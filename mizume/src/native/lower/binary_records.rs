use super::{Function, llvm_type, scalar_literal, sums::emit_variant};
use crate::model::{BinaryLayout, BinaryPlacement, BinaryReadOutcome, ByteOrder, Id, Type};
use std::fmt::Write;

struct BinaryFrame {
    address: String,
    record: String,
    valid: String,
}

impl Function<'_> {
    pub(super) fn read_binary_record(
        &mut self,
        id: Id,
        layout: Id,
        source: Id,
        offset: Id,
        outcome: BinaryReadOutcome,
    ) {
        let layout =
            BinaryLayout::resolve(self.graph, layout).expect("checked binary record layout");
        let source = self.expression(source);
        let offset = self.expression(offset);
        let frame = self.inspect_binary_frame(id, &layout, &source, &offset);
        let decoded = format!("%binary_{id}_decoded");
        let invalid = format!("%binary_{id}_invalid");
        emit_variant(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.decoded,
            Some(&frame.record),
            &decoded,
        );
        emit_variant(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.invalid,
            None,
            &invalid,
        );
        let ty = llvm_type(Type::Sum(outcome.sum));
        writeln!(
            self.body,
            "  %v_{id} = select i1 {}, {ty} {decoded}, {ty} {invalid}",
            frame.valid
        )
        .unwrap();
    }

    fn inspect_binary_frame(
        &mut self,
        id: Id,
        layout: &BinaryLayout,
        source: &str,
        offset: &str,
    ) -> BinaryFrame {
        let width = layout.width;
        let stamp = u32::from_le_bytes(layout.stamp);
        let address = format!("%binary_{id}_address");
        writeln!(
            self.body,
            r#"  %binary_{id}_length = extractvalue {{ ptr, i64 }} {source}, 1
  %binary_{id}_wide = icmp uge i64 %binary_{id}_length, {width}
  %binary_{id}_last = sub i64 %binary_{id}_length, {width}
  %binary_{id}_fits = icmp ule i64 {offset}, %binary_{id}_last
  %binary_{id}_bounded = and i1 %binary_{id}_wide, %binary_{id}_fits
  br i1 %binary_{id}_bounded, label %binary_{id}_load, label %binary_{id}_short
binary_{id}_load:
  %binary_{id}_data = extractvalue {{ ptr, i64 }} {source}, 0
  {address} = getelementptr i8, ptr %binary_{id}_data, i64 {offset}
  %binary_{id}_stamp = load i32, ptr {address}, align 1
  %binary_{id}_stamped = icmp eq i32 %binary_{id}_stamp, {stamp}"#
        )
        .unwrap();
        let mut record = String::from("zeroinitializer");
        let record_type = Type::Record(layout.record);
        for &(field, placement) in &layout.fields {
            let name = format!("binary_{id}_field_{field}");
            let value = self.load_binary_word(&name, &address, placement);
            let next = format!("%{name}_record");
            self.insert_field(record_type, &record, field, &value, &next);
            record = next;
        }
        for &(field, default) in &layout.defaults {
            let next = format!("%binary_{id}_default_{field}");
            let value = scalar_literal(self.graph, default);
            self.insert_field(record_type, &record, field, &value, &next);
            record = next;
        }
        let name = format!("binary_{id}_old");
        let (values, mut checks) = self.binary_observations(&name, layout, &record);
        checks.push(format!("%binary_{id}_stamped"));
        for (index, (value, observation)) in values.iter().zip(&layout.observations).enumerate() {
            let word = self.load_binary_word(
                &format!("{name}_stored_{index}"),
                &address,
                observation.placement,
            );
            let checked = format!("%{name}_observed_{index}");
            writeln!(self.body, "  {checked} = icmp eq i64 {word}, {value}").unwrap();
            checks.push(checked);
        }
        let accepted = self.binary_conditions(&name, &checks);
        let ty = llvm_type(record_type);
        writeln!(self.body,r#"  br label %binary_{id}_inspect
binary_{id}_short:
  br label %binary_{id}_inspect
binary_{id}_inspect:
  %binary_{id}_frame = phi ptr [ {address}, %binary_{id}_load ], [ null, %binary_{id}_short ]
  %binary_{id}_record = phi {ty} [ {record}, %binary_{id}_load ], [ zeroinitializer, %binary_{id}_short ]
  %binary_{id}_valid = phi i1 [ {accepted}, %binary_{id}_load ], [ false, %binary_{id}_short ]"#).unwrap();
        BinaryFrame {
            address: format!("%binary_{id}_frame"),
            record: format!("%binary_{id}_record"),
            valid: format!("%binary_{id}_valid"),
        }
    }

    fn load_binary_word(&mut self, name: &str, base: &str, slot: BinaryPlacement) -> String {
        let offset = slot.offset;
        let bits = slot.bits();
        let value = format!("%{name}_raw");
        writeln!(self.body,"  %{name}_address = getelementptr i8, ptr {base}, i64 {offset}\n  {value} = load i{bits}, ptr %{name}_address, align 1").unwrap();
        self.binary_byte_order(name, &value, slot)
    }

    fn binary_byte_order(&mut self, name: &str, value: &str, slot: BinaryPlacement) -> String {
        // Like ViewWord, the supported native targets are little endian.
        if slot.endian == ByteOrder::Big {
            let bits = slot.bits();
            let exchanged = format!("%{name}_endian");
            writeln!(
                self.body,
                "  {exchanged} = call i{bits} @llvm.bswap.i{bits}(i{bits} {value})"
            )
            .unwrap();
            exchanged
        } else {
            value.to_owned()
        }
    }

    fn binary_observations(
        &mut self,
        name: &str,
        layout: &BinaryLayout,
        record: &str,
    ) -> (Vec<String>, Vec<String>) {
        let mut values = Vec::new();
        let mut predicates = Vec::new();
        for (index, observation) in layout.observations.iter().enumerate() {
            let name = format!("{name}_observation_{index}");
            let [left, right] =
                self.affine_record_inputs(&name, layout.record, record, observation.axes);
            self.affine_i64(&name, observation.form, [&left, &right]);
            let value = format!("%{name}");
            if observation.nonnegative {
                let nonnegative = format!("%{name}_within_domain");
                writeln!(self.body, "  {nonnegative} = icmp sge i64 {value}, 0").unwrap();
                predicates.push(nonnegative);
            }
            values.push(value);
        }
        (values, predicates)
    }

    fn binary_conditions(&mut self, name: &str, predicates: &[String]) -> String {
        let mut valid = String::from("true");
        for (index, predicate) in predicates.iter().enumerate() {
            let next = format!("%{name}_conditions_{index}");
            writeln!(self.body, "  {next} = and i1 {valid}, {predicate}").unwrap();
            valid = next;
        }
        valid
    }

    pub(super) fn patch_binary_record(
        &mut self,
        id: Id,
        layout: Id,
        output: Id,
        offset: Id,
        value: Id,
    ) {
        let layout =
            BinaryLayout::resolve(self.graph, layout).expect("checked binary record layout");
        let output = self.expression(output);
        let offset = self.expression(offset);
        let value = self.expression(value);
        let frame = self.inspect_binary_frame(id, &layout, &output, &offset);
        let name = format!("binary_{id}_proposed");
        let (observations, mut checks) = self.binary_observations(&name, &layout, &value);
        let record = llvm_type(Type::Record(layout.record));
        for &(field, default) in &layout.defaults {
            let position = self.fields[&field].index;
            let ty = llvm_type(default.ty());
            let expected = scalar_literal(self.graph, default);
            let matches = format!("%{name}_matches_default_{field}");
            writeln!(self.body,"  %{name}_default_{field} = extractvalue {record} {value}, {position}\n  {matches} = icmp eq {ty} %{name}_default_{field}, {expected}").unwrap();
            checks.push(matches);
        }
        let accepted = self.binary_conditions(&name, &checks);
        writeln!(
            self.body,
            r#"  %v_{id} = and i1 {}, {accepted}
  br i1 %v_{id}, label %binary_{id}_patch, label %binary_{id}_done
binary_{id}_patch:"#,
            frame.valid
        )
        .unwrap();
        for &(field, placement) in &layout.fields {
            let name = format!("binary_{id}_write_{field}");
            let index = self.fields[&field].index;
            let field_value = format!("%{name}_value");
            writeln!(
                self.body,
                "  {field_value} = extractvalue {record} {value}, {index}"
            )
            .unwrap();
            self.store_binary_word(&name, &frame.address, placement, &field_value);
        }
        for (index, (value, observation)) in
            observations.iter().zip(&layout.observations).enumerate()
        {
            self.store_binary_word(
                &format!("binary_{id}_store_observation_{index}"),
                &frame.address,
                observation.placement,
                value,
            );
        }
        writeln!(self.body, "  br label %binary_{id}_done\nbinary_{id}_done:").unwrap();
    }

    fn store_binary_word(&mut self, name: &str, base: &str, slot: BinaryPlacement, value: &str) {
        let offset = slot.offset;
        let bits = slot.bits();
        let value = self.binary_byte_order(name, value, slot);
        writeln!(self.body,"  %{name}_address = getelementptr i8, ptr {base}, i64 {offset}\n  store i{bits} {value}, ptr %{name}_address, align 1").unwrap();
    }
}
