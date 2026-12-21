use crate::{
    check::Buildable,
    effects::EffectIndex,
    lower::{byte_constant, llvm_type, sums::payload_position},
    model::{
        BYTE_LIMIT, CliArgumentParser, CliChoice, FileReadLimit, Graph, Id, Node, ReadLimitScope,
        Type, USAGE_EXIT,
    },
};
use std::{collections::BTreeMap, fmt::Write};

pub fn emit(ir: &mut String, program: &Buildable<'_>, loads_arm_hwcap: bool) {
    let entry = program.entry();
    let types = program.entry_types();
    let graph = program.graph();
    let command_line = graph.command_line();
    let effects = EffectIndex::of(graph, false);
    let (report_broken_pipe, report_file_limit) = program.output_signals(&effects);
    let load_hwcap = if loads_arm_hwcap {
        "  call void @mizume.arm64.load_hwcap()\n"
    } else {
        ""
    };
    let mut startup = String::new();
    for (enabled, handler) in [
        (report_broken_pipe, "mizume_report_broken_pipe"),
        (report_file_limit, "mizume_report_file_limit"),
    ] {
        if enabled {
            writeln!(ir, "declare void @{handler}()").unwrap();
            writeln!(startup, "  call void @{handler}()").unwrap();
        }
    }
    if types.is_empty() && command_line.is_none() {
        writeln!(
            ir,
            "define i32 @main() {{\nentry:\n{load_hwcap}{startup}  %exit = call i32 @mizume.fn.{entry}()\n  ret i32 %exit\n}}\n"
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
    if types.contains(&Type::ByteView) || command_line.is_some_and(|cli| !cli.parsers.is_empty()) {
        ir.push_str("declare i64 @strlen(ptr)\n");
    }

    let argc = types.len() + 1;
    if let Some(cli) = command_line {
        byte_constant(ir, "mizume.cli.help", cli.help, true);
    }
    let choice = command_line.and_then(|cli| cli.choice);
    let selector = choice.map(|choice| emit_selector(ir, graph, choice));
    let Node::Function { params, .. } = &program.graph().nodes[&entry] else {
        unreachable!("validated executable entry");
    };
    let read_limits = ReadBudgets::from_graph(program.graph());
    writeln!(ir, "define i32 @main(i32 %argc, ptr %argv) {{\nentry:").unwrap();
    ir.push_str(load_hwcap);
    let shared = if let Some(total) = read_limits.limit(None).per_invocation {
        allocate_budget(ir, "shared_budget", true);
        initialize_budget(
            ir,
            "shared_budget",
            u64::MAX,
            Some(&total.to_string()),
            "null",
        );
        "%shared_budget"
    } else {
        "null"
    };
    if command_line.is_some() {
        let (option, values, count, default) = selector
            .map_or(("null", "null", 0, None), |(count, default)| {
                ("@mizume.cli.option", "@mizume.cli.values", count, default)
            });
        let default_code = default.unwrap_or_default();
        let has_default = i32::from(default.is_some());
        writeln!(
            ir,
            "  %mode = call i32 @mizume_cli_parse(i32 %argc, ptr %argv, i32 {}, ptr {option}, ptr {values}, i64 {count}, ptr @mizume.cli.help, i32 {default_code}, i32 {has_default})",
            types.len() - usize::from(choice.is_some()),
        ).unwrap();
        if matches!(choice, Some(CliChoice::Boolean { .. })) {
            ir.push_str("  %selection = icmp ne i32 %mode, 0\n");
        }
        let next = if types.is_empty() { "invoke" } else { "read_0" };
        writeln!(ir, "  br label %{next}").unwrap();
    } else {
        writeln!(
            ir,
            "  %argc_ok = icmp eq i32 %argc, {argc}\n  br i1 %argc_ok, label %read_0, label %invalid"
        ).unwrap();
    }
    let mut operands = Vec::new();
    let mut argv_index = 0;
    for (index, &ty) in types.iter().enumerate() {
        let llvm_ty = llvm_type(ty);
        let next = if index + 1 == types.len() {
            String::from("invoke")
        } else {
            format!("read_{}", index + 1)
        };
        writeln!(ir, "read_{index}:").unwrap();
        if choice.is_some_and(|choice| choice.parameter() == params[index]) {
            operands.push(if ty == Type::Bool {
                "i1 %selection".into()
            } else {
                "i32 %mode".into()
            });
            writeln!(ir, "  br label %{next}").unwrap();
            continue;
        }
        argv_index += 1;
        writeln!(
            ir,
            "  %slot_{index} = getelementptr ptr, ptr %argv, i64 {argv_index}\n  %text_{index} = load ptr, ptr %slot_{index}"
        ).unwrap();
        let selected = command_line.and_then(|cli| {
            cli.parsers
                .iter()
                .find(|parser| parser.parameter == params[index])
        });
        if let Some(selected) = selected {
            emit_argument_parser(ir, graph, selected, index, &next);
            operands.push(format!("{llvm_ty} %argument_{index}"));
            continue;
        }
        let parser = match ty {
            Type::I32 => "mizume_arg_i32",
            Type::Bool => "mizume_arg_bool",
            Type::Size
            | Type::F64
            | Type::ByteOutput
            | Type::Record(_)
            | Type::BorrowedRecord(_)
            | Type::Choice(_)
            | Type::Sum(_) => {
                unreachable!("entry parameter types were checked")
            }
            Type::ByteView => {
                emit_arg_view(ir, index);
                writeln!(ir, "  br label %{next}").unwrap();
                operands.push(format!("{llvm_ty} %arg_view_{index}"));
                continue;
            }
            Type::Path => {
                let budget = emit_budget(ir, index, params[index], &read_limits, shared);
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
    let deferred = program.transactional_output().map(|id| {
        params
            .iter()
            .position(|param| *param == id)
            .expect("the checked output is an entry parameter")
    });
    ir.push_str("invoke:\n");
    ir.push_str(&startup);
    if let Some(index) = deferred {
        let can_hold = !effects.writes_output(entry);
        let hold = u8::from(can_hold);
        writeln!(
            ir,
            "  call void @mizume_output_begin(ptr %text_{index}, i32 {hold})"
        )
        .unwrap();
    }
    writeln!(
        ir,
        "  %exit = call i32 @mizume.fn.{entry}({})",
        operands.join(", ")
    )
    .unwrap();
    if deferred.is_some() {
        ir.push_str("  call void @mizume_output_finish(i32 %exit)\n");
    }
    ir.push_str("  ret i32 %exit\ninvalid:\n");
    if command_line.is_some() {
        ir.push_str("  call void @mizume_cli_usage(ptr @mizume.cli.help, i32 1)\n");
    }
    writeln!(ir, "  ret i32 {USAGE_EXIT}\n}}").unwrap();
    if command_line.is_some() {
        ir.push_str("declare i32 @mizume_cli_parse(i32, ptr, i32, ptr, ptr, i64, ptr, i32, i32)\ndeclare void @mizume_cli_usage(ptr, i32)\n");
    }
    if deferred.is_some() {
        ir.push_str(
            "declare void @mizume_output_begin(ptr, i32)\ndeclare void @mizume_output_finish(i32)\n",
        );
    }
}

fn emit_selector(ir: &mut String, graph: &Graph, choice: &CliChoice) -> (usize, Option<i32>) {
    let (values, default) = match choice {
        CliChoice::Boolean {
            when_false,
            when_true,
            default,
            ..
        } => (
            vec![(when_false.as_str(), 0), (when_true.as_str(), 1)],
            default.map(i32::from),
        ),
        CliChoice::Variants {
            parameter,
            default_variant,
            ..
        } => {
            let Node::Parameter {
                ty: Type::Choice(kind),
                ..
            } = graph.nodes[parameter]
            else {
                unreachable!("checked CLI choice");
            };
            let values = graph
                .choice_variants(kind)
                .expect("checked CLI variants")
                .iter()
                .map(|&variant| {
                    let (_, name, code) =
                        graph.choice_variant(variant).expect("checked CLI variant");
                    (name, code)
                })
                .collect();
            let default = default_variant.map(|variant| {
                let (_, _, code) = graph.choice_variant(variant).expect("checked CLI default");
                code
            });
            (values, default)
        }
    };
    byte_constant(ir, "mizume.cli.option", choice.option(), true);
    for (index, (name, _)) in values.iter().enumerate() {
        byte_constant(ir, format_args!("mizume.cli.value.{index}"), name, true);
    }
    let count = values.len();
    writeln!(
        ir,
        "@mizume.cli.values = private constant [{count} x {{ ptr, i32 }}] ["
    )
    .unwrap();
    for (index, (_, code)) in values.into_iter().enumerate() {
        let separator = if index + 1 == count { "" } else { "," };
        writeln!(
            ir,
            "  {{ ptr, i32 }} {{ ptr @mizume.cli.value.{index}, i32 {code} }}{separator}"
        )
        .unwrap();
    }
    ir.push_str("]\n");
    (count, default)
}

fn emit_arg_view(ir: &mut String, index: usize) {
    let view = llvm_type(Type::ByteView);
    writeln!(ir,
        "  %length_{index} = call i64 @strlen(ptr %text_{index})\n  %view_{index} = insertvalue {view} poison, ptr %text_{index}, 0\n  %arg_view_{index} = insertvalue {view} %view_{index}, i64 %length_{index}, 1"
    ).unwrap();
}

fn emit_argument_parser(
    ir: &mut String,
    graph: &Graph,
    parser: &CliArgumentParser,
    index: usize,
    next: &str,
) {
    let Node::Function {
        returns: Type::Sum(sum),
        ..
    } = graph.nodes[&parser.function]
    else {
        unreachable!("checked argument parser");
    };
    let (position, _) = payload_position(graph, sum, parser.success);
    let result = llvm_type(Type::Sum(sum));
    let view = llvm_type(Type::ByteView);
    emit_arg_view(ir, index);
    writeln!(
        ir,
        r#"  %parsed_{index} = call {result} @mizume.fn.{}({view} %arg_view_{index})
  %parsed_kind_{index} = extractvalue {result} %parsed_{index}, 0
  %accepted_{index} = icmp eq i32 %parsed_kind_{index}, {}
  %argument_{index} = extractvalue {result} %parsed_{index}, {position}
  br i1 %accepted_{index}, label %{next}, label %invalid"#,
        parser.function, parser.success
    )
    .unwrap();
}

#[derive(Clone, Copy, Default)]
struct ReadLimits {
    per_read: Option<u32>,
    per_invocation: Option<u32>,
}

pub(crate) struct ReadBudgets(BTreeMap<Option<Id>, ReadLimits>);

impl ReadBudgets {
    pub(crate) fn from_graph(graph: &Graph) -> Self {
        let mut limits = BTreeMap::<Option<Id>, ReadLimits>::new();
        for node in graph.nodes.values() {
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
        Self(limits)
    }

    fn limit(&self, argument: Option<Id>) -> ReadLimits {
        self.0.get(&argument).copied().unwrap_or_default()
    }

    fn per_read(&self, argument: Id) -> u64 {
        [
            self.limit(Some(argument)).per_read,
            self.limit(None).per_read,
        ]
        .into_iter()
        .flatten()
        .min()
        .map_or(BYTE_LIMIT as u64, u64::from)
    }

    fn total(&self, argument: Option<Id>) -> u64 {
        self.limit(argument)
            .per_invocation
            .map_or(u64::MAX, u64::from)
    }

    pub(crate) fn maximum(
        &self,
        paths: impl Iterator<Item = Id>,
        condition: &FileReadLimit,
    ) -> u64 {
        let shared = self.total(None);
        let single = |path| self.per_read(path).min(self.total(Some(path)));
        // Any positive per-read budget allows repeated one-byte reads. A zero
        // budget is the only per-read cap that bounds the invocation total by itself.
        let cumulative = |path| {
            if self.per_read(path) == 0 {
                0
            } else {
                self.total(Some(path))
            }
        };
        let maximum = match (condition.scope, condition.parameter) {
            (ReadLimitScope::PerRead, Some(path)) => single(path),
            (ReadLimitScope::PerRead, None) => paths.map(single).max().unwrap_or(0),
            (ReadLimitScope::PerInvocation, Some(path)) => cumulative(path),
            (ReadLimitScope::PerInvocation, None) => {
                paths.map(cumulative).fold(0, u64::saturating_add)
            }
        };
        maximum.min(shared)
    }
}

fn emit_budget(
    ir: &mut String,
    index: usize,
    argument: Id,
    limits: &ReadBudgets,
    shared: &str,
) -> String {
    if !limits.0.contains_key(&Some(argument)) && !limits.0.contains_key(&None) {
        return "null".into();
    }
    let name = format!("budget_{index}");
    let total = limits
        .limit(Some(argument))
        .per_invocation
        .map(|total| total.to_string());
    allocate_budget(ir, &name, total.is_some());
    initialize_budget(
        ir,
        &name,
        limits.per_read(argument),
        total.as_deref(),
        shared,
    );
    format!("%{name}")
}

const BUDGET_TYPE: &str = "{ i64, ptr, ptr }";

pub(crate) fn allocate_budget(ir: &mut String, name: &str, has_total: bool) {
    writeln!(ir, "  %{name} = alloca {BUDGET_TYPE}").unwrap();
    if has_total {
        writeln!(ir, "  %{name}_remaining = alloca i64").unwrap();
    }
}

pub(crate) fn initialize_budget(
    ir: &mut String,
    name: &str,
    per_read: u64,
    total: Option<&str>,
    parent: &str,
) {
    let remaining = if let Some(total) = total {
        writeln!(ir, "  store i64 {total}, ptr %{name}_remaining").unwrap();
        format!("%{name}_remaining")
    } else {
        "null".into()
    };
    writeln!(
        ir,
        "  %{name}_counter = insertvalue {BUDGET_TYPE} {{ i64 {per_read}, ptr null, ptr null }}, ptr {remaining}, 1\n  %{name}_linked = insertvalue {BUDGET_TYPE} %{name}_counter, ptr {parent}, 2\n  store {BUDGET_TYPE} %{name}_linked, ptr %{name}"
    ).unwrap();
}

// argv supplies NUL-terminated strings. The loop advances only after a digit,
// and the accumulator is bounded before its next multiply.
const PARSE_I32: &str = r#"
define internal { i1, i32 } @mizume_arg_i32(ptr %text) {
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
@mizume_true = private unnamed_addr constant [5 x i8] c"true\00"
@mizume_false = private unnamed_addr constant [6 x i8] c"false\00"

define internal i1 @mizume_arg_matches(ptr %text, ptr %literal) {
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

define internal { i1, i1 } @mizume_arg_bool(ptr %text) {
entry:
  %is_true = call i1 @mizume_arg_matches(ptr %text, ptr @mizume_true)
  br i1 %is_true, label %true, label %check_false
true:
  ret { i1, i1 } { i1 true, i1 true }
check_false:
  %is_false = call i1 @mizume_arg_matches(ptr %text, ptr @mizume_false)
  %result = insertvalue { i1, i1 } { i1 false, i1 false }, i1 %is_false, 0
  ret { i1, i1 } %result
}
"#;
