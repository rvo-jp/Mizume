use crate::{
    check::Buildable,
    lower::llvm_type,
    model::{BYTE_LIMIT, Id, Node, ReadLimitScope, Type, USAGE_EXIT},
};
use std::{collections::BTreeMap, fmt::Write};

pub fn emit(ir: &mut String, program: &Buildable<'_>) {
    let entry = program.entry();
    let types = program.entry_types();
    if types.is_empty() {
        writeln!(
            ir,
            "define i32 @main() {{\nentry:\n  %exit = call i32 @coctra.fn.{entry}()\n  ret i32 %exit\n}}\n"
        )
        .unwrap();
        return;
    }
    if types.contains(&Type::I32) {
        ir.push_str(PARSE_I32);
    }
    if types.contains(&Type::Bool) {
        ir.push_str(PARSE_BOOL);
    }

    let argc = types.len() + 1;
    let Node::Function { params, .. } = &program.graph().nodes[&entry] else {
        unreachable!("validated executable entry");
    };
    let read_limits = read_limits(program);
    let shared = read_limits.get(&None);
    writeln!(ir, "define i32 @main(i32 %argc, ptr %argv) {{\nentry:").unwrap();
    let shared_remaining = if let Some(total) = shared.and_then(|limits| limits.per_invocation) {
        writeln!(
            ir,
            "  %shared_remaining = alloca i64\n  store i64 {total}, ptr %shared_remaining"
        )
        .unwrap();
        "%shared_remaining"
    } else {
        "null"
    };
    writeln!(
        ir,
        "  %argc_ok = icmp eq i32 %argc, {argc}\n  br i1 %argc_ok, label %read_0, label %invalid"
    )
    .unwrap();
    let mut operands = Vec::new();
    for (index, &ty) in types.iter().enumerate() {
        let argv_index = index + 1;
        let llvm_ty = llvm_type(ty);
        let next = if argv_index == types.len() {
            String::from("invoke")
        } else {
            format!("read_{argv_index}")
        };
        writeln!(
            ir,
            "read_{index}:\n  %slot_{index} = getelementptr ptr, ptr %argv, i64 {argv_index}\n  %text_{index} = load ptr, ptr %slot_{index}"
        )
        .unwrap();
        let parser = match ty {
            Type::I32 => "coctra_arg_i32",
            Type::Bool => "coctra_arg_bool",
            Type::Size | Type::ByteView | Type::ByteOutput | Type::Record(_) => {
                unreachable!("entry parameter types were checked")
            }
            Type::Path => {
                let budget = emit_budget(
                    ir,
                    index,
                    read_limits.get(&Some(params[index])),
                    shared,
                    shared_remaining,
                );
                writeln!(ir,
                    "  %path_{index} = insertvalue {llvm_ty} poison, ptr %text_{index}, 0\n  %argument_{index} = insertvalue {llvm_ty} %path_{index}, ptr {budget}, 1\n  br label %{next}"
                ).unwrap();
                operands.push(format!("{llvm_ty} %argument_{index}"));
                continue;
            }
        };
        writeln!(
            ir,
            "  %pair_{index} = call {{ i1, {llvm_ty} }} @{parser}(ptr %text_{index})\n  %ok_{index} = extractvalue {{ i1, {llvm_ty} }} %pair_{index}, 0\n  %argument_{index} = extractvalue {{ i1, {llvm_ty} }} %pair_{index}, 1\n  br i1 %ok_{index}, label %{next}, label %invalid"
        )
        .unwrap();
        operands.push(format!("{llvm_ty} %argument_{index}"));
    }
    writeln!(
        ir,
        "invoke:\n  %exit = call i32 @coctra.fn.{entry}({})\n  ret i32 %exit\ninvalid:\n  ret i32 {USAGE_EXIT}\n}}\n",
        operands.join(", ")
    )
    .unwrap();
}

#[derive(Default)]
struct ReadLimits {
    per_read: Option<u32>,
    per_invocation: Option<u32>,
}

fn read_limits(program: &Buildable<'_>) -> BTreeMap<Option<Id>, ReadLimits> {
    let mut limits = BTreeMap::<Option<Id>, ReadLimits>::new();
    for node in program.graph().nodes.values() {
        if let Node::Requirement {
            file_read_limits: Some(entries),
            ..
        } = node
        {
            for limit in entries {
                let for_path = limits.entry(limit.parameter).or_default();
                let bound = match limit.scope {
                    ReadLimitScope::PerRead => &mut for_path.per_read,
                    ReadLimitScope::PerInvocation => &mut for_path.per_invocation,
                };
                *bound = Some(bound.map_or(limit.max_bytes, |old| old.min(limit.max_bytes)));
            }
        }
    }
    limits
}

fn emit_budget(
    ir: &mut String,
    index: usize,
    argument: Option<&ReadLimits>,
    shared: Option<&ReadLimits>,
    shared_remaining: &str,
) -> String {
    if argument.is_none() && shared.is_none() {
        return "null".into();
    }
    let per_read = [argument, shared]
        .into_iter()
        .flatten()
        .filter_map(|limits| limits.per_read)
        .min()
        .unwrap_or(BYTE_LIMIT as u32);
    let total = argument
        .and_then(|limits| limits.per_invocation)
        .map_or(u64::MAX, u64::from);
    writeln!(ir,
        "  %budget_{index} = alloca {{ i64, i64, ptr }}\n  %budget_value_{index} = insertvalue {{ i64, i64, ptr }} {{ i64 {per_read}, i64 {total}, ptr null }}, ptr {shared_remaining}, 2\n  store {{ i64, i64, ptr }} %budget_value_{index}, ptr %budget_{index}"
    ).unwrap();
    format!("%budget_{index}")
}

// argv supplies NUL-terminated strings. The loop advances only after a digit,
// and the accumulator is bounded before its next multiply.
const PARSE_I32: &str = r#"
define internal { i1, i32 } @coctra_arg_i32(ptr %text) {
entry:
  %first = load i8, ptr %text
  %negative = icmp eq i8 %first, 45
  %positive = icmp eq i8 %first, 43
  %has_sign = or i1 %negative, %positive
  %skip = zext i1 %has_sign to i64
  %start = getelementptr i8, ptr %text, i64 %skip
  %first_digit = load i8, ptr %start
  %empty = icmp eq i8 %first_digit, 0
  %limit = select i1 %negative, i64 2147483648, i64 2147483647
  br i1 %empty, label %invalid, label %scan
scan:
  %position = phi ptr [ %start, %entry ], [ %next, %advance ]
  %total = phi i64 [ 0, %entry ], [ %sum, %advance ]
  %byte = load i8, ptr %position
  %end = icmp eq i8 %byte, 0
  br i1 %end, label %finish, label %accumulate
accumulate:
  %digit = sub i8 %byte, 48
  %is_digit = icmp ult i8 %digit, 10
  %wide_digit = zext i8 %digit to i64
  %shifted = mul i64 %total, 10
  %sum = add i64 %shifted, %wide_digit
  %in_range = icmp ule i64 %sum, %limit
  %valid = and i1 %is_digit, %in_range
  br i1 %valid, label %advance, label %invalid
advance:
  %next = getelementptr i8, ptr %position, i64 1
  br label %scan
finish:
  %negated = sub i64 0, %total
  %number = select i1 %negative, i64 %negated, i64 %total
  %value = trunc i64 %number to i32
  %result = insertvalue { i1, i32 } { i1 true, i32 0 }, i32 %value, 1
  ret { i1, i32 } %result
invalid:
  ret { i1, i32 } { i1 false, i32 0 }
}
"#;

const PARSE_BOOL: &str = r#"
@coctra_true = private unnamed_addr constant [5 x i8] c"true\00"
@coctra_false = private unnamed_addr constant [6 x i8] c"false\00"

define internal i1 @coctra_arg_matches(ptr %text, ptr %literal) {
entry:
  br label %scan
scan:
  %index = phi i64 [ 0, %entry ], [ %next, %advance ]
  %left = getelementptr i8, ptr %text, i64 %index
  %right = getelementptr i8, ptr %literal, i64 %index
  %actual = load i8, ptr %left
  %expected = load i8, ptr %right
  %equal = icmp eq i8 %actual, %expected
  br i1 %equal, label %check_end, label %different
check_end:
  %end = icmp eq i8 %expected, 0
  br i1 %end, label %match, label %advance
advance:
  %next = add i64 %index, 1
  br label %scan
match:
  ret i1 true
different:
  ret i1 false
}

define internal { i1, i1 } @coctra_arg_bool(ptr %text) {
entry:
  %is_true = call i1 @coctra_arg_matches(ptr %text, ptr @coctra_true)
  br i1 %is_true, label %true, label %check_false
true:
  ret { i1, i1 } { i1 true, i1 true }
check_false:
  %is_false = call i1 @coctra_arg_matches(ptr %text, ptr @coctra_false)
  %result = insertvalue { i1, i1 } { i1 false, i1 false }, i1 %is_false, 0
  ret { i1, i1 } %result
}
"#;
