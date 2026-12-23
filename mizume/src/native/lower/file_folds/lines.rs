use super::fold_state_type;
use crate::{
    model::{
        FileTransform, Graph, Id, LineBoundary, LineFallback, LineIndexCollection, LineIndexProbe,
        LineInput, LinePart, Node, Type,
    },
    native::lower::{FieldLayout, FileFoldCode, Function, LINE_REJECTED, byte_constant, llvm_type},
};
use std::{borrow::Cow, collections::BTreeMap, fmt::Write};

pub(in crate::native::lower) struct LineContext {
    pub(in crate::native::lower) storage: String,
    captures: Vec<(Id, Id, Cow<'static, str>)>,
    boundary: Option<(Id, Cow<'static, str>)>,
    index_capture: Option<(Id, Id)>,
    collection: bool,
}

impl LineContext {
    pub(in crate::native::lower) fn new(graph: &Graph, state: &str, line: &LineInput) -> Self {
        let captures: Vec<_> = line
            .captures
            .iter()
            .map(|capture| {
                let Node::Parameter { ty, .. } = graph.nodes[&capture.binding] else {
                    unreachable!("line captures were checked");
                };
                (capture.binding, capture.from, llvm_type(ty))
            })
            .collect();
        let boundary = line.boundary.as_ref().map(|boundary| {
            (
                boundary.initial,
                llvm_type(fold_state_type(graph, boundary.state)),
            )
        });
        let index_capture = line
            .index_capture
            .as_ref()
            .map(|capture| (capture.binding, capture.from));
        let collection = line.collect_index.is_some();
        let fields = captures
            .iter()
            .map(|(_, _, ty)| ty.as_ref())
            .chain(boundary.iter().map(|(_, ty)| ty.as_ref()))
            .chain(index_capture.is_some().then_some("ptr"))
            .chain(collection.then_some("ptr"))
            .collect::<Vec<_>>();
        let storage = if fields.is_empty() {
            state.to_owned()
        } else {
            format!("{{ {state}, {} }}", fields.join(", "))
        };
        Self {
            storage,
            captures,
            boundary,
            index_capture,
            collection,
        }
    }

    pub(in crate::native::lower) fn store(&self, code: &mut Function<'_>, fold: Id) {
        for (index, &(binding, source, ref ty)) in self.captures.iter().enumerate() {
            let value = code.bound_value(source, format_args!("captured_{binding}"));
            let field = index + 1;
            writeln!(code.body,
                "  %capture_address_{binding} = getelementptr inbounds {}, ptr %fold_state_{fold}, i32 0, i32 {field}\n  store {ty} {value}, ptr %capture_address_{binding}",
                self.storage
            ).unwrap();
        }
        if let Some((initial, ty)) = &self.boundary {
            let field = self.captures.len() + 1;
            let initial = code.expression(*initial);
            writeln!(
                code.body,
                "  %boundary_{fold} = getelementptr inbounds {}, ptr %fold_state_{fold}, i32 0, i32 {field}\n  store {ty} {initial}, ptr %boundary_{fold}",
                self.storage,
            )
            .unwrap();
        }

        let index = self.captures.len() + usize::from(self.boundary.is_some()) + 1;
        if let Some((binding, from)) = self.index_capture {
            let value = code.line_index_value(from);
            writeln!(
                code.body,
                "  %slot_index_{binding} = getelementptr inbounds {}, ptr %fold_state_{fold}, i32 0, i32 {index}\n  store ptr {value}, ptr %slot_index_{binding}",
                self.storage,
            )
            .unwrap();
        }
        if self.collection {
            let field = index + usize::from(self.index_capture.is_some());
            writeln!(
                code.body,
                "  %collect_index_{fold} = getelementptr inbounds {}, ptr %fold_state_{fold}, i32 0, i32 {field}\n  store ptr %build_line_index_{fold}, ptr %collect_index_{fold}",
                self.storage,
            )
            .unwrap();
        }
    }

    fn load(&self) -> String {
        let mut code = String::new();
        for (index, &(binding, _, ref ty)) in self.captures.iter().enumerate() {
            let field = index + 1;
            writeln!(code,
                "  %capture_address_{binding} = getelementptr inbounds {}, ptr %state_address, i32 0, i32 {field}\n  %param_{binding} = load {ty}, ptr %capture_address_{binding}",
                self.storage
            ).unwrap();
        }
        let index = self.captures.len() + usize::from(self.boundary.is_some()) + 1;
        if let Some((binding, _)) = self.index_capture {
            writeln!(
                code,
                "  %slot_index_{binding} = getelementptr inbounds {}, ptr %state_address, i32 0, i32 {index}\n  %line_index_{binding} = load ptr, ptr %slot_index_{binding}",
                self.storage,
            )
            .unwrap();
        }
        if self.collection {
            let field = index + usize::from(self.index_capture.is_some());
            writeln!(
                code,
                "  %collection_slot = getelementptr inbounds {}, ptr %state_address, i32 0, i32 {field}\n  %collection = load ptr, ptr %collection_slot",
                self.storage,
            )
            .unwrap();
        }
        code
    }

    fn observe(&self, line: &LineInput) -> String {
        let Some(binding) = line
            .boundary
            .as_ref()
            .and_then(|boundary| boundary.observed)
        else {
            return String::new();
        };
        let (_, ty) = self
            .boundary
            .as_ref()
            .expect("the boundary state is allocated");
        let field = self.captures.len() + 1;
        format!(
            "  %observed_state = getelementptr inbounds {}, ptr %state_address, i32 0, i32 {field}\n  %param_{binding} = load {ty}, ptr %observed_state\n",
            self.storage,
        )
    }
}

pub(super) fn emit(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    module: &mut String,
) {
    let Node::FoldFile {
        initial,
        state,
        line: Some(line),
        update,
        until,
        output,
        ..
    } = node
    else {
        unreachable!("a line fold has a line binding");
    };
    if let Some(output) = output
        && let Some(literals) = ordinal_output(graph, line, output, *state, *initial, *update)
    {
        emit_ordinal_output(module, id, output, literals);
        return;
    }
    let state = *state;
    let binding = line.binding;
    let ty = llvm_type(fold_state_type(graph, state));
    let view = llvm_type(Type::ByteView);
    let context = LineContext::new(graph, &ty, line);
    if let Some(boundary) = &line.boundary {
        emit_boundary(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            boundary,
            &context,
            &ty,
            module,
        );
    }
    let captures = context.load();
    let observed = context.observe(line);
    let termination = line_termination(line);
    let observations = line_observations(line, &view);
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let mut projected = line
        .projection
        .as_ref()
        .map_or_else(String::new, |projection| {
            let binding = projection.binding;
            let ty = llvm_type(fold_state_type(graph, binding));
            let value = code.expression(projection.value);
            writeln!(code.body, "  %param_{binding} = freeze {ty} {value}").unwrap();
            format!(", {ty} %param_{binding}")
        });
    if let Some(capture) = &line.index_capture
        && let Some(probe) = &capture.probe
    {
        emit_index_probe(&mut code, capture.binding, probe, &view);
        write!(
            projected,
            ", i1 %param_{}, {view} %param_{}",
            probe.present, probe.value
        )
        .unwrap();
    }
    let value = code.expression(*update);
    module.push_str(&code.constants);
    let output_arg = if output.is_some() {
        ", ptr %range, ptr %output"
    } else {
        ""
    };
    let result = if let Some(output) = output {
        emit_selection(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            state,
            line,
            output,
            &context,
            &projected,
            module,
        );
        format!(
            "  %selected = call i32 @mizume.select.line.{id}({ty} {value}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %range, ptr %output, ptr %observation{projected})\n  ret i32 %selected"
        )
    } else if let Some(collection) = &line.collect_index {
        emit_index_collection(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            state,
            line,
            collection,
            &context,
            &projected,
            module,
        );
        format!(
            "  %stored_key = call i32 @mizume.collect.index.{id}({ty} {value}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %observation{projected})\n  ret i32 %stored_key"
        )
    } else if let Some(until) = until {
        let mut stop = Function::new(graph, fields, None, FileFoldCode::default());
        let finished = stop.expression(*until);
        module.push_str(&stop.constants);
        writeln!(module,
            "define internal i1 @mizume.fold.until.{id}({ty} %param_{state}, ptr %state_address) {{\nentry:\n{captures}{}  ret i1 {finished}\n}}",
            stop.body,
        ).unwrap();
        format!(
            "  %stop = call i1 @mizume.fold.until.{id}({ty} {value}, ptr %state_address)\n  %status = zext i1 %stop to i32\n  ret i32 %status"
        )
    } else {
        "  ret i32 0".to_owned()
    };
    writeln!(
        module,
        r#"
define internal i32 @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length, i32 %terminated{output_arg}, ptr %observation) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
  %line = insertvalue {view} poison, ptr %data, 0
  %param_{binding} = insertvalue {view} %line, i64 %length, 1
{termination}{captures}{observed}{observations}{body}  store {ty} {value}, ptr %state_address
{result}
}}
"#,
        body = code.body
    )
    .unwrap();
}

fn emit_index_probe(code: &mut Function<'_>, owner: Id, probe: &LineIndexProbe, view: &str) {
    let LineIndexProbe {
        key,
        when,
        present,
        value,
    } = *probe;
    if let Some(when) = when {
        let condition = code.expression(when);
        writeln!(
            code.body,
            "  br i1 {condition}, label %index_lookup, label %index_skipped\nindex_lookup:"
        )
        .unwrap();
    }
    let key = code.expression(key);
    writeln!(
        code.body,
        r#"  %index_key = extractvalue {view} {key}, 0
  %index_key_length = extractvalue {view} {key}, 1
  %index_payload_address = alloca ptr
  %index_lookup_result = call i64 @mizume_line_index_payload(ptr %line_index_{owner}, ptr %index_key, i64 %index_key_length, ptr %index_payload_address)
  %index_present = icmp sge i64 %index_lookup_result, 0
  %index_payload_length = select i1 %index_present, i64 %index_lookup_result, i64 0
  %index_payload_data = load ptr, ptr %index_payload_address
  %index_payload = insertvalue {view} poison, ptr %index_payload_data, 0
  %index_view = insertvalue {view} %index_payload, i64 %index_payload_length, 1"#
    ).unwrap();
    if when.is_some() {
        code.body.push_str(concat!(
            "  br label %index_looked_up\nindex_looked_up:\n  br label %index_ready\n",
            "index_skipped:\n  br label %index_ready\nindex_ready:\n",
        ));
        writeln!(code.body, "  %param_{present} = phi i1 [ %index_present, %index_looked_up ], [ false, %index_skipped ]\n  %param_{value} = phi {view} [ %index_view, %index_looked_up ], [ zeroinitializer, %index_skipped ]").unwrap();
    } else {
        writeln!(code.body, "  %param_{present} = freeze i1 %index_present\n  %param_{value} = freeze {view} %index_view").unwrap();
    }
}

fn emit_index_collection(
    mut code: Function<'_>,
    id: Id,
    state: Id,
    line: &LineInput,
    collection: &LineIndexCollection,
    context: &LineContext,
    projected: &str,
    module: &mut String,
) {
    let ty = llvm_type(fold_state_type(code.graph, state));
    let view = llvm_type(Type::ByteView);
    let binding = line.binding;
    let termination = line_termination(line);
    let captures = context.load();
    let observed = context.observe(line);
    let observations = line_observations(line, &view);
    let rejected = if collection.rejected_state.is_some() {
        LINE_REJECTED
    } else {
        65
    };

    if let Some(reject) = collection.reject_when {
        let reject = code.expression(reject);
        writeln!(
            code.body,
            "  br i1 {reject}, label %reject, label %consider\nreject:\n  ret i32 {rejected}\nconsider:"
        )
        .unwrap();
    }
    if let Some(keep) = collection.when {
        let keep = code.expression(keep);
        writeln!(
            code.body,
            "  br i1 {keep}, label %collect, label %skip\nskip:\n  ret i32 0\ncollect:"
        )
        .unwrap();
    }
    let key = code.expression(collection.key);
    writeln!(
        code.body,
        "  %key_data = extractvalue {view} {key}, 0\n  %key_length = extractvalue {view} {key}, 1"
    )
    .unwrap();
    if let Some(payload) = &collection.payload {
        let value = code.expression(payload.value);
        writeln!(
            code.body,
            r#"  %payload_data = extractvalue {view} {value}, 0
  %payload_length = extractvalue {view} {value}, 1
  %status = call i32 @mizume_line_index_insert_payload(ptr %collection, ptr %key_data, i64 %key_length, ptr %payload_data, i64 %payload_length)"#
        ).unwrap();
    } else {
        let flag = code.expression(collection.flag.expect("the flag collector was checked"));
        writeln!(
            code.body,
            r#"  %flag = zext i1 {flag} to i32
  %status = call i32 @mizume_line_index_insert(ptr %collection, ptr %key_data, i64 %key_length, i32 %flag)"#
        ).unwrap();
    }
    code.body.push_str("  ret i32 %status");
    module.push_str(&code.constants);
    writeln!(
        module,
        "define internal i32 @mizume.collect.index.{id}({ty} %param_{state}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %observation{projected}) {{\nentry:\n{}{termination}{captures}{observed}{observations}{}\n}}",
        code.allocas, code.body,
    )
    .unwrap();

    let mut finish = Function::new(code.graph, code.fields, None, FileFoldCode::default());
    if let Some(accept) = collection.accept {
        let accept = finish.expression(accept);
        writeln!(
            finish.body,
            "  br i1 {accept}, label %seal, label %reject\nreject:\n  ret i32 {rejected}\nseal:"
        )
        .unwrap();
    }
    module.push_str(&finish.constants);
    writeln!(
        module,
        "define internal i32 @mizume.finish.index.{id}(ptr %state_address) {{\nentry:\n{}  %param_{state} = load {ty}, ptr %state_address\n{captures}{}  %status = call i32 @mizume_line_index_seal(ptr %collection)\n  ret i32 %status\n}}",
        finish.allocas, finish.body,
    )
    .unwrap();
}

// A fixed sequence can render directly from the borrowed row and its ordinal.
fn ordinal_output(
    graph: &Graph,
    line: &LineInput,
    output: &FileTransform,
    state: Id,
    initial: Id,
    update: Id,
) -> Option<[Vec<u8>; 3]> {
    let ordinal = line.ordinal?;
    if output.stdout_frame_max_bytes.is_some()
        || output.stdout_when.is_some()
        || output.line_fallback.is_some()
        || line.projection.is_some()
        || line
            .index_capture
            .as_ref()
            .is_some_and(|capture| capture.probe.is_some())
        || line.boundary.is_some()
        || line.previous.is_some()
        || output.reject_when.is_some()
        || output.accept.is_some()
        || output.line_counts.is_some()
        || graph.nodes[&output.keep_line?] != (Node::Bool { value: true })
    {
        return None;
    }
    let unchanged = match &graph.nodes[&update] {
        Node::Read { binding } => *binding == state,
        Node::Bool { .. } => graph.nodes[&update] == graph.nodes[&initial],
        _ => false,
    };
    if !unchanged {
        return None;
    }

    let mut literals = [Vec::new(), Vec::new(), Vec::new()];
    let mut group = 0;
    for part in &output.line_parts {
        match part {
            LinePart::Literal { bytes, when: None } => literals[group].extend_from_slice(bytes),
            LinePart::Decimal { value, when: None }
                if group == 0 && graph.nodes[value] == (Node::Read { binding: ordinal }) =>
            {
                group = 1;
            }
            LinePart::View { value, when: None }
                if group == 1
                    && graph.nodes[value]
                        == (Node::Read {
                            binding: line.binding,
                        }) =>
            {
                group = 2;
            }
            _ => return None,
        }
    }
    (group == 2).then_some(literals)
}

fn emit_ordinal_output(
    module: &mut String,
    id: Id,
    output: &FileTransform,
    literals: [Vec<u8>; 3],
) {
    let mut fragments = Vec::with_capacity(literals.len());
    for (index, bytes) in literals.iter().enumerate() {
        let pointer = if bytes.is_empty() {
            "null".to_owned()
        } else {
            let name = format!("mizume.ordinal.bytes.{id}.{index}");
            byte_constant(module, &name, bytes, false);
            format!("@{name}")
        };
        fragments.push(format!(
            "{{ ptr, i64 }} {{ ptr {pointer}, i64 {} }}",
            bytes.len()
        ));
    }
    writeln!(module,
        "@mizume.ordinal.plan.{id} = private constant [3 x {{ ptr, i64 }}] [{}]\n@mizume.select.plan.{id} = private constant {{ ptr, ptr, i64, ptr, i64, i32, ptr, i32, i32 }} {{ ptr null, ptr null, i64 {}, ptr null, i64 0, i32 0, ptr @mizume.ordinal.plan.{id}, i32 0, i32 {} }}",
        fragments.join(", "), output.max_bytes, u8::from(output.candidate),
    ).unwrap();
}

fn line_observations(line: &LineInput, view: &str) -> String {
    let mut code = String::new();
    if let Some(ordinal) = line.ordinal {
        writeln!(code,
            "  %ordinal_address = getelementptr {{ ptr, i64 }}, ptr %observation, i32 0, i32 1\n  %param_{ordinal} = load i64, ptr %ordinal_address"
        ).unwrap();
    }
    if let Some(previous) = &line.previous {
        code.push_str("  %history = load ptr, ptr %observation\n");
        code.push_str(&load_previous("line", 0, previous, view));
    }
    code
}

pub(super) fn load_previous(
    label: &str,
    index: usize,
    previous: &crate::model::LinePrevious,
    view_type: &str,
) -> String {
    let binding = previous.binding;
    let present = previous.present;
    format!(
        r#"
  %{label}_prior_row = getelementptr {{ ptr, i64, i32 }}, ptr %history, i64 {index}
  %{label}_prior = load {{ ptr, i64, i32 }}, ptr %{label}_prior_row
  %{label}_prior_data = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 0
  %{label}_prior_size = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 1
  %{label}_prior_flags = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 2
  %{label}_prior_view = insertvalue {view_type} poison, ptr %{label}_prior_data, 0
  %param_{binding} = insertvalue {view_type} %{label}_prior_view, i64 %{label}_prior_size, 1
  %{label}_had_line = and i32 %{label}_prior_flags, 1
  %param_{present} = icmp ne i32 %{label}_had_line, 0
"#
    )
}

fn line_termination(line: &LineInput) -> String {
    line.terminated.map_or_else(String::new, |binding| {
        format!("  %param_{binding} = icmp ne i32 %terminated, 0\n")
    })
}

fn emit_boundary(
    mut code: Function<'_>,
    id: Id,
    boundary: &LineBoundary,
    context: &LineContext,
    fold_state: &str,
    module: &mut String,
) {
    let state = boundary.state;
    let chunk = boundary.chunk;
    let ty = llvm_type(fold_state_type(code.graph, state));
    let view = llvm_type(Type::ByteView);
    let value = code.expression(boundary.update);
    let boundary_index = context.captures.len() + 1;
    let offset = code.fields[&boundary.offset].index;
    let fold_state = boundary.fold_state.map_or_else(String::new, |binding| {
        format!("  %param_{binding} = load {fold_state}, ptr %context\n")
    });
    module.push_str(&code.constants);
    writeln!(
        module,
        r#"
define internal i64 @mizume.boundary.{id}(ptr %context, ptr %data, i64 %length) {{
entry:
  %state_slot = getelementptr inbounds {storage}, ptr %context, i32 0, i32 {boundary_index}
  %param_{state} = load {ty}, ptr %state_slot
{fold_state}  %chunk = insertvalue {view} poison, ptr %data, 0
  %param_{chunk} = insertvalue {view} %chunk, i64 %length, 1
{body}  %offset = extractvalue {ty} {value}, {offset}
  store {ty} {value}, ptr %state_slot
  ret i64 %offset
}}
"#,
        storage = context.storage,
        body = code.body,
    )
    .unwrap();
}

fn emit_selection(
    mut code: Function<'_>,
    id: Id,
    state: Id,
    line: &LineInput,
    output: &FileTransform,
    context: &LineContext,
    projected: &str,
    module: &mut String,
) {
    let ty = llvm_type(fold_state_type(code.graph, state));
    let view = llvm_type(Type::ByteView);
    let binding = line.binding;
    let termination = line_termination(line);
    let captures = context.load();
    let observed = context.observe(line);
    let observations = line_observations(line, &view);
    let rejection_code = if output.rejected_state.is_some() {
        LINE_REJECTED
    } else {
        65
    };
    if let Some(reject) = output.reject_when {
        let reject = code.expression(reject);
        writeln!(
            code.body,
            "  br i1 {reject}, label %invalid, label %choose\ninvalid:\n  ret i32 {rejection_code}\nchoose:"
        )
        .unwrap();
    }
    if output.stdout_when.is_some() {
        code.body.push_str(concat!(
            "  %output_enabled = icmp ne ptr %output, null\n",
            "  br i1 %output_enabled, label %enabled_output, label %validation_only\n",
            "validation_only:\n  ret i32 0\nenabled_output:\n",
        ));
    }
    if let Some(fallback) = &output.line_fallback {
        emit_fallback(&mut code, fallback);
    }
    let keep = code.expression(output.keep_line.expect("checked line condition"));
    let range = output.line_extent();
    let single_view = output
        .line_view
        .map(|value| LinePart::View { value, when: None });
    let parts = if single_view.is_some() {
        single_view.as_slice()
    } else {
        &output.line_parts
    };
    if let Some(group_by) = output
        .count_keys
        .as_ref()
        .and_then(|counts| counts.group_by)
    {
        writeln!(
            code.body,
            "  br i1 {keep}, label %project_key, label %skip_line\nproject_key:"
        )
        .unwrap();
        let key = code.expression(group_by);
        writeln!(
            code.body,
            "  store {view} {key}, ptr %range\n  ret i32 4\nskip_line:\n  ret i32 0"
        )
        .unwrap();
    } else if !parts.is_empty() {
        emit_parts(&mut code, id, Some(&keep), parts, 3);
    } else if let Some(range) = range {
        writeln!(
            code.body,
            "  br i1 {keep}, label %select_range, label %skip_line\nselect_range:"
        )
        .unwrap();
        if let Some(condition) = output.line_splice.as_ref().and_then(|splice| splice.when) {
            let splice = code.expression(condition);
            writeln!(
                code.body,
                "  br i1 {splice}, label %measure_range, label %whole_line\nwhole_line:\n  ret i32 2\nmeasure_range:"
            )
            .unwrap();
        }
        let start = code.expression(range.start);
        let end = code.expression(range.end);
        writeln!(
            code.body,
            r#"  %start = insertvalue {{ i64, i64 }} poison, i64 {start}, 0
  %extent = insertvalue {{ i64, i64 }} %start, i64 {end}, 1
  store {{ i64, i64 }} %extent, ptr %range
  ret i32 1
skip_line:
  ret i32 0"#
        )
        .unwrap();
    } else {
        writeln!(
            code.body,
            "  %selected = zext i1 {keep} to i32\n  ret i32 %selected"
        )
        .unwrap();
    }
    module.push_str(&code.constants);
    writeln!(
        module,
        "define internal i32 @mizume.select.line.{id}({ty} %param_{state}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %range, ptr %output, ptr %observation{projected}) {{\nentry:\n{termination}{captures}{observed}{observations}{}\n}}",
        code.body,
    )
    .unwrap();
    if let Some(counts) = &output.count_keys {
        let mut render = Function::new(code.graph, code.fields, None, FileFoldCode::default());
        emit_parts(&mut render, id, None, &counts.parts, 0);
        module.push_str(&render.constants);
        writeln!(
            module,
            "define internal i32 @mizume.key.render.{id}(ptr %output, ptr %data, i64 %length, i64 %param_{count}) {{\nentry:\n  %key = insertvalue {view} poison, ptr %data, 0\n  %param_{key} = insertvalue {view} %key, i64 %length, 1\n{body}}}",
            count = counts.count, key = counts.key, body = render.body,
        ).unwrap();
    }
    let finish = if let Some(accept) = output.accept {
        let mut accept_code = Function::new(code.graph, code.fields, None, FileFoldCode::default());
        let accept = accept_code.expression(accept);
        module.push_str(&accept_code.constants);
        writeln!(module, "define internal i32 @mizume.select.finish.{id}(ptr %state_address) {{\nentry:\n  %param_{state} = load {ty}, ptr %state_address\n{captures}{}  %status = select i1 {accept}, i32 0, i32 {rejection_code}\n  ret i32 %status\n}}", accept_code.body).unwrap();
        format!("@mizume.select.finish.{id}")
    } else {
        "null".to_owned()
    };
    let (replacement, replacement_len) = if let Some(splice) = &output.line_splice {
        let global = format!("@mizume.splice.bytes.{id}");
        let bytes = &splice.replacement;
        byte_constant(module, &global[1..], bytes, bytes.is_empty());
        (global, bytes.len())
    } else {
        ("null".to_owned(), 0)
    };
    writeln!(
        module,
        "@mizume.select.plan.{id} = private constant {{ ptr, ptr, i64, ptr, i64, i32, ptr, i32, i32 }} {{ ptr @mizume.fold.{id}, ptr {finish}, i64 {}, ptr {replacement}, i64 {replacement_len}, i32 {}, ptr null, i32 {}, i32 {} }}",
        output.max_bytes,
        u8::from(range.is_some()),
        output.stdout_frame_max_bytes.unwrap_or(0),
        u8::from(output.candidate),
    )
    .unwrap();
}

fn emit_fallback(code: &mut Function<'_>, fallback: &LineFallback) {
    if fallback.prefix_lines > 0 {
        writeln!(code.body,
            "  %prefix_position = getelementptr {{ ptr, i64 }}, ptr %observation, i32 0, i32 1\n  %prefix_ordinal = load i64, ptr %prefix_position\n  %is_prefix = icmp ule i64 %prefix_ordinal, {}\n  br i1 %is_prefix, label %keep_prefix, label %observe_fallback\nkeep_prefix:\n  ret i32 2\nobserve_fallback:",
            fallback.prefix_lines,
        ).unwrap();
    }
    let observed = code.expression(fallback.disabled_by);
    writeln!(code.body,
        "  %disable_fallback = zext i1 {observed} to i32\n  %fallback_status = call i32 @mizume_line_fallback(ptr %output, i32 %disable_fallback)\n  switch i32 %fallback_status, label %fallback_io_error [ i32 0, label %preferred_line i32 1, label %provisional_line ]\nfallback_io_error:\n  ret i32 %fallback_status\nprovisional_line:"
    ).unwrap();
    let keep = code.expression(fallback.keep);
    writeln!(
        code.body,
        "  %keep_provisional = zext i1 {keep} to i32\n  ret i32 %keep_provisional\npreferred_line:"
    )
    .unwrap();
}

pub(super) fn emit_parts(
    code: &mut Function<'_>,
    fold: Id,
    keep: Option<&str>,
    parts: &[LinePart],
    done: i32,
) {
    if let Some(keep) = keep {
        writeln!(
            code.body,
            "  br i1 {keep}, label %part_0, label %skip_line\nskip_line:\n  ret i32 0"
        )
        .unwrap();
    } else {
        code.body.push_str("  br label %part_0\n");
    }
    for (index, part) in parts.iter().enumerate() {
        writeln!(code.body, "part_{index}:").unwrap();
        if let Some(condition) = part.condition() {
            let emit = code.expression(condition);
            writeln!(
                code.body,
                "  br i1 {emit}, label %emit_part_{index}, label %part_{}\nemit_part_{index}:",
                index + 1
            )
            .unwrap();
        }
        let status = format!("%part_status_{index}");
        match part {
            LinePart::View { value, .. } => {
                let result = code.expression(*value);
                writeln!(code.body,
                    "  %part_data_{index} = extractvalue {{ ptr, i64 }} {result}, 0\n  %part_length_{index} = extractvalue {{ ptr, i64 }} {result}, 1\n  {status} = call i32 @mizume_line_append_bytes(ptr %output, ptr %part_data_{index}, i64 %part_length_{index})").unwrap();
            }
            LinePart::Decimal { value, .. } => {
                let result = code.expression(*value);
                writeln!(
                    code.body,
                    "  {status} = call i32 @mizume_line_append_size(ptr %output, i64 {result})"
                )
                .unwrap();
            }
            LinePart::Literal { bytes, .. } if bytes.is_empty() => {
                writeln!(code.body, "  br label %part_{}", index + 1).unwrap();
                continue;
            }
            LinePart::Literal { bytes, .. } => {
                let label = format!("mizume.line.literal.{fold}.{index}");
                byte_constant(&mut code.constants, &label, bytes, false);
                writeln!(code.body, "  {status} = call i32 @mizume_line_append_bytes(ptr %output, ptr @{label}, i64 {})", bytes.len()).unwrap();
            }
        }
        writeln!(code.body, "  %part_ok_{index} = icmp eq i32 {status}, 0\n  br i1 %part_ok_{index}, label %part_{}, label %part_failed_{index}\npart_failed_{index}:\n  ret i32 {status}", index+1).unwrap();
    }
    writeln!(code.body, "part_{}:\n  ret i32 {done}", parts.len()).unwrap();
}
