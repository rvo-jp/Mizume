use super::{emit_until, fold_state_type};
use crate::{
    lower::{FieldLayout, FileFoldCode, Function, llvm_type},
    model::{FileTransform, Graph, Id, Node, Type},
};
use std::{collections::BTreeMap, fmt::Write};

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
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let value = code.expression(*update);
    module.push_str(&code.constants);
    let result = if let Some(output) = output {
        emit_selection(
            Function::new(graph, fields, None, FileFoldCode::default()),
            id,
            state,
            binding,
            &ty,
            output,
            module,
        );
        format!(
            "  %selected = call i32 @mizume.select.line.{id}({ty} {value}, {view} %param_{binding})\n  ret i32 %selected"
        )
    } else if let Some(until) = until {
        emit_until(graph, fields, id, state, *until, &ty, module);
        format!(
            "  %stop = call i1 @mizume.fold.until.{id}({ty} {value})\n  %status = zext i1 %stop to i32\n  ret i32 %status"
        )
    } else {
        "  ret i32 0".to_owned()
    };
    writeln!(
        module,
        r#"
define internal i32 @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
  %line = insertvalue {view} poison, ptr %data, 0
  %param_{binding} = insertvalue {view} %line, i64 %length, 1
{body}  store {ty} {value}, ptr %state_address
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
    ty: &str,
    output: &FileTransform,
    module: &mut String,
) {
    let view = llvm_type(Type::ByteView);
    if let Some(reject) = output.reject_when {
        let reject = code.expression(reject);
        writeln!(
            code.body,
            "  br i1 {reject}, label %invalid, label %choose\ninvalid:\n  ret i32 65\nchoose:"
        )
        .unwrap();
    }
    let keep = code.expression(output.keep_line.expect("checked line condition"));
    module.push_str(&code.constants);
    writeln!(
        module,
        "define internal i32 @mizume.select.line.{id}({ty} %param_{state}, {view} %param_{binding}) {{\nentry:\n{}  %selected = zext i1 {keep} to i32\n  ret i32 %selected\n}}",
        code.body,
    )
    .unwrap();
    let finish = if let Some(accept) = output.accept {
        let mut accept_code = Function::new(code.graph, code.fields, None, FileFoldCode::default());
        let accept = accept_code.expression(accept);
        module.push_str(&accept_code.constants);
        writeln!(module, "define internal i32 @mizume.select.finish.{id}(ptr %state_address) {{\nentry:\n  %param_{state} = load {ty}, ptr %state_address\n{}  %status = select i1 {accept}, i32 0, i32 65\n  ret i32 %status\n}}", accept_code.body).unwrap();
        format!("@mizume.select.finish.{id}")
    } else {
        "null".to_owned()
    };
    writeln!(
        module,
        "@mizume.select.plan.{id} = private constant {{ ptr, ptr, i64 }} {{ ptr @mizume.fold.{id}, ptr {finish}, i64 {} }}",
        output.max_bytes,
    )
    .unwrap();
}
