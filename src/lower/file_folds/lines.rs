use super::fold_state_type;
use crate::{
    lower::{FieldLayout, FileFoldCode, Function, LINE_REJECTED, llvm_type},
    model::{FileTransform, Graph, Id, LineBoundary, LineInput, Node, Type},
};
use std::{borrow::Cow, collections::BTreeMap, fmt::Write};

pub(in crate::lower) struct LineContext {
    pub(in crate::lower) storage: String,
    captures: Vec<(Id, Id, Cow<'static, str>)>,
    boundary: Option<(Id, Cow<'static, str>)>,
}

impl LineContext {
    pub(in crate::lower) fn new(graph: &Graph, state: &str, line: &LineInput) -> Self {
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
        let storage = if captures.is_empty() && boundary.is_none() {
            state.to_owned()
        } else {
            let fields = captures
                .iter()
                .map(|(_, _, ty)| ty.as_ref())
                .chain(boundary.iter().map(|(_, ty)| ty.as_ref()))
                .collect::<Vec<_>>()
                .join(", ");
            format!("{{ {state}, {fields} }}")
        };
        Self {
            storage,
            captures,
            boundary,
        }
    }

    pub(in crate::lower) fn store(&self, code: &mut Function<'_>, fold: Id) {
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
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let value = code.expression(*update);
    module.push_str(&code.constants);
    let output_arg = if output.is_some() { ", ptr %range" } else { "" };
    let result = if let Some(output) = output {
        emit_selection(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            state,
            line,
            output,
            &context,
            module,
        );
        format!(
            "  %selected = call i32 @mizume.select.line.{id}({ty} {value}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %range)\n  ret i32 %selected"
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
define internal i32 @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length, i32 %terminated{output_arg}) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
  %line = insertvalue {view} poison, ptr %data, 0
  %param_{binding} = insertvalue {view} %line, i64 %length, 1
{termination}{captures}{observed}{body}  store {ty} {value}, ptr %state_address
{result}
}}
"#,
        body = code.body
    )
    .unwrap();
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
    module: &mut String,
) {
    let ty = llvm_type(fold_state_type(code.graph, state));
    let view = llvm_type(Type::ByteView);
    let binding = line.binding;
    let termination = line_termination(line);
    let captures = context.load();
    let observed = context.observe(line);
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
    let keep = code.expression(output.keep_line.expect("checked line condition"));
    let range = output.line_extent();
    let has_extent = range.is_some() || output.line_view.is_some();
    if has_extent {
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
        let (start, end) = if let Some(range) = range {
            (code.expression(range.start), code.expression(range.end))
        } else {
            let selected = code.expression(output.line_view.expect("checked line view"));
            // The checker proves the loan comes from this line or is empty.
            // Normalizing the empty view also covers a rejected slice's null pointer.
            writeln!(
                code.body,
                r#"  %line_data = extractvalue {view} %param_{binding}, 0
  %selected_data = extractvalue {view} {selected}, 0
  %selected_len = extractvalue {view} {selected}, 1
  %line_address = ptrtoint ptr %line_data to i64
  %selected_address = ptrtoint ptr %selected_data to i64
  %view_offset = sub i64 %selected_address, %line_address
  %empty_view = icmp eq i64 %selected_len, 0
  %view_start = select i1 %empty_view, i64 0, i64 %view_offset
  %view_end = add i64 %view_start, %selected_len"#
            )
            .unwrap();
            ("%view_start".to_owned(), "%view_end".to_owned())
        };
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
        "define internal i32 @mizume.select.line.{id}({ty} %param_{state}, {view} %param_{binding}, i32 %terminated, ptr %state_address, ptr %range) {{\nentry:\n{termination}{captures}{observed}{}\n}}",
        code.body,
    )
    .unwrap();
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
        write!(
            module,
            "{global} = private constant [{} x i8] c\"",
            bytes.len().max(1)
        )
        .unwrap();
        if bytes.is_empty() {
            module.push_str("\\00");
        }
        for byte in bytes {
            write!(module, "\\{byte:02X}").unwrap();
        }
        module.push_str("\"\n");
        (global, bytes.len())
    } else {
        ("null".to_owned(), 0)
    };
    writeln!(
        module,
        "@mizume.select.plan.{id} = private constant {{ ptr, ptr, i64, ptr, i64, i32 }} {{ ptr @mizume.fold.{id}, ptr {finish}, i64 {}, ptr {replacement}, i64 {replacement_len}, i32 {} }}",
        output.max_bytes,
        u8::from(has_extent),
    )
    .unwrap();
}
