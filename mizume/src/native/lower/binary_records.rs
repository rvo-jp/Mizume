use super::words::{UnalignedWord, span_fits};
use super::{Function, llvm_type, scalar_literal, sums::emit_variant};
use crate::model::{
    BinaryLayout, BinaryLayouts, BinaryPlacement, BinaryReadOutcome, ByteOrder, Graph, Id, Type,
};
use std::fmt::{Display, Write};

struct BinaryFrame {
    address: String,
    record: String,
    valid: String,
}

const STAMP_WORD: UnalignedWord = UnalignedWord {
    bits: 32,
    big_endian: false,
};

#[derive(Clone, Copy)]
enum BinaryWrite {
    Patch,
    Initialize,
}

pub(super) fn emit_binary_frame_width(graph: &Graph, fold: Id, format: Id, module: &mut String) {
    let layouts = BinaryLayouts::resolve(graph, format).expect("checked framed input layout");
    let selected: Vec<_> = layouts.selected(false).collect();
    writeln!(
        module,
        "define internal i32 @mizume.fold.frame.{fold}(ptr %prefix) {{\nentry:"
    )
    .unwrap();
    emit_stamp_switch(module, "frame", "%prefix", 0, &selected);
    for (index, layout) in selected.iter().enumerate() {
        writeln!(module, "frame_case_{index}:\n  ret i32 {}", layout.width).unwrap();
    }
    writeln!(module, "frame_absent:\n  ret i32 0\n}}").unwrap();
}

fn emit_stamp_switch(
    body: &mut String,
    name: &str,
    base: &str,
    offset: impl Display,
    layouts: &[&BinaryLayout],
) {
    let stamp = format!("%{name}_selected_stamp");
    STAMP_WORD.load(body, &stamp, base, offset);
    writeln!(body, "  switch i32 {stamp}, label %{name}_absent [").unwrap();
    for (index, layout) in layouts.iter().enumerate() {
        writeln!(
            body,
            "    i32 {}, label %{name}_case_{index}",
            u32::from_le_bytes(layout.stamp)
        )
        .unwrap();
    }
    writeln!(body, "  ]").unwrap();
}

#[derive(Clone, Copy)]
enum BinaryAccess<'a> {
    Decode,
    Patch(&'a str),
}

impl BinaryAccess<'_> {
    fn llvm_type(self, record: Id) -> String {
        match self {
            Self::Decode => format!("{{ {}, i1 }}", llvm_type(Type::Record(record))),
            Self::Patch(_) => "i1".to_owned(),
        }
    }

    fn invalid(self) -> &'static str {
        match self {
            Self::Decode => "zeroinitializer",
            Self::Patch(_) => "false",
        }
    }
}

impl Function<'_> {
    pub(super) fn read_binary_record(
        &mut self,
        id: Id,
        layout: Id,
        source: Id,
        offset: Id,
        outcome: BinaryReadOutcome,
    ) -> String {
        let source = self.expression(source);
        let offset = self.expression(offset);
        let name = format!("binary_{id}");
        let (record, valid) = self.decode_binary_record(&name, layout, &source, &offset);
        let decoded = format!("%{name}_decoded");
        let invalid = format!("%{name}_invalid");
        emit_variant(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.decoded,
            Some(&record),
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
        let result = format!("%{name}_result");
        writeln!(
            self.body,
            "  {result} = select i1 {valid}, {ty} {decoded}, {ty} {invalid}"
        )
        .unwrap();
        result
    }

    pub(super) fn patch_binary_record(
        &mut self,
        id: Id,
        layout: Id,
        output: Id,
        offset: Id,
        value: Id,
    ) -> String {
        let output = self.expression(output);
        let offset = self.expression(offset);
        let value = self.expression(value);
        self.access_binary_layout(
            &format!("binary_{id}"),
            layout,
            &output,
            &offset,
            BinaryAccess::Patch(&value),
        )
        .0
    }

    pub(super) fn encode_binary_record(
        &mut self,
        id: Id,
        layout: Id,
        output: Id,
        offset: Id,
        value: Id,
    ) -> String {
        let output = self.expression(output);
        let offset = self.expression(offset);
        let value = self.expression(value);
        self.encode_binary_value(&format!("binary_{id}"), layout, &output, &offset, &value)
    }

    pub(super) fn encode_binary_value(
        &mut self,
        name: &str,
        layout: Id,
        output: &str,
        offset: &str,
        value: &str,
    ) -> String {
        let layout =
            BinaryLayout::resolve(self.graph, layout).expect("checked physical binary layout");
        self.write_binary_frame(
            name,
            &layout,
            output,
            offset,
            value,
            BinaryWrite::Initialize,
        )
    }

    pub(super) fn decode_binary_record(
        &mut self,
        name: &str,
        layout: Id,
        source: &str,
        offset: &str,
    ) -> (String, String) {
        let (decoded, record) =
            self.access_binary_layout(name, layout, source, offset, BinaryAccess::Decode);
        let ty = BinaryAccess::Decode.llvm_type(record);
        let value = format!("%{name}_value");
        let valid = format!("%{name}_valid");
        writeln!(
            self.body,
            "  {value} = extractvalue {ty} {decoded}, 0\n  {valid} = extractvalue {ty} {decoded}, 1"
        )
        .unwrap();
        (value, valid)
    }

    fn decode_binary_frame(
        &mut self,
        name: &str,
        layout: &BinaryLayout,
        source: &str,
        offset: &str,
    ) -> String {
        let frame = self.inspect_binary_frame(name, layout, source, offset);
        let ty = BinaryAccess::Decode.llvm_type(layout.record);
        let record = llvm_type(Type::Record(layout.record));
        let result = format!("%{name}_result");
        writeln!(
            self.body,
            "  %{name}_value = insertvalue {ty} poison, {record} {}, 0\n  {result} = insertvalue {ty} %{name}_value, i1 {}, 1",
            frame.record,
            frame.valid
        )
        .unwrap();
        result
    }

    fn access_binary_layout(
        &mut self,
        name: &str,
        layout: Id,
        source: &str,
        offset: &str,
        access: BinaryAccess<'_>,
    ) -> (String, Id) {
        let layouts =
            BinaryLayouts::resolve(self.graph, layout).expect("checked binary record layout");
        let selected: Vec<_> = layouts
            .selected(matches!(access, BinaryAccess::Patch(_)))
            .collect();
        if selected.is_empty() {
            return (access.invalid().to_owned(), layouts.record);
        }
        let length = format!("%{name}_family_length");
        writeln!(
            self.body,
            "  {length} = extractvalue {{ ptr, i64 }} {source}, 1"
        )
        .unwrap();
        let fits = span_fits(
            &mut self.body,
            &format!("{name}_stamp"),
            &length,
            offset,
            STAMP_WORD.bits / 8,
        );
        writeln!(self.body,"  br i1 {fits}, label %{name}_select, label %{name}_absent\n{name}_select:\n  %{name}_base = extractvalue {{ ptr, i64 }} {source}, 0").unwrap();
        emit_stamp_switch(
            &mut self.body,
            name,
            &format!("%{name}_base"),
            offset,
            &selected,
        );
        let mut inputs = Vec::new();
        for (index, plan) in selected.iter().enumerate() {
            let label = format!("{name}_case_{index}");
            let edge = format!("{name}_edge_{index}");
            writeln!(self.body, "{label}:").unwrap();
            let result = self.access_binary_frame(&label, plan, source, offset, access);
            writeln!(
                self.body,
                "  br label %{edge}\n{edge}:\n  br label %{name}_done"
            )
            .unwrap();
            inputs.push(format!("[ {result}, %{edge} ]"));
        }
        writeln!(self.body, "{name}_absent:").unwrap();
        let result = access.invalid();
        inputs.push(format!("[ {result}, %{name}_absent ]"));
        let ty = access.llvm_type(layouts.record);
        writeln!(
            self.body,
            "  br label %{name}_done\n{name}_done:\n  %{name}_selected = phi {ty} {}",
            inputs.join(", ")
        )
        .unwrap();
        (format!("%{name}_selected"), layouts.record)
    }

    fn access_binary_frame(
        &mut self,
        name: &str,
        layout: &BinaryLayout,
        source: &str,
        offset: &str,
        access: BinaryAccess<'_>,
    ) -> String {
        match access {
            BinaryAccess::Decode => self.decode_binary_frame(name, layout, source, offset),
            BinaryAccess::Patch(value) => {
                self.write_binary_frame(name, layout, source, offset, value, BinaryWrite::Patch)
            }
        }
    }

    fn inspect_binary_frame(
        &mut self,
        name: &str,
        layout: &BinaryLayout,
        source: &str,
        offset: &str,
    ) -> BinaryFrame {
        let (address, fits) = self.bounded_binary_span(name, source, offset, layout.width);
        writeln!(
            self.body,
            r#"  br i1 {fits}, label %{name}_load, label %{name}_short
{name}_load:"#
        )
        .unwrap();
        let mut record = String::from("zeroinitializer");
        let record_type = Type::Record(layout.record);
        for &(field, placement) in &layout.fields {
            let name = format!("{name}_field_{field}");
            let value = self.load_binary_word(&name, &address, placement);
            let next = format!("%{name}_record");
            self.insert_field(record_type, &record, field, &value, &next);
            record = next;
        }
        for &(field, default) in &layout.defaults {
            let next = format!("%{name}_default_{field}");
            let value = scalar_literal(self.graph, default);
            self.insert_field(record_type, &record, field, &value, &next);
            record = next;
        }
        let old = format!("{name}_old");
        let (values, mut checks) = self.binary_observations(&old, layout, &record);
        for (index, (placement, value)) in values.iter().enumerate() {
            let word =
                self.load_binary_word(&format!("{old}_stored_{index}"), &address, *placement);
            let checked = format!("%{old}_observed_{index}");
            writeln!(self.body, "  {checked} = icmp eq i64 {word}, {value}").unwrap();
            checks.push(checked);
        }
        let accepted = self.binary_conditions(&old, &checks);
        let ty = llvm_type(record_type);
        writeln!(
            self.body,
            r#"  br label %{name}_inspect
{name}_short:
  br label %{name}_inspect
{name}_inspect:
  %{name}_frame = phi ptr [ {address}, %{name}_load ], [ null, %{name}_short ]
  %{name}_record = phi {ty} [ {record}, %{name}_load ], [ zeroinitializer, %{name}_short ]
  %{name}_valid = phi i1 [ {accepted}, %{name}_load ], [ false, %{name}_short ]"#
        )
        .unwrap();
        BinaryFrame {
            address: format!("%{name}_frame"),
            record: format!("%{name}_record"),
            valid: format!("%{name}_valid"),
        }
    }

    fn bounded_binary_span(
        &mut self,
        name: &str,
        source: &str,
        offset: &str,
        width: u32,
    ) -> (String, String) {
        let address = format!("%{name}_address");
        let length = format!("%{name}_length");
        writeln!(
            self.body,
            r#"  {length} = extractvalue {{ ptr, i64 }} {source}, 1
  %{name}_data = extractvalue {{ ptr, i64 }} {source}, 0
  {address} = getelementptr i8, ptr %{name}_data, i64 {offset}"#
        )
        .unwrap();
        let fits = span_fits(&mut self.body, name, &length, offset, width.into());
        (address, fits)
    }

    fn load_binary_word(&mut self, name: &str, base: &str, slot: BinaryPlacement) -> String {
        let value = format!("%{name}");
        placement_word(slot).load(&mut self.body, &value, base, slot.offset);
        value
    }

    fn binary_observations(
        &mut self,
        name: &str,
        layout: &BinaryLayout,
        record: &str,
    ) -> (Vec<(BinaryPlacement, String)>, Vec<String>) {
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
            values.push((observation.placement, value));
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

    fn write_binary_frame(
        &mut self,
        label: &str,
        layout: &BinaryLayout,
        output: &str,
        offset: &str,
        value: &str,
        operation: BinaryWrite,
    ) -> String {
        let (address, valid) = match operation {
            BinaryWrite::Patch => {
                let frame = self.inspect_binary_frame(label, layout, output, offset);
                (frame.address, frame.valid)
            }
            BinaryWrite::Initialize => {
                self.bounded_binary_span(label, output, offset, layout.width)
            }
        };
        let name = format!("{label}_proposed");
        let (observations, mut checks) = self.binary_observations(&name, layout, value);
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
            r#"  %{label}_result = and i1 {valid}, {accepted}
  br i1 %{label}_result, label %{label}_patch, label %{label}_done
{label}_patch:"#
        )
        .unwrap();
        if matches!(operation, BinaryWrite::Initialize) {
            writeln!(
                self.body,
                "  call void @llvm.memset.p0.i64(ptr {address}, i8 0, i64 {}, i1 false)",
                layout.width
            )
            .unwrap();
            let stamp = u32::from_le_bytes(layout.stamp).to_string();
            STAMP_WORD.store(
                &mut self.body,
                &format!("{label}_stamp"),
                &address,
                0,
                &stamp,
            );
        }
        for &(field, placement) in &layout.fields {
            let name = format!("{label}_write_{field}");
            let index = self.fields[&field].index;
            let field_value = format!("%{name}_value");
            writeln!(
                self.body,
                "  {field_value} = extractvalue {record} {value}, {index}"
            )
            .unwrap();
            self.store_binary_word(&name, &address, placement, &field_value);
        }
        for (index, (placement, value)) in observations.iter().enumerate() {
            self.store_binary_word(
                &format!("{label}_store_observation_{index}"),
                &address,
                *placement,
                value,
            );
        }
        writeln!(self.body, "  br label %{label}_done\n{label}_done:").unwrap();
        format!("%{label}_result")
    }

    fn store_binary_word(&mut self, name: &str, base: &str, slot: BinaryPlacement, value: &str) {
        placement_word(slot).store(&mut self.body, name, base, slot.offset, value);
    }
}

fn placement_word(slot: BinaryPlacement) -> UnalignedWord {
    UnalignedWord {
        bits: slot.bits().into(),
        big_endian: slot.endian == ByteOrder::Big,
    }
}
