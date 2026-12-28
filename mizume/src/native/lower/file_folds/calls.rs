//! Prepare the native calls and keep caller-visible results tied to their status.
use super::{
    FOLD_DATA_ERROR, FOLD_REJECTED, fold_state_type, lines::LineContext, validation_layout,
};
use crate::{
    model::{
        BinaryLayouts, BlockShape, FileValidation, FoldDestination, FoldInput, FoldSource, Id,
        LineCounts, Node, Type,
    },
    native::{
        entry,
        lower::{Function, llvm_type},
    },
};
use std::fmt::Write;

impl Function<'_> {
    pub(in crate::native::lower) fn emit_file_fold_value(&mut self, id: Id, node: &Node) {
        let Node::FoldFile {
            initial,
            state,
            max_buffer_bytes,
            status,
            output,
            ..
        } = node
        else {
            unreachable!("the expression walker selects a file fold");
        };
        // Evaluate the source before initial state, and configure a named reader
        // after storing that state, as for a direct byte fold.
        let source = FoldSource::selected(node).expect("checked fold source");
        let source_value = match source {
            FoldSource::Path { path, .. } => self.expression(path),
            FoldSource::Range(range) => self.fold_input_range(id, range),
        };
        let input = FoldInput::selected(node).expect("checked fold input");
        let line = match input {
            FoldInput::Line(line) => Some(line),
            FoldInput::Byte(_) | FoldInput::Block(_) => None,
        };
        let initial = self.expression(*initial);
        let max_buffer_bytes = self
            .file_fold
            .buffer_cap
            .map_or(*max_buffer_bytes, |host| host.min(*max_buffer_bytes));
        let schedule = self
            .file_fold
            .parallel
            .filter(|plan| plan.folds.contains_key(&id))
            .map_or_else(
                || "null".to_owned(),
                |_| format!("@mizume.fold.schedule.{id}"),
            );
        let state_ty = llvm_type(fold_state_type(self.graph, *state));
        let validation = output
            .as_ref()
            .and_then(|output| output.validation.as_ref());
        let context = line
            .as_ref()
            .map(|line| LineContext::new(self.graph, &state_ty, line));
        let storage = validation.map_or_else(
            || {
                context
                    .as_ref()
                    .map_or_else(|| state_ty.to_string(), |context| context.storage.clone())
            },
            |stage| validation_layout(self.graph, *state, stage.state),
        );
        writeln!(self.allocas, "  %fold_state_{id} = alloca {storage}").unwrap();
        writeln!(
            self.body,
            "  store {state_ty} {initial}, ptr %fold_state_{id}"
        )
        .unwrap();
        let reader = match source {
            FoldSource::Path {
                stdin_max_bytes, ..
            } => {
                let (path, budget) =
                    self.input_path(&format!("file_{id}"), &source_value, stdin_max_bytes);
                format!("ptr {path}, ptr {budget}, ptr null")
            }
            FoldSource::Range(_) => source_value,
        };
        if let Some(context) = &context {
            context.store(self, id);
        }
        let boundary = if line.as_ref().is_some_and(|line| line.boundary.is_some()) {
            format!("@mizume.boundary.{id}")
        } else {
            "null".to_owned()
        };
        let args = format!(
            "{reader}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, ptr {schedule}"
        );
        let counts = output
            .as_ref()
            .and_then(|output| output.line_counts.as_ref());
        let counts_address = if counts.is_some() {
            writeln!(self.allocas, "  %line_counts_{id} = alloca {{ i64, i64 }}").unwrap();
            format!("%line_counts_{id}")
        } else {
            "null".to_owned()
        };
        let sink = output.as_ref().map_or_else(
            || "null".to_owned(),
            |output| {
                self.fold_destination(
                    id,
                    output.destination().expect("checked fold destination"),
                    output.max_bytes,
                )
            },
        );
        let (operation, operands) = match (input, output) {
            (FoldInput::Block(block), _) => {
                let (plan, before, after) = if let Some(output) = output {
                    let [before, after] = [
                        ("before", output.copy_prefix),
                        ("after", output.copy_suffix),
                    ]
                    .map(|(end, buffer)| {
                        let Some(buffer) = buffer else {
                            return "null".to_owned();
                        };
                        let address = format!("%copy_buffer_{id}_{end}");
                        writeln!(self.body, "  {address} = load ptr, ptr %buffer_{buffer}")
                            .unwrap();
                        address
                    });
                    (format!("@mizume.block.output.{id}"), before, after)
                } else {
                    ("null".into(), "null".into(), "null".into())
                };
                let (width, prefix, request, frame) =
                    match block.shape().expect("checked block shape") {
                        BlockShape::Fixed { width, prefix } => {
                            (width, prefix.unwrap_or(0), "null".into(), "null".into())
                        }
                        BlockShape::Requested(request) => (
                            request.fragment_bytes,
                            0,
                            format!("@mizume.fold.request.{id}"),
                            "null".into(),
                        ),
                        BlockShape::Framed { layout, .. } => {
                            let width = BinaryLayouts::resolve(self.graph, layout)
                                .expect("checked framed input layout")
                                .max_frame_width();
                            (width, 0, "null".into(), format!("@mizume.fold.frame.{id}"))
                        }
                    };
                let args = format!(
                    "{reader}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, i32 {width}, i32 {prefix}, i32 {}, ptr {sink}, ptr {plan}, ptr {request}, ptr {frame}, ptr {before}, ptr {after}",
                    u8::from(status.is_none()),
                );
                ("mizume_file_blocks", args)
            }
            (FoldInput::Line(line), Some(output)) => {
                let exit_on_failure = u8::from(status.is_none());
                let reader = format!(
                    "{reader}, ptr %fold_state_{id}, i32 {max_buffer_bytes}, i32 {}, ptr {sink}, ptr @mizume.select.plan.{id}",
                    line.max_bytes,
                );
                let history = u8::from(line.previous.is_some());
                if let Some(count_keys) = &output.count_keys {
                    let arguments = format!(
                        "{reader}, ptr @mizume.key.render.{id}, ptr {boundary}, i32 {exit_on_failure}, i32 {history}, i32 {}, i32 {}",
                        count_keys.max_keys, count_keys.max_key_bytes,
                    );
                    ("mizume_file_count_line_keys", arguments)
                } else {
                    let enabled = if let Some(condition) = output.stdout_when {
                        let condition = self.expression(condition);
                        writeln!(
                            self.body,
                            "  %stdout_enabled_{id} = zext i1 {condition} to i32"
                        )
                        .unwrap();
                        format!("%stdout_enabled_{id}")
                    } else {
                        "1".to_owned()
                    };
                    let arguments = format!(
                        "{reader}, ptr {counts_address}, ptr {boundary}, i32 {exit_on_failure}, i32 {history}, i32 {enabled}"
                    );
                    ("mizume_file_select_lines", arguments)
                }
            }
            (FoldInput::Byte(_), Some(_)) => {
                let exit_on_failure = u8::from(status.is_none());
                let plan = if let Some(validation) = validation {
                    self.validation_plan(id, validation, &storage)
                } else {
                    format!("@mizume.transform.plan.{id}")
                };
                let arguments = format!(
                    "{reader}, ptr %fold_state_{id}, i32 {max_buffer_bytes}, ptr {sink}, ptr {plan}, i32 {exit_on_failure}",
                );
                ("mizume_file_transform", arguments)
            }
            (FoldInput::Line(line), None) => (
                "mizume_file_lines",
                format!(
                    "{reader}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, i32 {}, ptr {boundary}, i32 {}, i32 {}",
                    line.max_bytes,
                    u8::from(status.is_none()),
                    u8::from(line.previous.is_some()),
                ),
            ),
            (FoldInput::Byte(_), None) => ("mizume_file_fold_status", args),
        };
        let collection = line.as_ref().and_then(|line| line.collect_index.as_ref());
        if collection.is_some() {
            writeln!(self.body, r#"  %index_read_status_{id} = call i32 @{operation}({operands})
  %index_read_ok_{id} = icmp eq i32 %index_read_status_{id}, 0
  br i1 %index_read_ok_{id}, label %seal_index_{id}, label %skip_seal_{id}
seal_index_{id}:
  %seal_status_{id} = call i32 @mizume.finish.index.{id}(ptr %fold_state_{id})
  br label %index_status_{id}
skip_seal_{id}:
  br label %index_status_{id}
index_status_{id}:
  %file_status_{id} = phi i32 [ %seal_status_{id}, %seal_index_{id} ], [ %index_read_status_{id}, %skip_seal_{id} ]"#).unwrap();
        } else if status.is_some() {
            writeln!(
                self.body,
                "  %file_status_{id} = call i32 @{operation}({operands})"
            )
            .unwrap();
        } else if output.is_some() || !matches!(input, FoldInput::Byte(_)) {
            writeln!(self.body, "  call i32 @{operation}({operands})").unwrap();
        } else {
            writeln!(self.body, "  call void @mizume_file_fold({operands})").unwrap();
        }
        self.read_fold_result(
            id,
            &state_ty,
            &initial,
            *status,
            output
                .as_ref()
                .and_then(|output| output.rejected_state)
                .or_else(|| collection.and_then(|collection| collection.rejected_state)),
        );
        self.save_published_output(
            id,
            status.is_some(),
            output.as_ref().and_then(|output| output.stdout_used),
            counts.map(|counts| (counts, counts_address.as_str())),
        );
    }

    fn validation_plan(&mut self, id: Id, validation: &FileValidation, layout: &str) -> String {
        let ty = llvm_type(fold_state_type(self.graph, validation.state));
        if let Some(enabled) = validation.enabled {
            let enabled = self.expression(enabled);
            writeln!(self.body,
                "  br i1 {enabled}, label %validation_init_{id}, label %validation_skip_{id}\nvalidation_init_{id}:").unwrap();
        }
        let initial = self.expression(validation.initial);
        writeln!(self.body,
            "  %validator_{id} = getelementptr {layout}, ptr %fold_state_{id}, i32 0, i32 1\n  store {ty} {initial}, ptr %validator_{id}").unwrap();
        let enabled = format!("@mizume.transform.validated.{id}");
        if validation.enabled.is_some() {
            writeln!(self.body,
                "  br label %validation_ready_{id}\nvalidation_skip_{id}:\n  br label %validation_ready_{id}\nvalidation_ready_{id}:\n  %validation_plan_{id} = phi ptr [ {enabled}, %validation_init_{id} ], [ @mizume.transform.plan.{id}, %validation_skip_{id} ]").unwrap();
            format!("%validation_plan_{id}")
        } else {
            enabled
        }
    }

    pub(super) fn input_path(
        &mut self,
        label: &str,
        value: &str,
        stdin_max_bytes: Option<u32>,
    ) -> (String, String) {
        let path_type = llvm_type(Type::Path);
        writeln!(self.body,
            "  %{label}_path = extractvalue {path_type} {value}, 0\n  %{label}_budget = extractvalue {path_type} {value}, 1"
        ).unwrap();
        let Some(maximum) = stdin_max_bytes else {
            return (format!("%{label}_path"), format!("%{label}_budget"));
        };
        let stdin_budget = format!("{label}_stdin_budget");
        entry::allocate_budget(&mut self.allocas, &stdin_budget, false);
        entry::initialize_budget(
            &mut self.body,
            &stdin_budget,
            u64::from(maximum),
            None,
            "null",
        );
        writeln!(
            self.body,
            r#"  %{label}_dash = call i32 @mizume_path_is_dash(ptr %{label}_path)
  %{label}_stdin = icmp ne i32 %{label}_dash, 0
  %{label}_source = select i1 %{label}_stdin, ptr null, ptr %{label}_path
  %{label}_limit = select i1 %{label}_stdin, ptr %{label}_stdin_budget, ptr %{label}_budget"#
        )
        .unwrap();
        (format!("%{label}_source"), format!("%{label}_limit"))
    }

    pub(super) fn fold_destination(
        &mut self,
        id: Id,
        destination: FoldDestination,
        max_bytes: u64,
    ) -> String {
        let (path, artifact, candidate) = match destination {
            FoldDestination::Path {
                expression,
                stdout_on_dash,
            } => (
                self.output_path(id, expression, stdout_on_dash),
                "null".to_owned(),
                0,
            ),
            FoldDestination::Artifact(id) => ("null".to_owned(), self.artifact_writer(id), 0),
            FoldDestination::Candidate => ("null".to_owned(), "null".to_owned(), 1),
            FoldDestination::Stdout => ("null".to_owned(), "null".to_owned(), 0),
        };
        let address = format!("%destination_{id}");
        let ty = "{ ptr, ptr, i64, i32 }";
        writeln!(self.allocas, "  {address} = alloca {ty}").unwrap();
        writeln!(self.body, r#"  %sink_path_{id} = insertvalue {ty} {{ ptr null, ptr null, i64 {max_bytes}, i32 {candidate} }}, ptr {path}, 0
  %sink_{id} = insertvalue {ty} %sink_path_{id}, ptr {artifact}, 1
  store {ty} %sink_{id}, ptr {address}"#).unwrap();
        address
    }

    fn output_path(&mut self, id: Id, path: Id, stdout_on_dash: bool) -> String {
        let path_ty = llvm_type(Type::Path);
        let destination = self.expression(path);
        writeln!(
            self.body,
            "  %file_destination_{id} = extractvalue {path_ty} {destination}, 0"
        )
        .unwrap();
        if stdout_on_dash {
            writeln!(self.body, r#"  %destination_dash_{id} = call i32 @mizume_path_is_dash(ptr %file_destination_{id})
  %use_stdout_{id} = icmp ne i32 %destination_dash_{id}, 0
  %fold_destination_{id} = select i1 %use_stdout_{id}, ptr null, ptr %file_destination_{id}"#).unwrap();
            format!("%fold_destination_{id}")
        } else {
            format!("%file_destination_{id}")
        }
    }

    pub(super) fn save_published_output(
        &mut self,
        id: Id,
        may_fail: bool,
        stdout_used: Option<Id>,
        counts: Option<(&LineCounts, &str)>,
    ) {
        if stdout_used.is_none() && counts.is_none() {
            return;
        }
        if may_fail {
            writeln!(
                self.body,
                "  br i1 %file_ok_{id}, label %save_output_{id}, label %output_done_{id}\nsave_output_{id}:"
            )
            .unwrap();
        }
        if let Some(binding) = stdout_used {
            writeln!(
                self.body,
                "  store i1 %use_stdout_{id}, ptr %slot_{binding}"
            )
            .unwrap();
        }
        if let Some((counts, address)) = counts {
            writeln!(
                self.body,
                "  %row_counts_{id} = load {{ i64, i64 }}, ptr {address}"
            )
            .unwrap();
            for (index, binding) in [counts.kept, counts.skipped].into_iter().enumerate() {
                writeln!(self.body,
                    "  %line_count_{id}_{index} = extractvalue {{ i64, i64 }} %row_counts_{id}, {index}\n  store i64 %line_count_{id}_{index}, ptr %slot_{binding}"
                ).unwrap();
            }
        }
        if may_fail {
            writeln!(self.body, "  br label %output_done_{id}\noutput_done_{id}:").unwrap();
        }
    }

    pub(super) fn observe_fold_result(&mut self, id: Id, ty: &str, observed: Option<Id>) -> String {
        writeln!(
            self.body,
            "  %file_ok_{id} = icmp eq i32 %file_status_{id}, 0\n  %fold_result_{id} = load {ty}, ptr %fold_state_{id}"
        ).unwrap();
        if let Some(observed) = observed {
            writeln!(self.body,
                "  %rejected_{id} = icmp eq i32 %file_status_{id}, {FOLD_REJECTED}\n  %public_status_{id} = select i1 %rejected_{id}, i32 {FOLD_DATA_ERROR}, i32 %file_status_{id}\n  br i1 %rejected_{id}, label %save_rejection_{id}, label %rejection_done_{id}\nsave_rejection_{id}:\n  store {ty} %fold_result_{id}, ptr %slot_{observed}\n  br label %rejection_done_{id}\nrejection_done_{id}:"
            ).unwrap();
            format!("%public_status_{id}")
        } else {
            format!("%file_status_{id}")
        }
    }

    pub(super) fn read_fold_result(
        &mut self,
        id: Id,
        ty: &str,
        initial: &str,
        status: Option<Id>,
        observed: Option<Id>,
    ) {
        if let Some(binding) = status {
            let public_status = self.observe_fold_result(id, ty, observed);
            writeln!(self.body,
                "  store i32 {public_status}, ptr %slot_{binding}\n  %v_{id} = select i1 %file_ok_{id}, {ty} %fold_result_{id}, {ty} {initial}"
            ).unwrap();
        } else {
            writeln!(self.body, "  %v_{id} = load {ty}, ptr %fold_state_{id}").unwrap();
        }
    }
}
