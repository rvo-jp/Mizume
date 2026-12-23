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
            Node::WithArtifact { .. } | Node::BuildArtifact { .. } => {
                format!("%artifact_{artifact}")
            }
            _ => unreachable!("checked artifact writer"),
        }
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
        self.open_artifact(id, max_bytes);
        self.block(build);
        self.seal_artifact(id);
        writeln!(self.body, r#"  br i1 %artifact_available_{id}, label %artifact_read_{id}, label %artifact_failure_{id}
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

    pub(super) fn build_artifact(&mut self, id: Id, max_bytes: u64, build: Id) {
        self.open_artifact(id, max_bytes);
        self.block(build);
        self.seal_artifact(id);
        let ty = llvm_type(Type::OwnedArtifact);
        let abort = self.file_fold.abort_function();
        writeln!(self.body, r#"  br i1 %artifact_available_{id}, label %artifact_value_{id}, label %artifact_failure_{id}
artifact_failure_{id}:
  call void @mizume_artifact_drop(ptr %artifact_{id})
  %artifact_failure_code_{id} = load i32, ptr %artifact_status_{id}
  call void @{abort}(i32 %artifact_failure_code_{id})
  unreachable
artifact_value_{id}:
  %sealed_extent_{id} = load i64, ptr %artifact_extent_{id}
  %sealed_owner_{id} = insertvalue {ty} poison, ptr %artifact_{id}, 0
  %sealed_fd_{id} = insertvalue {ty} %sealed_owner_{id}, i32 %range_fd_{id}, 1
  %v_{id} = insertvalue {ty} %sealed_fd_{id}, i64 %sealed_extent_{id}, 2"#).unwrap();
    }

    pub(super) fn with_artifact_value(&mut self, id: Id, value: Id, extent: Id, body: Id) {
        let value = self.expression(value);
        let ty = llvm_type(Type::OwnedArtifact);
        writeln!(
            self.body,
            r#"  %artifact_{id} = extractvalue {ty} {value}, 0
  %range_fd_{id} = extractvalue {ty} {value}, 1
  %param_{extent} = extractvalue {ty} {value}, 2"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            "  call void @mizume_artifact_drop(ptr %artifact_{id})"
        )
        .unwrap();
    }

    fn open_artifact(&mut self, id: Id, max_bytes: u64) {
        writeln!(
            self.allocas,
            "  %artifact_status_{id} = alloca i32\n  %artifact_extent_{id} = alloca i64"
        )
        .unwrap();
        writeln!(self.body, r#"  %artifact_{id} = call ptr @mizume_artifact_new(i64 {max_bytes}, ptr %artifact_status_{id})
  %artifact_open_{id} = icmp ne ptr %artifact_{id}, null
  br i1 %artifact_open_{id}, label %artifact_build_{id}, label %artifact_failure_{id}
artifact_build_{id}:"#).unwrap();
    }

    fn seal_artifact(&mut self, id: Id) {
        writeln!(self.body, r#"  %range_fd_{id} = call i32 @mizume_artifact_finish(ptr %artifact_{id}, ptr %artifact_extent_{id}, ptr %artifact_status_{id})
  %artifact_available_{id} = icmp sge i32 %range_fd_{id}, 0"#).unwrap();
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
        self.unpack_input_view(id, &source, "copy", format_args!("copy_extent_{id}"));
        writeln!(self.body,
            "  call void @mizume_artifact_append_range(ptr {artifact}, i32 %copy_fd_{id}, ptr %copy_budget_{id}, i64 %copy_extent_{id}, i64 {offset}, i64 {length})").unwrap();
    }
}
