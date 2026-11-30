use super::{FieldLayout, FileFoldCode, Function, fold_state_type, llvm_type, view_scan};
use crate::{
    model::{Graph, Id, Node},
    native::affine_fold::view::{self, Table},
};
use std::{collections::BTreeMap, fmt::Write};

pub(super) fn emit_crc32(id: Id, module: &mut String) {
    writeln!(
        module,
        r#"define internal i32 @mizume.view.fold.{id}({{ ptr, i64 }} %view, i32 %initial) {{
entry:
  %length = extractvalue {{ ptr, i64 }} %view, 1
  %empty = icmp eq i64 %length, 0
  br i1 %empty, label %identity, label %update
update:
  %data = extractvalue {{ ptr, i64 }} %view, 0
  %seed = xor i32 %initial, -1
  %extended = zext i32 %seed to i64
  %crc = call i64 @crc32_z(i64 %extended, ptr %data, i64 %length)
  %lower = trunc i64 %crc to i32
  %result = xor i32 %lower, -1
  ret i32 %result
identity:
  ret i32 %initial
}}"#
    )
    .unwrap();
}

pub(super) fn emit(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    module: &mut String,
) -> bool {
    let Node::FoldView {
        state,
        initial,
        byte,
        update,
        ..
    } = *node
    else {
        unreachable!("only view folds are emitted here");
    };
    if let Some(table) = view::table(graph, state, initial, byte, update) {
        return emit_table(module, id, &table);
    }
    let ty = llvm_type(fold_state_type(graph, state));
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let next = code.expression(update);
    module.push_str(&code.constants);
    writeln!(
        module,
        r#"define internal {ty} @mizume.view.fold.{id}({{ ptr, i64 }} %view, {ty} %initial) {{
entry:
  %len = extractvalue {{ ptr, i64 }} %view, 1
  %data = extractvalue {{ ptr, i64 }} %view, 0
  br label %test
test:
  %position = phi i64 [ 0, %entry ], [ %next_position, %step_done ]
  %param_{state} = phi {ty} [ %initial, %entry ], [ {next}, %step_done ]
  %inside = icmp ult i64 %position, %len
  br i1 %inside, label %step, label %done
step:
  %address = getelementptr inbounds i8, ptr %data, i64 %position
  %octet = load i8, ptr %address, align 1
  %param_{byte} = zext i8 %octet to i32
{body}  br label %step_done
step_done:
  %next_position = add nuw i64 %position, 1
  br label %test
done:
  ret {ty} %param_{state}
}}"#,
        body = code.body,
    )
    .unwrap();
    false
}

fn emit_table(module: &mut String, id: Id, table: &Table) -> bool {
    let breaks = table.prefix_breaks();
    if breaks.is_empty() {
        writeln!(module, "define internal i32 @mizume.view.fold.{id}({{ ptr, i64 }} %view, i32 %initial) {{\n  ret i32 {}\n}}",
            table.codes[table.initial]).unwrap();
        return false;
    }
    let total_breaks: usize = breaks
        .iter()
        .map(|&[first, last]| usize::from(last) - usize::from(first) + 1)
        .sum();
    let skip_prefix = breaks.len() <= 4 && total_breaks <= 224;
    let (prefix, start) = if skip_prefix {
        view_scan::emit(id, &breaks, module);
        (
            format!("  %prefix = call i64 @mizume.view_find.{id}({{ ptr, i64 }} %view, i64 0)\n"),
            "%prefix",
        )
    } else {
        (String::new(), "0")
    };
    let bytes = table.transitions.len();
    let modes = table.codes.len();
    write!(
        module,
        "@mizume.view.transitions.{id} = private unnamed_addr constant [{bytes} x i8] c\""
    )
    .unwrap();
    for entry in &table.transitions {
        write!(module, "\\{entry:02X}").unwrap();
    }
    let codes = table
        .codes
        .iter()
        .map(|code| format!("i32 {code}"))
        .collect::<Vec<_>>()
        .join(", ");
    writeln!(
        module,
        r#""
@mizume.view.codes.{id} = private unnamed_addr constant [{modes} x i32] [{codes}]
define internal i32 @mizume.view.fold.{id}({{ ptr, i64 }} %view, i32 %initial) {{
entry:
  %len = extractvalue {{ ptr, i64 }} %view, 1
  %data = extractvalue {{ ptr, i64 }} %view, 0
{prefix}  br label %test
test:
  %position = phi i64 [ {start}, %entry ], [ %next_position, %step ]
  %state = phi i64 [ {initial}, %entry ], [ %next_state, %step ]
  %inside = icmp ult i64 %position, %len
  br i1 %inside, label %step, label %done
step:
  %address = getelementptr inbounds i8, ptr %data, i64 %position
  %octet = load i8, ptr %address, align 1
  %input = zext i8 %octet to i64
  %row = shl nuw i64 %state, 8
  %index = or i64 %row, %input
  %lookup = getelementptr inbounds [{bytes} x i8], ptr @mizume.view.transitions.{id}, i64 0, i64 %index
  %transition = load i8, ptr %lookup, align 1
  %next_state = zext i8 %transition to i64
  %next_position = add nuw i64 %position, 1
  br label %test
done:
  %code = getelementptr inbounds [{modes} x i32], ptr @mizume.view.codes.{id}, i64 0, i64 %state
  %result = load i32, ptr %code, align 4
  ret i32 %result
}}"#,
        initial = table.initial,
    )
    .unwrap();
    skip_prefix
}
