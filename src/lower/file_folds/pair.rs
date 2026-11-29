//! Borrow one line from each bounded input and run the pure step on that pair.
use super::fold_state_type;
use crate::{
    lower::{FieldLayout, FileFoldCode, Function, LINE_REJECTED, llvm_type},
    model::{Graph, Id, Node, Type},
};
use std::{collections::BTreeMap, fmt::Write};

pub(in crate::lower) fn emit(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    module: &mut String,
) {
    let Node::FoldLinePair {
        state,
        update,
        left,
        right,
        output,
        ..
    } = node
    else {
        unreachable!("only paired line folds have paired callbacks");
    };
    let state_type = llvm_type(fold_state_type(graph, *state));
    let view_type = llvm_type(Type::ByteView);
    let mut signature = format!("{state_type} %param_{state}");
    let mut arguments = format!("{state_type} %previous");
    let mut bind_rows = String::new();
    for (index, (label, input)) in [("left", left), ("right", right)].into_iter().enumerate() {
        let binding = input.binding;
        writeln!(
            bind_rows,
            "  %{label}_view = insertvalue {view_type} poison, ptr %{label}, 0\n  %param_{binding} = insertvalue {view_type} %{label}_view, i64 %{label}_length, 1"
        ).unwrap();
        write!(signature, ", {view_type} %param_{binding}").unwrap();
        write!(arguments, ", {view_type} %param_{binding}").unwrap();
        for (flag, binding) in [(1, Some(input.present)), (2, input.terminated)] {
            if let Some(binding) = binding {
                writeln!(
                    bind_rows,
                    "  %flag_{binding} = and i32 %{label}_flags, {flag}\n  %param_{binding} = icmp ne i32 %flag_{binding}, 0"
                ).unwrap();
                write!(signature, ", i1 %param_{binding}").unwrap();
                write!(arguments, ", i1 %param_{binding}").unwrap();
            }
        }
        if let Some(previous) = &input.previous {
            let binding = previous.binding;
            let present = previous.present;
            writeln!(bind_rows,
                r#"  %{label}_prior_row = getelementptr {{ ptr, i64, i32 }}, ptr %history, i64 {index}
  %{label}_prior = load {{ ptr, i64, i32 }}, ptr %{label}_prior_row
  %{label}_prior_data = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 0
  %{label}_prior_size = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 1
  %{label}_prior_flags = extractvalue {{ ptr, i64, i32 }} %{label}_prior, 2
  %{label}_prior_view = insertvalue {view_type} poison, ptr %{label}_prior_data, 0
  %param_{binding} = insertvalue {view_type} %{label}_prior_view, i64 %{label}_prior_size, 1
  %{label}_had_line = and i32 %{label}_prior_flags, 1
  %param_{present} = icmp ne i32 %{label}_had_line, 0"#).unwrap();
            write!(
                signature,
                ", {view_type} %param_{binding}, i1 %param_{present}"
            )
            .unwrap();
            write!(
                arguments,
                ", {view_type} %param_{binding}, i1 %param_{present}"
            )
            .unwrap();
        }
    }

    let mut update_code = Function::new(graph, fields, None, FileFoldCode::default());
    let updated = update_code.expression(*update);
    module.push_str(&update_code.constants);
    writeln!(
        module,
        "define internal {state_type} @mizume.line_pair.update.{id}({signature}) {{\nentry:\n{}  ret {state_type} {updated}\n}}",
        update_code.body,
    ).unwrap();

    let mut advancing = Function::new(graph, fields, None, FileFoldCode::default());
    if let Some(output) = output
        && let Some(reject) = output.reject_when
    {
        let reject = advancing.expression(reject);
        let rejection = if output.rejected_state.is_some() {
            LINE_REJECTED
        } else {
            65
        };
        writeln!(advancing.body,
            "  br i1 {reject}, label %reject, label %advance_rows\nreject:\n  ret i32 {rejection}\nadvance_rows:").unwrap();
    }
    let mut decisions = ["true".to_owned(), "true".to_owned()];
    for (selected, input) in decisions.iter_mut().zip([left, right]) {
        if let Some(advance) = input.advance {
            *selected = advancing.expression(advance);
        }
    }
    let mut keep = ["false".to_owned(), "false".to_owned()];
    if let Some(output) = output {
        for (selected, expression) in keep.iter_mut().zip([output.keep_left, output.keep_right]) {
            if let Some(expression) = expression {
                *selected = advancing.expression(expression);
            }
        }
    }
    module.push_str(&advancing.constants);
    let [left_advance, right_advance] = decisions;
    let [keep_left, keep_right] = keep;
    writeln!(module,
        r#"
define internal i32 @mizume.line_pair.step.{id}(ptr %state, ptr %left, i64 %left_length, i32 %left_flags, ptr %right, i64 %right_length, i32 %right_flags, ptr %history) {{
entry:
  %previous = load {state_type}, ptr %state
{bind_rows}  %param_{state} = call {state_type} @mizume.line_pair.update.{id}({arguments})
  store {state_type} %param_{state}, ptr %state
{}  %left_advance = zext i1 {left_advance} to i32
  %right_advance = select i1 {right_advance}, i32 2, i32 0
  %advance = or i32 %left_advance, %right_advance
  %keep_left = select i1 {keep_left}, i32 4, i32 0
  %keep_right = select i1 {keep_right}, i32 8, i32 0
  %keep = or i32 %keep_left, %keep_right
  %decision = or i32 %advance, %keep
  ret i32 %decision
}}"#,
        advancing.body,
    ).unwrap();
}
