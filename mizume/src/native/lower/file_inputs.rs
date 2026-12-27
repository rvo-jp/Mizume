use super::{Function, entry, llvm_type};
use crate::model::{
    BYTE_LIMIT, FileInputRange, FileInputSection, FileInputSource, Id, Node, RelativeFileRead, Type,
};
use std::fmt::{Arguments, Write};

pub(super) const READ_VIEW_TYPE: &str = "{ i32, i64, ptr, i64 }";

pub(in crate::native) fn emit_file_view(
    ir: &mut String,
    register: &str,
    fd: &str,
    extent: &str,
    budget: &str,
    base: &str,
) {
    let ty = READ_VIEW_TYPE;
    writeln!(
        ir,
        r#"  %{register}_fd = insertvalue {ty} poison, i32 {fd}, 0
  %{register}_extent = insertvalue {ty} %{register}_fd, i64 {extent}, 1
  %{register}_budget = insertvalue {ty} %{register}_extent, ptr {budget}, 2
  %{register} = insertvalue {ty} %{register}_budget, i64 {base}, 3"#
    )
    .unwrap();
}

struct ReadBinding {
    fd: String,
    extent: String,
    base: String,
    budget: String,
}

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
  %{prefix}_budget_{id} = extractvalue {ty} {source}, 2
  %{prefix}_base_{id} = extractvalue {ty} {source}, 3"#
        )
        .unwrap();
    }

    pub(super) fn with_borrowed_input(&mut self, id: Id, source: Id, extent: Id, body: Id) {
        let source = self.expression(source);
        self.unpack_input_view(id, &source, "range", format_args!("param_{extent}"));
        self.block(body);
    }

    pub(super) fn borrow_input_view(&mut self, id: Id, input: Id) {
        let ReadBinding {
            fd,
            extent,
            base,
            budget,
        } = self.file_range_binding(input);
        emit_file_view(
            &mut self.body,
            &format!("v_{id}"),
            &fd,
            &extent,
            &budget,
            &base,
        );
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

    fn file_range_binding(&self, input: Id) -> ReadBinding {
        let (extent, base, budget) = match &self.graph.nodes[&input] {
            node @ Node::WithFileInput { extent, .. } => {
                let source =
                    FileInputSource::selected(node).expect("file input source was checked");
                let base = match source {
                    FileInputSource::Named(_) | FileInputSource::Relative(_) => "0".to_owned(),
                    FileInputSource::Artifact(_)
                    | FileInputSource::View(_)
                    | FileInputSource::Section(_) => {
                        format!("%range_base_{input}")
                    }
                };
                (*extent, base, format!("%range_budget_{input}"))
            }
            Node::WithArtifact { extent, .. } | Node::WithArtifactValue { extent, .. } => {
                (*extent, "0".to_owned(), "null".to_owned())
            }
            _ => unreachable!("the opened input has been checked"),
        };
        ReadBinding {
            fd: format!("%range_fd_{input}"),
            extent: format!("%param_{extent}"),
            base,
            budget,
        }
    }

    pub(super) fn with_file_section(
        &mut self,
        id: Id,
        section: &FileInputSection,
        extent: Id,
        body: Id,
    ) {
        let offset = self.expression(section.range.offset);
        let length = self.expression(section.range.length);
        let ReadBinding {
            fd,
            extent: limit,
            base,
            budget,
        } = self.file_range_binding(section.range.input);
        let status = section.status;
        writeln!(
            self.body,
            r#"  %section_offset_ok_{id} = icmp ule i64 {offset}, {limit}
  %section_available_bytes_{id} = sub i64 {limit}, {offset}
  %section_length_ok_{id} = icmp ule i64 {length}, %section_available_bytes_{id}
  %section_contained_{id} = and i1 %section_offset_ok_{id}, %section_length_ok_{id}
  %section_open_{id} = icmp sge i32 {fd}, 0
  %section_ready_{id} = and i1 %section_contained_{id}, %section_open_{id}
  %section_bounds_status_{id} = select i1 %section_contained_{id}, i32 0, i32 65
  %section_status_{id} = select i1 %section_open_{id}, i32 %section_bounds_status_{id}, i32 74
  store i32 %section_status_{id}, ptr %slot_{status}
  br i1 %section_ready_{id}, label %section_body_{id}, label %section_done_{id}
section_body_{id}:
  %range_fd_{id} = freeze i32 {fd}
  %range_budget_{id} = freeze ptr {budget}
  %range_base_{id} = add i64 {base}, {offset}
  %param_{extent} = freeze i64 {length}"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            "  br label %section_done_{id}\nsection_done_{id}:"
        )
        .unwrap();
    }

    pub(super) fn read_range_bytes(&mut self, id: Id, range: &FileInputRange) {
        let offset = self.expression(range.offset);
        let length = self.expression(range.length);
        let ReadBinding {
            fd,
            extent,
            base,
            budget,
        } = self.file_range_binding(range.input);
        self.load_buffer(id, id);
        writeln!(self.body, r#"  %new_bytes_{id} = call ptr @mizume_bytes_range(ptr %bytes_{id}, i32 {fd}, ptr {budget}, i64 {extent}, i64 {offset}, i64 {length}, i64 {base})
  store ptr %new_bytes_{id}, ptr %buffer_{id}"#).unwrap();
    }

    pub(super) fn fold_input_range(&mut self, id: Id, range: &FileInputRange) -> String {
        let offset = self.expression(range.offset);
        let length = self.expression(range.length);
        let ReadBinding {
            fd,
            extent,
            base,
            budget,
        } = self.file_range_binding(range.input);
        let ty = "{ i32, i64, i64, i64, i64 }";
        writeln!(self.allocas, "  %fold_input_range_{id} = alloca {ty}").unwrap();
        writeln!(
            self.body,
            r#"  %fold_range_file_{id} = insertvalue {ty} poison, i32 {fd}, 0
  %fold_range_extent_{id} = insertvalue {ty} %fold_range_file_{id}, i64 {extent}, 1
  %fold_range_offset_{id} = insertvalue {ty} %fold_range_extent_{id}, i64 {offset}, 2
  %fold_range_length_{id} = insertvalue {ty} %fold_range_offset_{id}, i64 {length}, 3
  %fold_range_base_{id} = insertvalue {ty} %fold_range_length_{id}, i64 {base}, 4
  store {ty} %fold_range_base_{id}, ptr %fold_input_range_{id}"#
        )
        .unwrap();
        format!("ptr null, ptr {budget}, ptr %fold_input_range_{id}")
    }
}
