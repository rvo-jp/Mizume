use super::{Function, llvm_type};
use crate::model::{Id, Node, Type};
use std::fmt::Write;

impl Function<'_> {
    pub(super) fn artifact_writer(&self, artifact: Id) -> String {
        match self.graph.nodes[&artifact] {
            Node::Parameter {
                ty: Type::ArtifactOutput,
                ..
            } => format!("%param_{artifact}"),
            Node::WithArtifact { .. } => format!("%artifact_{artifact}"),
            _ => unreachable!("checked artifact writer"),
        }
    }

    fn unpack_artifact_view(
        &mut self,
        id: Id,
        source: &str,
        prefix: &str,
        extent: std::fmt::Arguments<'_>,
    ) {
        let ty = llvm_type(Type::ArtifactView);
        writeln!(
            self.body,
            r#"  %{prefix}_fd_{id} = extractvalue {ty} {source}, 0
  %{extent} = extractvalue {ty} {source}, 1
  %{prefix}_budget_{id} = extractvalue {ty} {source}, 2"#
        )
        .unwrap();
    }

    pub(super) fn with_artifact_input(&mut self, id: Id, source: Id, extent: Id, body: Id) {
        let source = self.expression(source);
        self.unpack_artifact_view(id, &source, "range", format_args!("param_{extent}"));
        self.block(body);
    }

    pub(super) fn artifact_borrow(&mut self, id: Id, artifact: Id) {
        let Node::WithArtifact { extent, .. } = self.graph.nodes[&artifact] else {
            unreachable!("checked artifact reader");
        };
        let ty = llvm_type(Type::ArtifactView);
        writeln!(
            self.body,
            r#"  %loan_fd_{id} = insertvalue {ty} poison, i32 %range_fd_{artifact}, 0
  %loan_extent_{id} = insertvalue {ty} %loan_fd_{id}, i64 %param_{extent}, 1
  %v_{id} = insertvalue {ty} %loan_extent_{id}, ptr null, 2"#
        )
        .unwrap();
    }

    pub(super) fn with_artifact(&mut self, id: Id) {
        let Node::WithArtifact {
            max_bytes,
            build,
            extent,
            body,
            status,
            on_failure,
        } = self.graph.nodes[&id]
        else {
            unreachable!("expected an artifact scope");
        };
        writeln!(
            self.allocas,
            "  %artifact_status_{id} = alloca i32\n  %artifact_extent_{id} = alloca i64"
        )
        .unwrap();
        writeln!(self.body, r#"  %artifact_{id} = call ptr @mizume_artifact_new(i64 {max_bytes}, ptr %artifact_status_{id})
  %artifact_open_{id} = icmp ne ptr %artifact_{id}, null
  br i1 %artifact_open_{id}, label %artifact_build_{id}, label %artifact_failure_{id}
artifact_build_{id}:"#).unwrap();
        self.block(build);
        writeln!(self.body, r#"  %range_fd_{id} = call i32 @mizume_artifact_finish(ptr %artifact_{id}, ptr %artifact_extent_{id}, ptr %artifact_status_{id})
  %artifact_available_{id} = icmp sge i32 %range_fd_{id}, 0
  br i1 %artifact_available_{id}, label %artifact_read_{id}, label %artifact_failure_{id}
artifact_read_{id}:
  %param_{extent} = load i64, ptr %artifact_extent_{id}"#).unwrap();
        self.block(body);
        writeln!(
            self.body,
            r#"  call void @mizume_artifact_drop(ptr %artifact_{id})
  br label %artifact_join_{id}
artifact_failure_{id}:
  call void @mizume_artifact_drop(ptr %artifact_{id})
  %param_{status} = load i32, ptr %artifact_status_{id}"#
        )
        .unwrap();
        self.block(on_failure);
        writeln!(
            self.body,
            "  br label %artifact_join_{id}\nartifact_join_{id}:"
        )
        .unwrap();
    }

    pub(super) fn append_artifact(&mut self, id: Id, artifact: Id, view: Id) {
        let artifact = self.artifact_writer(artifact);
        let source = self.expression(view);
        writeln!(self.body, r#"  %artifact_data_{id} = extractvalue {{ ptr, i64 }} {source}, 0
  %artifact_length_{id} = extractvalue {{ ptr, i64 }} {source}, 1
  call void @mizume_artifact_append(ptr {artifact}, ptr %artifact_data_{id}, i64 %artifact_length_{id})"#).unwrap();
    }

    pub(super) fn append_artifact_range(
        &mut self,
        id: Id,
        artifact: Id,
        source: Id,
        offset: Id,
        length: Id,
    ) {
        let artifact = self.artifact_writer(artifact);
        let source = self.expression(source);
        let offset = self.expression(offset);
        let length = self.expression(length);
        self.unpack_artifact_view(id, &source, "copy", format_args!("copy_extent_{id}"));
        writeln!(self.body,
            "  call void @mizume_artifact_append_range(ptr {artifact}, i32 %copy_fd_{id}, ptr %copy_budget_{id}, i64 %copy_extent_{id}, i64 {offset}, i64 {length})").unwrap();
    }
}
