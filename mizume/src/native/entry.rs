use super::lower::{byte_constant, emit_buffer_view, llvm_type, sums::emit_payload_check};
use crate::{
    check::Buildable,
    effects::{EffectIndex, ReadBudgets},
    model::{
        CliArgumentParser, CliChoice, Graph, Id, Node, OutputVerification, PublicationSource,
        ReturnedArtifact, Type, USAGE_EXIT,
    },
};
use std::{collections::BTreeMap, fmt::Write};

pub(super) fn emit(ir: &mut String, program: &Buildable<'_>, loads_arm_hwcap: bool) {
    let entry = program.entry();
    let entry_types = program.entry_types();
    let graph = program.graph();
    let interface = graph.entry_interface().expect("validated executable entry");
    let command_line = interface.command;
    let output = interface.output();
    let types: Vec<_> = entry_types
        .iter()
        .copied()
        .chain(output.map(|_| Type::Path))
        .collect();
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
    if types.iter().any(|ty| ty.signed_minimum().is_some()) {
        ir.push_str(PARSE_SIGNED);
    }
    if types.contains(&Type::I32) {
        ir.push_str(PARSE_I32);
    }
    if types.contains(&Type::I64) {
        ir.push_str(PARSE_I64);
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
    let params: Vec<_> = interface.params.iter().copied().chain(output).collect();
    let argv_positions: BTreeMap<_, _> = interface.positionals().zip(1..).collect();
    let read_limits = ReadBudgets::from_graph(program.graph());
    writeln!(ir, "define i32 @main(i32 %argc, ptr %argv) {{\nentry:").unwrap();
    ir.push_str(load_hwcap);
    let shared = if let Some(total) = read_limits.invocation_limit(None) {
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
        let argv_index = argv_positions[&params[index]];
        writeln!(
            ir,
            "  %slot_{index} = getelementptr ptr, ptr %argv, i64 {argv_index}\n  %text_{index} = load ptr, ptr %slot_{index}"
        ).unwrap();
        let selected = command_line.and_then(|cli| cli.parser(params[index]));
        if let Some(selected) = selected {
            emit_argument_parser(ir, graph, selected, index, &next);
            operands.push(format!("{llvm_ty} %argument_{index}"));
            continue;
        }
        let parser = match ty {
            Type::I32 => "mizume.arg.i32",
            Type::I64 => "mizume.arg.i64",
            Type::Bool => "mizume.arg.bool",
            Type::Size
            | Type::F64
            | Type::ByteOutput
            | Type::OwnedBytes
            | Type::ArtifactView
            | Type::ArtifactOutput
            | Type::FileView
            | Type::ArrayView(_)
            | Type::LineIndexView(_)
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
                if index < entry_types.len() {
                    operands.push(format!("{llvm_ty} %argument_{index}"));
                }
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
    let publication = program.transactional_output();
    let deferred = publication.map(|publication| &publication.paths);
    let returned_artifact = publication.and_then(|output| match output.source {
        PublicationSource::Returned => Some((
            output,
            graph
                .returned_artifact(entry)
                .expect("checked owned artifact return"),
        )),
        _ => None,
    });
    let streamed_candidate =
        publication.is_some_and(|output| matches!(output.source, PublicationSource::Streamed));
    let staged_verifier = publication
        .filter(|output| output.source != PublicationSource::Returned)
        .and_then(|output| {
            let verify = output.paths.verify_candidate.as_ref()?;
            Some((verify, verify.candidate_type(graph, output.source)))
        });
    let path_index = |id| {
        params
            .iter()
            .position(|param| *param == id)
            .expect("checked publication paths are entry parameters")
    };
    ir.push_str("invoke:\n");
    ir.push_str(&startup);
    if let Some(publication) = deferred {
        let protected_count = publication.protect_inputs.len();
        let tracked_capacity = if publication.protect_completed_input_reads {
            entry_types.iter().filter(|&&ty| ty == Type::Path).count()
        } else {
            0
        };
        let capacity = protected_count.max(tracked_capacity);
        let protected_inputs = if capacity == 0 {
            "null"
        } else {
            writeln!(ir, "  %protected_output_inputs = alloca [{capacity} x ptr]").unwrap();
            for (slot, &input) in publication.protect_inputs.iter().enumerate() {
                let index = path_index(input);
                writeln!(ir, "  %protected_output_path_{slot} = getelementptr ptr, ptr %protected_output_inputs, i64 {slot}\n  store ptr %text_{index}, ptr %protected_output_path_{slot}").unwrap();
            }
            "%protected_output_inputs"
        };
        let index = path_index(publication.destination);
        let can_hold = returned_artifact.is_some() || !effects.writes_output(entry);
        let hold = u8::from(can_hold);
        let named_protection =
            u8::from(publication.verify_candidate.is_some() || publication.stdout_on_dash);
        let streamed_candidate = u8::from(streamed_candidate);
        let stdout_on_dash = u8::from(publication.stdout_on_dash);
        writeln!(
            ir,
            "  call void @mizume_output_begin(ptr %text_{index}, i32 {hold}, ptr {protected_inputs}, i64 {protected_count}, i32 {named_protection}, i64 {tracked_capacity}, i32 {streamed_candidate}, i32 {stdout_on_dash})"
        )
        .unwrap();
    }
    let success = publication.and_then(|publication| publication.success.as_ref());
    let arguments = operands.join(", ");
    let evidence = if let Some((out, artifact)) = returned_artifact {
        let index = path_index(out.paths.destination);
        emit_returned_artifact(
            ir,
            program,
            artifact,
            index,
            out.paths.verify_candidate.as_ref(),
            &operands,
            path_index,
        );
        None
    } else if let Some(success) = success {
        let outcome = llvm_type(Type::Sum(success.sum));
        writeln!(
            ir,
            "  %completion = call {outcome} @mizume.fn.{entry}({arguments})"
        )
        .unwrap();
        let may_publish = emit_payload_check(
            graph,
            ir,
            success.sum,
            success.variant,
            "%completion",
            "entry_evidence",
        );
        writeln!(ir, "  %exit = select i1 {may_publish}, i32 0, i32 65").unwrap();
        Some(format!("{} %entry_evidence", llvm_type(success.evidence)))
    } else {
        writeln!(ir, "  %exit = call i32 @mizume.fn.{entry}({arguments})").unwrap();
        None
    };
    let mut status = "%exit";
    if let Some(publication) = deferred {
        if let Some((verify, candidate_type)) = staged_verifier {
            emit_publication_verification(
                ir,
                verify,
                candidate_type,
                &operands,
                evidence.as_deref(),
                path_index,
                path_index(publication.destination),
                streamed_candidate.then(|| (read_limits.candidate_per_read_limit(), shared)),
            );
            status = "%verified_status";
        }
        let regular = u8::from(publication.regular_destination);
        writeln!(
            ir,
            "  call void @mizume_output_finish(i32 {status}, i32 {regular})"
        )
        .unwrap();
    }
    writeln!(ir, "  ret i32 {status}\ninvalid:").unwrap();
    if command_line.is_some() {
        ir.push_str("  call void @mizume_cli_usage(ptr @mizume.cli.help, i32 1)\n");
    }
    writeln!(ir, "  ret i32 {USAGE_EXIT}\n}}").unwrap();
    if command_line.is_some() {
        ir.push_str("declare i32 @mizume_cli_parse(i32, ptr, i32, ptr, ptr, i64, ptr, i32, i32)\ndeclare void @mizume_cli_usage(ptr, i32)\n");
    }
    if deferred.is_some() {
        ir.push_str(
            "declare void @mizume_output_begin(ptr, i32, ptr, i64, i32, i64, i32, i32)\ndeclare void @mizume_output_finish(i32, i32)\n",
        );
    }
    if let Some((_, candidate_type)) = staged_verifier {
        match candidate_type {
            Type::ArtifactView => {
                ir.push_str("declare i32 @mizume_output_view(ptr, ptr, ptr, i64, ptr)\n")
            }
            _ => ir.push_str("declare ptr @mizume_output_candidate(ptr, ptr, i64, ptr)\n"),
        }
    }
}

fn emit_returned_artifact(
    ir: &mut String,
    program: &Buildable<'_>,
    artifact: ReturnedArtifact,
    destination_index: usize,
    verification: Option<&OutputVerification>,
    operands: &[String],
    argument_index: impl Fn(Id) -> usize,
) {
    let entry = program.entry();
    let arguments = operands.join(", ");
    let accepted = match artifact {
        ReturnedArtifact::Bytes => {
            writeln!(ir, "  %artifact = call ptr @mizume.fn.{entry}({arguments})").unwrap();
            "true".to_owned()
        }
        ReturnedArtifact::Outcome { sum, success } => {
            writeln!(
                ir,
                "  %artifact_outcome = call {} @mizume.fn.{entry}({arguments})",
                llvm_type(Type::Sum(sum))
            )
            .unwrap();
            emit_payload_check(
                program.graph(),
                ir,
                sum,
                success,
                "%artifact_outcome",
                "artifact",
            )
        }
    };
    writeln!(
        ir,
        "  br i1 {accepted}, label %verify_artifact, label %artifact_refused\nverify_artifact:"
    )
    .unwrap();
    if let Some(verification) = verification {
        emit_buffer_view(ir, "%artifact", "%artifact_view");
        let mut verify_args = vec![format!("{} %artifact_view", llvm_type(Type::ByteView))];
        verify_args.extend(
            verification
                .arguments
                .iter()
                .map(|&id| operands[argument_index(id)].clone()),
        );
        writeln!(
            ir,
            r#"  %artifact_accepted = call i1 @mizume.fn.{}({})
  %artifact_status = select i1 %artifact_accepted, i32 0, i32 65
  br i1 %artifact_accepted, label %stage_artifact, label %drop_artifact
stage_artifact:"#,
            verification.function,
            verify_args.join(", ")
        )
        .unwrap();
    } else {
        ir.push_str("  %artifact_status = add i32 0, 0\n");
    }
    writeln!(ir, "  call void @mizume_bytes_save(ptr %artifact, ptr %text_{destination_index})\n  br label %drop_artifact\ndrop_artifact:\n  call void @mizume_bytes_drop(ptr %artifact)\n  br label %artifact_done\nartifact_refused:\n  br label %artifact_done\nartifact_done:\n  %exit = phi i32 [ %artifact_status, %drop_artifact ], [ 65, %artifact_refused ]").unwrap();
}

fn emit_publication_verification(
    ir: &mut String,
    verification: &OutputVerification,
    candidate_type: Type,
    operands: &[String],
    evidence: Option<&str>,
    argument_index: impl Fn(Id) -> usize,
    destination_index: usize,
    candidate_limit: Option<(u64, &str)>,
) {
    let ty = llvm_type(candidate_type);
    let mut args = vec![format!("{ty} %candidate_ref")];
    args.extend(evidence.map(str::to_owned));
    args.extend(
        verification
            .arguments
            .iter()
            .map(|&id| operands[argument_index(id)].clone()),
    );
    ir.push_str(
        "  %entry_status = trunc i32 %exit to i8\n  %entry_ok = icmp eq i8 %entry_status, 0\n  br i1 %entry_ok, label %verify_output, label %finish_output\nverify_output:\n",
    );
    if candidate_type == Type::ArtifactView {
        let (limit, shared) =
            candidate_limit.expect("an artifact view borrows a streamed candidate");
        allocate_budget(ir, "candidate_budget", true);
        writeln!(ir, "  %candidate_size = alloca i64\n  %candidate_fd = call i32 @mizume_output_view(ptr %candidate_size, ptr %candidate_budget, ptr %candidate_budget_remaining, i64 {limit}, ptr {shared})\n  %candidate_length = load i64, ptr %candidate_size\n  %candidate_loaded = insertvalue {ty} poison, i32 %candidate_fd, 0\n  %candidate_sized = insertvalue {ty} %candidate_loaded, i64 %candidate_length, 1\n  %candidate_budgeted = insertvalue {ty} %candidate_sized, ptr %candidate_budget, 2\n  %candidate_ref = insertvalue {ty} %candidate_budgeted, i64 0, 3").unwrap();
    } else {
        if let Some((limit, shared)) = candidate_limit {
            allocate_budget(ir, "candidate_budget", true);
            writeln!(ir, "  %candidate = call ptr @mizume_output_candidate(ptr %candidate_budget, ptr %candidate_budget_remaining, i64 {limit}, ptr {shared})").unwrap();
        } else {
            ir.push_str("  %candidate = call ptr @mizume_output_candidate(ptr null, ptr null, i64 0, ptr null)\n");
            writeln!(
                ir,
                "  %candidate_budget = extractvalue {ty} %argument_{destination_index}, 1"
            )
            .unwrap();
        }
        writeln!(ir, "  %candidate_name = insertvalue {ty} poison, ptr %candidate, 0\n  %candidate_ref = insertvalue {ty} %candidate_name, ptr %candidate_budget, 1").unwrap();
    }
    writeln!(ir,
        "  %accepted = call i1 @mizume.fn.{}({})\n  %candidate_status = select i1 %accepted, i32 0, i32 65\n  br label %finish_output\nfinish_output:\n  %verified_status = phi i32 [ %exit, %invoke ], [ %candidate_status, %verify_output ]",
        verification.function, args.join(", ")
    ).unwrap();
}

fn emit_selector(ir: &mut String, graph: &Graph, choice: &CliChoice) -> (usize, Option<i32>) {
    let (values, default) = choice.values(graph);
    byte_constant(ir, "mizume.cli.option", choice.option(), true);
    for (index, value) in values.iter().enumerate() {
        byte_constant(
            ir,
            format_args!("mizume.cli.value.{index}"),
            value.label,
            true,
        );
    }
    let count = values.len();
    writeln!(
        ir,
        "@mizume.cli.values = private constant [{count} x {{ ptr, i32 }}] ["
    )
    .unwrap();
    for (index, value) in values.into_iter().enumerate() {
        let separator = if index + 1 == count { "" } else { "," };
        writeln!(
            ir,
            "  {{ ptr, i32 }} {{ ptr @mizume.cli.value.{index}, i32 {} }}{separator}",
            value.code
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
    let result = llvm_type(Type::Sum(sum));
    let view = llvm_type(Type::ByteView);
    let parsed = format!("parsed_{index}");
    emit_arg_view(ir, index);
    writeln!(
        ir,
        "  %{parsed} = call {result} @mizume.fn.{}({view} %arg_view_{index})",
        parser.function
    )
    .unwrap();
    let accepted = emit_payload_check(
        graph,
        ir,
        sum,
        parser.success,
        &format!("%{parsed}"),
        &format!("argument_{index}"),
    );
    writeln!(ir, "  br i1 {accepted}, label %{next}, label %invalid").unwrap();
}

fn emit_budget(
    ir: &mut String,
    index: usize,
    argument: Id,
    limits: &ReadBudgets,
    shared: &str,
) -> String {
    let Some((per_read, per_invocation)) = limits.for_path(argument) else {
        return "null".into();
    };
    let name = format!("budget_{index}");
    let total = per_invocation.map(|limit| limit.to_string());
    allocate_budget(ir, &name, total.is_some());
    initialize_budget(ir, &name, per_read, total.as_deref(), shared);
    format!("%{name}")
}

const BUDGET_TYPE: &str = "{ i64, ptr, ptr }";

pub(super) fn allocate_budget(ir: &mut String, name: &str, has_total: bool) {
    writeln!(ir, "  %{name} = alloca {BUDGET_TYPE}").unwrap();
    if has_total {
        writeln!(ir, "  %{name}_remaining = alloca i64").unwrap();
    }
}

pub(super) fn initialize_budget(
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
const PARSE_SIGNED: &str = r#"
define internal { i1, i64 } @mizume.arg.signed(ptr %text, i64 %positive_limit, i64 %negative_limit) {
entry:
  %first = load i8, ptr %text
  %negative = icmp eq i8 %first, 45
  %positive = icmp eq i8 %first, 43
  %has_sign = or i1 %negative, %positive
  %skip = zext i1 %has_sign to i64
  %start = getelementptr i8, ptr %text, i64 %skip
  %first_digit = load i8, ptr %start
  %empty = icmp eq i8 %first_digit, 0
  %limit = select i1 %negative, i64 %negative_limit, i64 %positive_limit
  %last_prefix = udiv i64 %limit, 10
  %last_digit = urem i64 %limit, 10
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
  %short_prefix = icmp ult i64 %total, %last_prefix
  %final_prefix = icmp eq i64 %total, %last_prefix
  %digit_fits = icmp ule i64 %wide_digit, %last_digit
  %fits_last = and i1 %final_prefix, %digit_fits
  %in_range = or i1 %short_prefix, %fits_last
  %valid = and i1 %is_digit, %in_range
  br i1 %valid, label %advance, label %invalid
advance:
  %shifted = mul i64 %total, 10
  %sum = add i64 %shifted, %wide_digit
  %next = getelementptr i8, ptr %position, i64 1
  br label %scan
finish:
  %negated = sub i64 0, %total
  %number = select i1 %negative, i64 %negated, i64 %total
  %result = insertvalue { i1, i64 } { i1 true, i64 0 }, i64 %number, 1
  ret { i1, i64 } %result
invalid:
  ret { i1, i64 } { i1 false, i64 0 }
}
"#;

const PARSE_I32: &str = r#"
define internal { i1, i32 } @mizume.arg.i32(ptr %text) {
  %wide = call { i1, i64 } @mizume.arg.signed(ptr %text, i64 2147483647, i64 2147483648)
  %valid = extractvalue { i1, i64 } %wide, 0
  %number = extractvalue { i1, i64 } %wide, 1
  %value = trunc i64 %number to i32
  %status = insertvalue { i1, i32 } poison, i1 %valid, 0
  %result = insertvalue { i1, i32 } %status, i32 %value, 1
  ret { i1, i32 } %result
}
"#;

const PARSE_I64: &str = r#"
define internal { i1, i64 } @mizume.arg.i64(ptr %text) {
  %result = call { i1, i64 } @mizume.arg.signed(ptr %text, i64 9223372036854775807, i64 9223372036854775808)
  ret { i1, i64 } %result
}
"#;

const PARSE_BOOL: &str = r#"
@mizume.arg.true = private unnamed_addr constant [5 x i8] c"true\00"
@mizume.arg.false = private unnamed_addr constant [6 x i8] c"false\00"

define internal i1 @mizume.arg.matches(ptr %text, ptr %literal) {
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

define internal { i1, i1 } @mizume.arg.bool(ptr %text) {
entry:
  %is_true = call i1 @mizume.arg.matches(ptr %text, ptr @mizume.arg.true)
  br i1 %is_true, label %true, label %check_false
true:
  ret { i1, i1 } { i1 true, i1 true }
check_false:
  %is_false = call i1 @mizume.arg.matches(ptr %text, ptr @mizume.arg.false)
  %result = insertvalue { i1, i1 } { i1 false, i1 false }, i1 %is_false, 0
  ret { i1, i1 } %result
}
"#;
