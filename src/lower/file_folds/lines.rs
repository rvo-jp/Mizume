use super::fold_state_type;
use crate::{
    lower::{FieldLayout, FileFoldCode, Function, LINE_REJECTED, llvm_type},
    model::{FileTransform, Graph, Id, LineInput, Node, Type},
};
use std::{borrow::Cow, collections::BTreeMap, fmt::Write};

pub(in crate::lower) struct LineContext {
    pub(in crate::lower) storage: String,
    captures: Vec<(Id, Id, Cow<'static, str>)>,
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
        let storage = if captures.is_empty() {
            state.to_owned()
        } else {
            let fields = captures
                .iter()
                .map(|(_, _, ty)| ty.as_ref())
                .collect::<Vec<_>>()
                .join(", ");
            format!("{{ {state}, {fields} }}")
        };
        Self { storage, captures }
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
    let captures = context.load();
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let value = code.expression(*update);
    module.push_str(&code.constants);
    let output_arg = if output.is_some() { ", ptr %range" } else { "" };
    let result = if let Some(output) = output {
        emit_selection(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            state,
            binding,
            output,
            &captures,
            module,
        );
        format!(
            "  %selected = call i32 @mizume.select.line.{id}({ty} {value}, {view} %param_{binding}, ptr %state_address, ptr %range)\n  ret i32 %selected"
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
define internal i32 @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length{output_arg}) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
  %line = insertvalue {view} poison, ptr %data, 0
  %param_{binding} = insertvalue {view} %line, i64 %length, 1
{captures}{body}  store {ty} {value}, ptr %state_address
{result}
}}
"#,
        body = code.body
    )
    .unwrap();
}

fn emit_selection(
    mut code: Function<'_>,
    id: Id,
    state: Id,
    binding: Id,
    output: &FileTransform,
    captures: &str,
    module: &mut String,
) {
    let ty = llvm_type(fold_state_type(code.graph, state));
    let view = llvm_type(Type::ByteView);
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
    if let Some(range) = output.line_extent() {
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
        "define internal i32 @mizume.select.line.{id}({ty} %param_{state}, {view} %param_{binding}, ptr %state_address, ptr %range) {{\nentry:\n{captures}{}\n}}",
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
        u8::from(output.line_extent().is_some()),
    )
    .unwrap();
}
