use super::{Function, entry, llvm_type};
use crate::model::{BYTE_LIMIT, FileInputRange, Id, Node, RelativeFileRead, Type};
use std::fmt::{Arguments, Write};

pub(super) const READ_VIEW_TYPE: &str = "{ i32, i64, ptr }";

impl Function<'_> {
    pub(super) fn with_named_file_input(&mut self, id: Id, source: Id, extent: Id, body: Id) {
        let path = self.expression(source);
        let ty = llvm_type(Type::Path);
        writeln!(self.allocas, "  %extent_{id} = alloca i64").unwrap();
        writeln!(
            self.body,
            r#"  %range_path_{id} = extractvalue {ty} {path}, 0
  %range_configured_budget_{id} = extractvalue {ty} {path}, 1"#
        )
        .unwrap();
        self.named_input_budget(id, format_args!("%range_configured_budget_{id}"));
        writeln!(
            self.body,
            r#"  %range_fd_{id} = call i32 @mizume_range_open(ptr %range_path_{id}, ptr %extent_{id})
  %param_{extent} = load i64, ptr %extent_{id}"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            "  call void @mizume_range_close(i32 %range_fd_{id})"
        )
        .unwrap();
    }

    fn named_input_budget(&mut self, id: Id, configured: Arguments<'_>) {
        let limit = format!("range_default_budget_{id}");
        entry::allocate_budget(&mut self.allocas, &limit, false);
        entry::initialize_budget(&mut self.body, &limit, BYTE_LIMIT as u64, None, "null");
        writeln!(
            self.body,
            r#"  %range_has_budget_{id} = icmp ne ptr {configured}, null
  %range_budget_{id} = select i1 %range_has_budget_{id}, ptr {configured}, ptr %{limit}"#
        )
        .unwrap();
    }

    pub(super) fn unpack_input_view(
        &mut self,
        id: Id,
        source: &str,
        prefix: &str,
        extent: Arguments<'_>,
    ) {
        let ty = READ_VIEW_TYPE;
        writeln!(
            self.body,
            r#"  %{prefix}_fd_{id} = extractvalue {ty} {source}, 0
  %{extent} = extractvalue {ty} {source}, 1
  %{prefix}_budget_{id} = extractvalue {ty} {source}, 2"#
        )
        .unwrap();
    }

    pub(super) fn with_borrowed_input(&mut self, id: Id, source: Id, extent: Id, body: Id) {
        let source = self.expression(source);
        self.unpack_input_view(id, &source, "range", format_args!("param_{extent}"));
        self.block(body);
    }

    pub(super) fn borrow_input_view(&mut self, id: Id, input: Id) {
        let (extent, budget) = self.file_range_binding(input);
        let ty = READ_VIEW_TYPE;
        writeln!(
            self.body,
            r#"  %loan_fd_{id} = insertvalue {ty} poison, i32 %range_fd_{input}, 0
  %loan_extent_{id} = insertvalue {ty} %loan_fd_{id}, i64 %param_{extent}, 1
  %v_{id} = insertvalue {ty} %loan_extent_{id}, ptr {budget}, 2"#
        )
        .unwrap();
    }

    pub(super) fn with_relative_file_input(
        &mut self,
        id: Id,
        source: &RelativeFileRead,
        extent: Id,
        body: Id,
    ) {
        let RelativeFileRead {
            directory,
            name,
            length,
            status,
        } = *source;
        let name = self.expression(name);
        let length = self.expression(length);
        writeln!(
            self.body,
            r#"  %range_name_{id} = extractvalue {{ ptr, i64 }} {name}, 0
  %range_name_len_{id} = extractvalue {{ ptr, i64 }} {name}, 1
  %range_fd_{id} = call i32 @mizume_relative_range_open(ptr %directory_{directory}, ptr %range_name_{id}, i64 %range_name_len_{id}, i64 {length}, ptr %slot_{status})
  %range_available_{id} = icmp sge i32 %range_fd_{id}, 0
  br i1 %range_available_{id}, label %relative_file_body_{id}, label %relative_file_done_{id}
relative_file_body_{id}:
  %param_{extent} = add i64 {length}, 0"#
        )
        .unwrap();
        self.named_input_budget(id, format_args!("%directory_budget_{directory}"));
        self.block(body);
        writeln!(
            self.body,
            r#"  call void @mizume_relative_range_close(i32 %range_fd_{id}, ptr %range_budget_{id}, i64 %param_{extent}, ptr %slot_{status})
  br label %relative_file_done_{id}
relative_file_done_{id}:"#
        )
        .unwrap();
    }

    pub(super) fn file_range_binding(&self, input: Id) -> (Id, String) {
        match self.graph.nodes[&input] {
            Node::WithFileInput { extent, .. } => (extent, format!("%range_budget_{input}")),
            Node::WithArtifact { extent, .. } => (extent, "null".to_owned()),
            _ => unreachable!("the opened input has been checked"),
        }
    }

    pub(super) fn fold_input_range(&mut self, id: Id, range: &FileInputRange) -> String {
        let input = range.input;
        let offset = self.expression(range.offset);
        let length = self.expression(range.length);
        let (extent, budget) = self.file_range_binding(input);
        let ty = "{ i32, i64, i64, i64 }";
        writeln!(self.allocas, "  %fold_input_range_{id} = alloca {ty}").unwrap();
        writeln!(
            self.body,
            r#"  %fold_range_file_{id} = insertvalue {ty} poison, i32 %range_fd_{input}, 0
  %fold_range_extent_{id} = insertvalue {ty} %fold_range_file_{id}, i64 %param_{extent}, 1
  %fold_range_offset_{id} = insertvalue {ty} %fold_range_extent_{id}, i64 {offset}, 2
  %fold_range_length_{id} = insertvalue {ty} %fold_range_offset_{id}, i64 {length}, 3
  store {ty} %fold_range_length_{id}, ptr %fold_input_range_{id}"#
        )
        .unwrap();
        format!("ptr null, ptr {budget}, ptr %fold_input_range_{id}")
    }
}
