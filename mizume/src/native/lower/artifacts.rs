use super::{
    Function,
    file_inputs::emit_file_view,
    llvm_type,
    sums::{emit_payload_check, emit_variant, payload_position},
};
use crate::model::{ArtifactFailure, Id, Node, Type};
use std::fmt::Write;

pub(super) const VALUE_TYPE: &str = "{ ptr, i32, i64 }";
const OWNER: usize = 0;
const READER: usize = 1;
const EXTENT: usize = 2;

pub(super) fn emit_owned_view(ir: &mut String, value: &str, register: &str) {
    let fd = format!("%{register}_fd_source");
    let extent = format!("%{register}_length");
    writeln!(ir, "  {fd} = extractvalue {VALUE_TYPE} {value}, {READER}\n  {extent} = extractvalue {VALUE_TYPE} {value}, {EXTENT}").unwrap();
    emit_file_view(ir, register, &fd, &extent, "null", "0");
}

pub(super) fn drop_owned_value(ir: &mut String, value: &str, register: &str) {
    writeln!(ir, "  {register} = extractvalue {VALUE_TYPE} {value}, {OWNER}\n  call void @mizume_artifact_drop(ptr {register})").unwrap();
}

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

    pub(super) fn build_artifact(&mut self, id: Id) {
        let Node::BuildArtifact {
            max_bytes,
            build,
            outcome,
            finish_status,
        } = self.graph.nodes[&id]
        else {
            unreachable!("only artifact builds produce owned files");
        };
        let outcome = outcome.map(|sum| {
            self.graph
                .artifact_outcome(sum)
                .expect("checked artifact outcome")
        });
        self.open_artifact(id, max_bytes);
        let inherited = self.arrays.scope();
        self.emit_statements(build, None);
        let completion = finish_status.map(|status| self.expression(status));
        self.arrays.leave_scope(inherited);
        self.seal_artifact(id);
        let mut accepted = format!("%artifact_available_{id}");
        if let Some(status) = completion {
            writeln!(self.body, r#"  %artifact_reported_success_{id} = icmp eq i32 {status}, 0
  %artifact_accepted_{id} = and i1 {accepted}, %artifact_reported_success_{id}
  %artifact_storage_status_{id} = load i32, ptr %artifact_status_{id}
  %artifact_completion_status_{id} = select i1 {accepted}, i32 {status}, i32 %artifact_storage_status_{id}
  store i32 %artifact_completion_status_{id}, ptr %artifact_status_{id}"#).unwrap();
            accepted = format!("%artifact_accepted_{id}");
        }
        writeln!(
            self.body,
            r#"  br i1 {accepted}, label %artifact_value_{id}, label %artifact_failure_{id}
artifact_failure_{id}:
  call void @mizume_artifact_drop(ptr %artifact_{id})
  %artifact_failure_code_{id} = load i32, ptr %artifact_status_{id}"#
        )
        .unwrap();
        if let Some(outcome) = outcome {
            emit_variant(
                self.graph,
                &mut self.body,
                outcome.sum,
                outcome.failed,
                Some(&format!("%artifact_failure_code_{id}")),
                &format!("%artifact_failed_{id}"),
            );
            writeln!(self.body, "  br label %artifact_result_{id}").unwrap();
        } else {
            let abort = self.file_fold.abort_function();
            writeln!(
                self.body,
                "  call void @{abort}(i32 %artifact_failure_code_{id})\n  unreachable"
            )
            .unwrap();
        }
        let target = if outcome.is_some() {
            format!("%artifact_ready_{id}")
        } else {
            format!("%v_{id}")
        };
        writeln!(
            self.body,
            r#"artifact_value_{id}:
  %sealed_extent_{id} = load i64, ptr %artifact_extent_{id}
  %sealed_owner_{id} = insertvalue {VALUE_TYPE} poison, ptr %artifact_{id}, {OWNER}
  %sealed_fd_{id} = insertvalue {VALUE_TYPE} %sealed_owner_{id}, i32 %range_fd_{id}, {READER}
  {target} = insertvalue {VALUE_TYPE} %sealed_fd_{id}, i64 %sealed_extent_{id}, {EXTENT}"#
        )
        .unwrap();
        if let Some(outcome) = outcome {
            emit_variant(
                self.graph,
                &mut self.body,
                outcome.sum,
                outcome.built,
                Some(&target),
                &format!("%artifact_built_{id}"),
            );
            let ty = llvm_type(Type::Sum(outcome.sum));
            writeln!(self.body, "  br label %artifact_result_{id}\nartifact_result_{id}:\n  %v_{id} = phi {ty} [ %artifact_built_{id}, %artifact_value_{id} ], [ %artifact_failed_{id}, %artifact_failure_{id} ]").unwrap();
        }
    }

    pub(super) fn with_artifact_value(
        &mut self,
        id: Id,
        value: Id,
        extent: Id,
        body: Id,
        failure: Option<&ArtifactFailure>,
    ) {
        let value = self.expression(value);
        let Some(failure) = failure else {
            self.read_artifact_value(id, &value, extent, body);
            return;
        };
        let outcome = self.analysis.expect("checked scopes").artifact_outcome(id);
        let sealed = format!("sealed_payload_{id}");
        let success = emit_payload_check(
            self.graph,
            &mut self.body,
            outcome.sum,
            outcome.built,
            &value,
            &sealed,
        );
        writeln!(self.body, "  br i1 {success}, label %artifact_read_{id}, label %artifact_refused_{id}\nartifact_read_{id}:").unwrap();
        self.read_artifact_value(id, &format!("%{sealed}"), extent, body);
        let (position, _) = payload_position(self.graph, outcome.sum, outcome.failed);
        let ty = llvm_type(Type::Sum(outcome.sum));
        writeln!(
            self.body,
            r#"  br label %artifact_done_{id}
artifact_refused_{id}:
  %param_{} = extractvalue {ty} {value}, {position}"#,
            failure.status
        )
        .unwrap();
        self.block(failure.body);
        writeln!(
            self.body,
            "  br label %artifact_done_{id}\nartifact_done_{id}:"
        )
        .unwrap();
    }

    fn read_artifact_value(&mut self, id: Id, value: &str, extent: Id, body: Id) {
        writeln!(
            self.body,
            r#"  %artifact_{id} = extractvalue {VALUE_TYPE} {value}, {OWNER}
  %range_fd_{id} = extractvalue {VALUE_TYPE} {value}, {READER}
  %param_{extent} = extractvalue {VALUE_TYPE} {value}, {EXTENT}"#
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
