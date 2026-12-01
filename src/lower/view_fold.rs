use super::{FieldLayout, FileFoldCode, Function, fold_state_type, llvm_type, view_scan};
use crate::{
    model::{Graph, Id, Node},
    native::{
        affine_fold::view::{self, Table},
        crc32::{self, Builtin},
    },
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

pub(super) fn emit_crc32_helper(implementation: Builtin, module: &mut String) {
    match implementation {
        Builtin::Aarch64Ieee => {
            emit_crc32_arm_words(module, "", "");
            emit_crc32_loop(module, "", "", "");
        }
        Builtin::SlicingBy8 => {
            emit_crc32_tables(module);
            emit_crc32_loop(module, "", "", "");
        }
        Builtin::Aarch64Dispatch => {
            emit_crc32_tables(module);
            emit_crc32_loop(module, ".portable", "", "");
            emit_crc32_arm_words(module, ".hw", ARM_CRC_FEATURE);
            emit_crc32_loop(module, ".hw", ".hw", ARM_CRC_LOOP_FEATURE);
            // Linux arm64 defines AT_HWCAP as 16 and HWCAP_CRC32 as 1<<7.
            module.push_str(
                r#"declare dso_local i64 @getauxval(i64)
define internal i32 @mizume.view.crc32({ ptr, i64 } %view, i32 %initial) {
entry:
  %features = call i64 @getauxval(i64 16)
  %available = and i64 %features, 128
  %has_crc = icmp ne i64 %available, 0
  br i1 %has_crc, label %hardware, label %software
hardware:
  %fast = call i32 @mizume.view.crc32.hw({ ptr, i64 } %view, i32 %initial)
  ret i32 %fast
software:
  %portable = call i32 @mizume.view.crc32.portable({ ptr, i64 } %view, i32 %initial)
  ret i32 %portable
}
"#,
            );
        }
    }
}

const ARM_CRC_FEATURE: &str = r#" "target-features"="+crc""#;
// Separate machine code at the hardware boundary even after optimizing the IR.
const ARM_CRC_LOOP_FEATURE: &str = r#" noinline "target-features"="+crc""#;

fn emit_crc32_arm_words(module: &mut String, suffix: &str, features: &str) {
    writeln!(
        module,
        r#"declare i32 @llvm.aarch64.crc32x(i32, i64)
declare i32 @llvm.aarch64.crc32b(i32, i32)
define internal i32 @mizume.crc32.word{suffix}(i32 %seed, i64 %word) alwaysinline{features} {{
  %next = call i32 @llvm.aarch64.crc32x(i32 %seed, i64 %word)
  ret i32 %next
}}
define internal i32 @mizume.crc32.byte{suffix}(i32 %seed, i32 %octet) alwaysinline{features} {{
  %next = call i32 @llvm.aarch64.crc32b(i32 %seed, i32 %octet)
  ret i32 %next
}}"#
    )
    .unwrap();
}

fn emit_crc32_loop(module: &mut String, loop_suffix: &str, step_suffix: &str, features: &str) {
    // On the supported little-endian targets, the lowest byte of a loaded word is
    // the first byte of the exact graph recurrence. There is no seed complement.
    writeln!(
        module,
        r#"define internal i32 @mizume.view.crc32{loop_suffix}({{ ptr, i64 }} %view, i32 %initial){features} {{
entry:
  %data = extractvalue {{ ptr, i64 }} %view, 0
  %length = extractvalue {{ ptr, i64 }} %view, 1
  br label %word_test
word_test:
  %at = phi i64 [ 0, %entry ], [ %next_word, %word ]
  %crc = phi i32 [ %initial, %entry ], [ %word_crc, %word ]
  %remaining = sub nuw i64 %length, %at
  %full_word = icmp uge i64 %remaining, 8
  br i1 %full_word, label %word, label %tail_test
word:
  %address = getelementptr inbounds i8, ptr %data, i64 %at
  %input = load i64, ptr %address, align 1
  %word_crc = call i32 @mizume.crc32.word{step_suffix}(i32 %crc, i64 %input)
  %next_word = add nuw i64 %at, 8
  br label %word_test
tail_test:
  %tail_at = phi i64 [ %at, %word_test ], [ %next_tail, %tail ]
  %tail_state = phi i32 [ %crc, %word_test ], [ %tail_crc, %tail ]
  %inside = icmp ult i64 %tail_at, %length
  br i1 %inside, label %tail, label %done
tail:
  %next_address = getelementptr inbounds i8, ptr %data, i64 %tail_at
  %byte = load i8, ptr %next_address, align 1
  %octet = zext i8 %byte to i32
  %tail_crc = call i32 @mizume.crc32.byte{step_suffix}(i32 %tail_state, i32 %octet)
  %next_tail = add nuw i64 %tail_at, 1
  br label %tail_test
done:
  ret i32 %tail_state
}}"#
    ).unwrap();
}

fn emit_crc32_tables(module: &mut String) {
    let entries = crc32::byte_tables()
        .into_iter()
        .flatten()
        .map(|entry| format!("i32 {entry}"))
        .collect::<Vec<_>>()
        .join(", ");
    writeln!(
        module,
        "@mizume.crc32.tables = private unnamed_addr constant [2048 x i32] [{entries}], align 64"
    )
    .unwrap();
    module.push_str(
        r#"define internal i32 @mizume.crc32.byte(i32 %seed, i32 %octet) alwaysinline {
  %mixed = xor i32 %seed, %octet
  %index = and i32 %mixed, 255
  %position = getelementptr inbounds [2048 x i32], ptr @mizume.crc32.tables, i64 0, i32 %index
  %table = load i32, ptr %position, align 4
  %high = lshr i32 %seed, 8
  %next = xor i32 %high, %table
  ret i32 %next
}
define internal i32 @mizume.crc32.word(i32 %seed, i64 %word) alwaysinline {
  %extended = zext i32 %seed to i64
  %mixed = xor i64 %word, %extended
"#,
    );
    // Older byte contributions pass through more zero-byte updates.
    let mut prior = "0".to_owned();
    for byte in 0..8 {
        let shift = byte * 8;
        let slice = (7 - byte) * 256;
        writeln!(module, r#"  %shifted{byte} = lshr i64 %mixed, {shift}
  %octet{byte} = and i64 %shifted{byte}, 255
  %index{byte} = add nuw i64 %octet{byte}, {slice}
  %position{byte} = getelementptr inbounds [2048 x i32], ptr @mizume.crc32.tables, i64 0, i64 %index{byte}
  %lookup{byte} = load i32, ptr %position{byte}, align 4
  %partial{byte} = xor i32 {prior}, %lookup{byte}"#).unwrap();
        prior = format!("%partial{byte}");
    }
    writeln!(module, "  ret i32 {prior}\n}}").unwrap();
}

pub(super) fn emit_builtin_crc32_fold(id: Id, module: &mut String) {
    writeln!(
        module,
        r#"define internal i32 @mizume.view.fold.{id}({{ ptr, i64 }} %view, i32 %initial) {{
  %value = call i32 @mizume.view.crc32({{ ptr, i64 }} %view, i32 %initial)
  ret i32 %value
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
