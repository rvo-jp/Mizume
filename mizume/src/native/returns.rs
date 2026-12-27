//! Native return examples for public library functions, independent of the executable entry.
mod c_abi;
pub(super) mod history;
mod output;
mod sums;
pub(crate) use history::MAX_HISTORY_EXPORTS;

use super::{
    BackendArtifact, CheckRun, FunctionEvidence, LibraryOutput, StagedLibrary, archives,
    execute_native, generate, host::Host, incomplete_candidate, output_failure, stage_library,
};
use crate::{
    check::{
        CheckedGraph, dispatch::UnchangedDispatches, fixtures::native_witness_values_compatible,
    },
    diagnostic::{
        CandidateExecution, Diagnostic, Execution, FunctionResult, OutputCheck, ReturnBoundary,
    },
    effects::{Effect, EffectIndex},
    kernel::{Outcome, failure},
    model::{Binary64, Graph, Id, Input, Literal, Node, ReturnValue, Substitution, Type},
    model::{c_abi::c_export, same_function_slice},
    native::{
        c_codegen::emit_library_functions,
        lower::{llvm_type, scalar_literal},
    },
};
use serde::Serialize;
use std::{
    borrow::Cow,
    collections::BTreeMap,
    fmt::Write,
    fs,
    io::{self, Read},
    process::Stdio,
};

#[derive(Clone, Copy, Eq, PartialEq)]
pub(crate) struct Example<'a> {
    /// Observation identifier: the saved requirement ID or a per-run probe ID.
    pub requirement: Id,
    pub target: Id,
    pub inputs: &'a [Input],
    pub expected: &'a ReturnValue,
}

impl<'a> Example<'a> {
    /// A synthetic run uses the target as its observation identifier.
    pub(crate) fn probe(target: Id, inputs: &'a [Input], expected: &'a ReturnValue) -> Self {
        Self {
            requirement: target,
            target,
            inputs,
            expected,
        }
    }

    pub(crate) fn from_requirement(id: Id, node: &'a Node) -> Option<(Option<Substitution>, Self)> {
        let Node::Requirement {
            targets,
            expected_result: Some(expected),
            substitute,
            inputs,
            ..
        } = node
        else {
            return None;
        };
        let &[target] = targets.as_slice() else {
            return None;
        };
        Some((
            *substitute,
            Self {
                requirement: id,
                target,
                inputs,
                expected,
            },
        ))
    }
}

#[derive(Clone, Serialize)]
pub(crate) struct Check {
    pub requirement: Id,
    pub passed: bool,
    #[serde(flatten)]
    pub result: FunctionResult,
    #[serde(skip)]
    pub(super) coverage: Option<u64>,
    #[serde(skip)]
    pub(super) reusable: bool,
    #[serde(skip)]
    pub(crate) captured: output::Captured,
}

impl Check {
    pub(crate) fn reusable_observation(&self) -> bool {
        self.reusable && matches!(self.result.execution, Execution::Exited { code: 0 })
    }

    pub(super) fn diagnostic(&self) -> Option<Diagnostic> {
        (!self.passed).then(|| {
            let mut diagnostic = Diagnostic::new(
                "function_example_failed",
                self.requirement,
                "the native call did not return the required value",
            );
            diagnostic.function_result = Some(self.result.clone());
            diagnostic
        })
    }
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
enum Linkage {
    Direct,
    NativeTarget(Id),
    PublicLibrary,
}

struct Case<'a> {
    ty: Type,
    outputs: output::Expectations<'a>,
    captures: Vec<(usize, usize)>,
    first_example: Id,
}

type Cases<'a> = BTreeMap<(Id, Cow<'a, [Input]>), Case<'a>>;

struct Observation<'a> {
    value: ReturnValue,
    coverage: Option<u64>,
    outputs: output::Checks<'a>,
    captured: output::Captured,
}

fn emit_string(ir: &mut String, name: &str, bytes: &[u8]) {
    write!(
        ir,
        "@{name} = private constant [{} x i8] c\"",
        bytes.len() + 1
    )
    .unwrap();
    for byte in bytes {
        write!(ir, "\\{byte:02X}").unwrap();
    }
    ir.push_str("\\00\"\n");
}

fn print_scalar(ir: &mut String, ty: Type, index: usize, instrumented: bool) {
    let value = format!("%r{index}");
    let (value, argument_type) = scalar_output_operand(ir, ty, &value);
    let format = if argument_type == "i64" {
        "@fmt.size"
    } else {
        "@fmt"
    };
    if instrumented {
        writeln!(ir, "  %coverage{index} = load i64, ptr @mizume.coverage\n  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr {format}, {argument_type} {value}, i64 %coverage{index})").unwrap();
    } else {
        writeln!(
            ir,
            "  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr {format}, {argument_type} {value})"
        )
        .unwrap();
    }
}

fn scalar_output_operand<'a>(
    ir: &mut String,
    ty: Type,
    value: &'a str,
) -> (Cow<'a, str>, &'static str) {
    match ty {
        Type::Bool => {
            let widened = format!("{value}_i32");
            writeln!(ir, "  {widened} = zext i1 {value} to i32").unwrap();
            (Cow::Owned(widened), "i32")
        }
        Type::F64 => {
            let bits = format!("{value}_bits");
            writeln!(ir, "  {bits} = bitcast double {value} to i64").unwrap();
            (Cow::Owned(bits), "i64")
        }
        Type::Size | Type::I64 => (Cow::Borrowed(value), "i64"),
        _ => (Cow::Borrowed(value), "i32"),
    }
}

fn print_record(graph: &Graph, ir: &mut String, record: Id, index: usize, instrumented: bool) {
    ir.push_str("  call i32 @fputc(i32 114, ptr %report)\n");
    print_record_fields(graph, ir, record, &format!("%r{index}"));
    if instrumented {
        writeln!(ir, "  %coverage{index} = load i64, ptr @mizume.coverage\n  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr @fmt.output, i64 %coverage{index})").unwrap();
    }
}

fn print_record_fields(graph: &Graph, ir: &mut String, record: Id, value: &str) {
    let record_type = llvm_type(Type::Record(record));
    for (position, field) in graph
        .record_fields(record)
        .expect("record type was validated")
        .iter()
        .enumerate()
    {
        let Node::RecordField { ty, .. } = graph.nodes[field] else {
            unreachable!("record field was validated")
        };
        let field_value = format!("{value}_{position}");
        writeln!(
            ir,
            "  {field_value} = extractvalue {record_type} {value}, {position}"
        )
        .unwrap();
        print_value_fields(graph, ir, ty, &field_value);
    }
}

fn print_value_fields(graph: &Graph, ir: &mut String, ty: Type, value: &str) {
    match ty {
        Type::Record(record) => {
            print_record_fields(graph, ir, record, value);
            return;
        }
        Type::Sum(sum) => {
            writeln!(
                ir,
                "  call void @mizume.observe.sum.{sum}(ptr %report, {} {value})",
                llvm_type(ty)
            )
            .unwrap();
            return;
        }
        _ => {}
    }
    let (argument, argument_type) = scalar_output_operand(ir, ty, value);
    let format = if argument_type == "i64" {
        "@fmt.output"
    } else {
        "@fmt.field"
    };
    writeln!(
        ir,
        "  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr {format}, {argument_type} {argument})"
    )
    .unwrap();
}

pub(super) enum VerificationTarget<'a> {
    Examples(Option<&'a FunctionEvidence>),
    Trial(Option<&'a FunctionEvidence>),
    Library(&'a StagedLibrary),
}

pub(super) fn verify(
    graph: &Graph,
    groups: &BTreeMap<Option<Substitution>, Vec<Example<'_>>>,
    target: VerificationTarget<'_>,
) -> Outcome<(Vec<Check>, usize)> {
    if groups.is_empty() {
        return Ok((Vec::new(), 0));
    }
    let (previous, mode, library) = match target {
        VerificationTarget::Examples(previous) => (previous, CheckRun::Full, None),
        VerificationTarget::Trial(previous) => (previous, CheckRun::Candidate, None),
        VerificationTarget::Library(library) => (None, CheckRun::Full, Some(library)),
    };
    let mut checks = Vec::new();
    let mut reused = 0;
    let mut preserved_dispatches = None;
    for (&substitute, examples) in groups {
        let mut unchanged = BTreeMap::new();
        let mut pending = Vec::new();
        for &example in examples {
            let Example {
                requirement,
                target: function,
                inputs,
                ..
            } = example;
            let prior = previous
                .filter(|_| !matches!(graph.nodes.get(&function), Some(Node::CExport { .. })))
                .and_then(|evidence| {
                    let outcome = evidence.checks.get(&requirement)?;
                    if evidence.graph.nodes.get(&requirement) != graph.nodes.get(&requirement) {
                        return None;
                    }
                    let same = unchanged.entry(function).or_insert_with(|| {
                        same_function_slice(&evidence.graph, graph, function, substitute)
                    });
                    (*same
                        || substitute.is_none()
                            && preserved_dispatches
                                .get_or_insert_with(|| {
                                    UnchangedDispatches::between(&evidence.graph, graph)
                                })
                                .contains(function, inputs))
                    .then_some(outcome)
                });
            if let Some(result) = prior {
                checks.push(result.clone());
                reused += 1;
            } else {
                pending.push(example);
            }
        }
        if !pending.is_empty() {
            checks.extend(run_group_with_mode(
                graph, substitute, &pending, mode, None, library,
            )?);
        }
    }
    checks.sort_by_key(|check| check.requirement);
    Ok((checks, reused))
}

pub(crate) fn verified_output_checks(inputs: &[Input]) -> Vec<crate::diagnostic::OutputCheck> {
    output::expected(inputs)
        .map(|(argument, bytes)| crate::diagnostic::OutputCheck {
            argument,
            bytes: bytes.len(),
            first_difference: None,
        })
        .collect()
}

pub(crate) fn run_group(
    graph: &Graph,
    substitute: Option<Substitution>,
    examples: &[Example<'_>],
    library: Option<&StagedLibrary>,
) -> Outcome<Vec<Check>> {
    run_group_with_mode(graph, substitute, examples, CheckRun::Full, None, library)
}

pub(super) fn probe_group(graph: &Graph, examples: &[Example<'_>]) -> Outcome<Vec<Check>> {
    run_group_with_mode(graph, None, examples, CheckRun::Candidate, None, None)
}

/// Match the supplied partial contracts while returning the complete observed records.
pub(crate) fn observe_records(graph: &Graph, examples: &[Example<'_>]) -> Outcome<Vec<Check>> {
    run_group_with_mode(graph, None, examples, CheckRun::ObserveRecord, None, None)
}

pub(crate) fn observe_reference_records(
    graph: &Graph,
    examples: &[Example<'_>],
) -> Outcome<Vec<Check>> {
    run_group_with_mode(
        graph,
        None,
        examples,
        CheckRun::ObserveReference,
        None,
        None,
    )
}

pub(super) fn run_with_coverage(
    graph: &Graph,
    substitute: Option<Substitution>,
    examples: &[Example<'_>],
    probes: &BTreeMap<Id, u64>,
) -> Outcome<Vec<Check>> {
    run_group_with_mode(
        graph,
        substitute,
        examples,
        CheckRun::Candidate,
        Some(probes),
        None,
    )
}

pub(super) fn run_group_with_mode(
    graph: &Graph,
    substitute: Option<Substitution>,
    examples: &[Example<'_>],
    mode: CheckRun,
    probes: Option<&BTreeMap<Id, u64>>,
    library: Option<&StagedLibrary>,
) -> Outcome<Vec<Check>> {
    if examples.len() < 2 || !graph.has_native_imports() {
        return run_linked_batch(graph, substitute, examples, mode, probes, library, false);
    }
    let effects = EffectIndex::of(graph, false);
    let external = |id| effects.witness(id, Effect::ExternalCall).is_some();
    let replacement_external = substitute.is_some_and(|alias| external(alias.replacement));
    let mut batches = BTreeMap::<Linkage, (Vec<usize>, Vec<_>)>::new();
    for (position, &example) in examples.iter().enumerate() {
        let target = example.target;
        let linkage = if matches!(graph.nodes.get(&target), Some(Node::CExport { .. })) {
            Linkage::PublicLibrary
        } else if replacement_external || external(target) {
            Linkage::NativeTarget(target)
        } else {
            Linkage::Direct
        };
        let (positions, cases) = batches.entry(linkage).or_default();
        positions.push(position);
        cases.push(example);
    }
    let mut checks = Vec::with_capacity(examples.len());
    for (positions, cases) in batches.into_values() {
        let results = run_linked_batch(graph, substitute, &cases, mode, probes, library, false)?;
        checks.extend(positions.into_iter().zip(results));
    }
    checks.sort_unstable_by_key(|(position, _)| *position);
    Ok(checks.into_iter().map(|(_, check)| check).collect())
}

fn run_linked_batch(
    graph: &Graph,
    substitute: Option<Substitution>,
    examples: &[Example<'_>],
    mode: CheckRun,
    probes: Option<&BTreeMap<Id, u64>>,
    library: Option<&StagedLibrary>,
    history: bool,
) -> Outcome<Vec<Check>> {
    if let Some(example) = examples
        .iter()
        .find(|example| !native_witness_values_compatible(graph, example.inputs, example.expected))
    {
        return Err(failure(
            "invalid_function_example",
            example.requirement,
            "input records need every field, and expected return fields must match the declared types",
        ));
    }
    let capture_bytes = mode == CheckRun::CaptureLibrary;
    let mut cases = Cases::new();
    // Expected bytes are assertions about a call, so they cannot create new calls.
    for &Example {
        requirement,
        target,
        inputs,
        expected,
    } in examples
    {
        let case = cases
            .entry((target, output::arguments(inputs)))
            .or_insert_with(|| Case {
                ty: expected.ty(),
                first_example: requirement,
                outputs: Default::default(),
                captures: if capture_bytes {
                    output::capture_requests(inputs).collect()
                } else {
                    Vec::new()
                },
            });
        case.outputs.extend(output::expected(inputs));
    }
    let boundaries: BTreeMap<_, _> = cases
        .keys()
        .filter_map(|(id, _)| {
            let (symbol, function, signature) = c_export(graph.nodes.get(id)?)?;
            Some((*id, (symbol, function, signature)))
        })
        .collect();
    if probes.is_some() && !boundaries.is_empty() {
        return Err(incomplete_candidate(
            None,
            "internal traces do not instrument a separate C library",
            CandidateExecution::UnsupportedTrace,
        ));
    }
    let mut ir = String::new();
    let (imports, compares_views) = emit_library_functions(
        graph,
        cases
            .keys()
            .map(|(id, _)| *id)
            .filter(|id| !boundaries.contains_key(id))
            .collect(),
        substitute,
        &mut ir,
        probes,
        false,
        false,
    )?;
    let directory = tempfile::tempdir().map_err(output_failure)?;
    let path = directory.path().canonicalize().map_err(output_failure)?;
    let owned_library = (!boundaries.is_empty() && library.is_none())
        .then(|| {
            let filename = format!("mizume-test{}", Host::required()?.library_suffix());
            stage_library(
                &CheckedGraph::new(graph)?,
                &path,
                LibraryOutput::Shared(&filename),
            )
        })
        .transpose()?;
    let staged_library = if boundaries.is_empty() {
        None
    } else {
        library.or(owned_library.as_ref())
    };
    let has_external =
        !imports.is_empty() || staged_library.is_some_and(|library| library.has_external);
    if has_external
        && !matches!(
            mode,
            CheckRun::Full | CheckRun::ObserveReference | CheckRun::CaptureLibrary
        )
    {
        return Err(incomplete_candidate(
            None,
            "repair trials cannot evaluate external C effects",
            CandidateExecution::ExternalEffects,
        ));
    }
    if let Some(library) = staged_library {
        c_abi::loader(
            &mut ir,
            library.loadable_path(),
            boundaries.iter().map(|(&id, &(symbol, _, _))| (id, symbol)),
            Host::required()?.dlopen_flags(),
        );
    }
    let mut buffers = BTreeMap::new();
    let mut has_outputs = false;
    for ((_, inputs), case) in &cases {
        let initial = inputs.iter().filter_map(|input| match input {
            Input::Bytes(bytes) => Some(bytes.as_ref()),
            Input::Output { output } => {
                has_outputs = true;
                Some(output.initial.as_ref())
            }
            _ => None,
        });
        for bytes in initial.chain(case.outputs.iter().map(|&(_, bytes)| bytes)) {
            if bytes.is_empty() || buffers.contains_key(bytes) {
                continue;
            }
            let index = buffers.len();
            write!(
                ir,
                "@fixture.{index} = private unnamed_addr constant [{} x i8] ",
                bytes.len()
            )
            .unwrap();
            if bytes.iter().all(|byte| *byte == 0) {
                ir.push_str("zeroinitializer\n");
            } else {
                ir.push_str("c\"");
                for byte in bytes {
                    write!(ir, "\\{byte:02X}").unwrap();
                }
                ir.push_str("\"\n");
            }
            buffers.insert(bytes, index);
        }
    }
    let sum_types = sums::observed_types(graph, cases.values().map(|case| case.ty));
    let has_aggregates = cases
        .values()
        .any(|case| matches!(case.ty, Type::Record(_) | Type::Sum(_)));
    let multipart = has_outputs || has_aggregates;
    let cover = if probes.is_some() {
        ir.push_str("@mizume.coverage = internal global i64 0\n");
        " %llu"
    } else {
        ""
    };
    let (newline, newline_width) = if multipart { ("", 0) } else { (r"\0A", 1) };
    let format_width = 1 + cover.len() + newline_width;
    writeln!(
        ir,
        r#"@fmt = private constant [{} x i8] c"%d{cover}{newline}\00""#,
        2 + format_width
    )
    .unwrap();
    if cases
        .values()
        .any(|case| matches!(case.ty, Type::Size | Type::I64 | Type::F64))
    {
        writeln!(
            ir,
            r#"@fmt.size = private constant [{} x i8] c"%llu{cover}{newline}\00""#,
            4 + format_width
        )
        .unwrap();
    }
    if has_outputs {
        output::append_runtime(&mut ir, compares_views);
        if capture_bytes {
            output::capture_runtime(&mut ir);
        }
    }
    if has_aggregates {
        ir.push_str("@fmt.field = private constant [4 x i8] c\" %d\\00\"\n");
    }
    if multipart {
        ir.push_str("@fmt.output = private constant [6 x i8] c\" %llu\\00\"\n");
    }
    for sum in sum_types {
        sums::emit_writer(graph, &mut ir, sum);
    }
    let capture = path.join("result");
    emit_string(
        &mut ir,
        "mizume.test.report_path",
        capture.as_os_str().as_encoded_bytes(),
    );
    ir.push_str(
        r#"
@mizume.test.report_mode = private constant [3 x i8] c"wb\00"
declare ptr @fopen(ptr, ptr)
declare i32 @fclose(ptr)
declare i32 @fprintf(ptr, ptr, ...)
declare i32 @fputc(i32, ptr)
declare i64 @strtol(ptr, ptr, i32)
define internal i32 @mizume.test.case(i64 %case, ptr %report) {
entry:
  switch i64 %case, label %invalid [
"#,
    );
    for index in 0..cases.len() {
        writeln!(ir, "    i64 {index}, label %case{index}").unwrap();
    }
    ir.push_str("  ]\ninvalid:\n  ret i32 1\n");
    if has_outputs {
        ir.push_str(output::ALLOCATION_FAILURE);
    }
    for (index, ((function, inputs), case)) in cases.iter().enumerate() {
        writeln!(ir, "case{index}:").unwrap();
        let signature = boundaries.get(function).map(|&(_, _, signature)| signature);
        let call_target = if signature.is_some() {
            c_abi::lookup(&mut ir, index, *function)
        } else {
            format!("@mizume.fn.{function}")
        };
        if probes.is_some() {
            ir.push_str("  store i64 0, ptr @mizume.coverage\n");
        }
        let mut args = Vec::new();
        for (argument, input) in inputs.iter().enumerate() {
            let operand = match input {
                Input::I32(n) => format!("i32 {n}"),
                Input::I64 { i64 } => format!("i64 {i64}"),
                Input::Bool(b) => format!("i1 {b}"),
                Input::Choice(value) => format!(
                    "i32 {}",
                    graph.code_for_choice(*value).expect("checked choice input")
                ),
                Input::Size { size } => format!("i64 {size}"),
                Input::F64 { f64 } => format!(
                    "double {}",
                    scalar_literal(graph, Literal::F64 { f64: *f64 })
                ),
                Input::Record { record, fields } => record_operand(graph, *record, fields),
                Input::Sum(value) => sums::operand(graph, value),
                Input::Bytes(bytes) if bytes.is_empty() => {
                    "{ ptr, i64 } zeroinitializer".to_owned()
                }
                Input::Bytes(bytes) => format!(
                    "{{ ptr, i64 }} {{ ptr @fixture.{}, i64 {} }}",
                    buffers[bytes.as_ref()],
                    bytes.len()
                ),
                Input::Output { output } => {
                    output::setup(&mut ir, index, argument, output, &buffers)
                }
                Input::Path(_) => unreachable!("validated library example"),
            };
            args.push(operand);
        }
        if let Some(signature) = signature {
            c_abi::invoke(graph, &mut ir, index, &call_target, signature, &args);
        } else {
            writeln!(
                ir,
                "  %r{index} = call {} {call_target}({})",
                llvm_type(case.ty),
                args.join(", "),
            )
            .unwrap();
        }
        match case.ty {
            Type::Record(record) => print_record(graph, &mut ir, record, index, probes.is_some()),
            Type::Sum(_) => {
                ir.push_str("  call i32 @fputc(i32 115, ptr %report)\n");
                print_value_fields(graph, &mut ir, case.ty, &format!("%r{index}"));
                if probes.is_some() {
                    writeln!(ir, "  %coverage{index} = load i64, ptr @mizume.coverage\n  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr @fmt.output, i64 %coverage{index})").unwrap();
                }
            }
            _ => print_scalar(&mut ir, case.ty, index, probes.is_some()),
        }
        if has_outputs {
            output::observe(
                &mut ir,
                index,
                inputs,
                &case.outputs,
                &buffers,
                capture_bytes,
            );
        }
        if multipart {
            ir.push_str("  call i32 @fputc(i32 10, ptr %report)\n");
        }
        ir.push_str("  ret i32 0\n");
    }
    ir.push_str("}\n");
    let (pair_case, pair_runner) = if history {
        (" i32 3, label %pair", history::PAIR_RUNNER)
    } else {
        ("", "")
    };
    write!(
        ir,
        r#"
define i32 @main(i32 %argc, ptr %argv) {{
entry:
  %report = call ptr @fopen(ptr @mizume.test.report_path, ptr @mizume.test.report_mode)
  %opened = icmp ne ptr %report, null
  br i1 %opened, label %invoke, label %report_failed
invoke:
  %status = call i32 @mizume.test.run(i32 %argc, ptr %argv, ptr %report)
  %close = call i32 @fclose(ptr %report)
  %saved = icmp eq i32 %close, 0
  %result = select i1 %saved, i32 %status, i32 126
  ret i32 %result
report_failed:
  ret i32 126
}}
define internal i32 @mizume.test.run(i32 %argc, ptr %argv, ptr %report) {{
entry:
  switch i32 %argc, label %invalid [i32 1, label %batch i32 2, label %single{pair_case}]
invalid:
  ret i32 1
single:
  %slot = getelementptr ptr, ptr %argv, i64 1
  %arg = load ptr, ptr %slot
  %case = call i64 @strtol(ptr %arg, ptr null, i32 10)
  %status = call i32 @mizume.test.case(i64 %case, ptr %report)
  ret i32 %status
{pair_runner}batch:
  br label %loop
loop:
  %index = phi i64 [0, %batch], [%next, %advance]
  %done = icmp eq i64 %index, {}
  br i1 %done, label %finish, label %run
run:
  %observed = call i32 @mizume.test.case(i64 %index, ptr %report)
  %ok = icmp eq i32 %observed, 0
  br i1 %ok, label %advance, label %unavailable
advance:
  %next = add i64 %index, 1
  br label %loop
unavailable:
  ret i32 %observed
finish:
  ret i32 0
}}
"#,
        cases.len()
    )
    .unwrap();
    let mut reserved = vec![
        "main", "fopen", "fclose", "fprintf", "fputc", "malloc", "free", "_Exit", "strtol",
    ];
    if compares_views || has_outputs {
        reserved.extend(super::VIEW_COMPARISON_SYMBOLS);
    }
    reserved.extend(super::byte_memory_reservations(graph));
    if cases
        .keys()
        .any(|(_, inputs)| output::capture_requests(inputs).any(|(_, length)| length != 0))
    {
        // Clang can lower the driver's own allocation and copy to a fill or calloc.
        reserved.extend(super::VIEW_COPY_SYMBOLS);
        reserved.push("calloc");
    }
    if !boundaries.is_empty() {
        reserved.extend(["dlopen", "dlsym"]);
    }
    let libraries = archives::stage(graph, &imports, None, &path, &reserved)?;
    // LLVM can eliminate calls for the specific fixtures in this test binary.
    // Keep the target's native startup environment independent of those inputs.
    let symbols: Vec<_> = imports
        .iter()
        .flat_map(|id| graph.nodes[id].native_symbols())
        .collect();
    let binary = generate(
        ir,
        None,
        BackendArtifact::TestExecutable { imports: &symbols },
        &path,
        &libraries,
    )?;
    if history {
        history::run(graph, &binary, &path, &capture, &cases, examples)?;
        return Ok(Vec::new());
    }
    // Library functions have only local state and immutable inputs. A batch that
    // finishes within the normal per-case timeout meets every case's time limit.
    // Retry isolated cases if the batch times out or traps to identify the culprit.
    let mut batch = None;
    let success = Execution::Exited { code: 0 };
    if cases.len() > 1 && !has_external {
        let execution = execute_native(&binary, [], &path, Stdio::null())
            .map_err(|error| run_failure(None, error))?;
        if matches!(execution, Execution::Exited { code: 0 }) {
            let values = fs::read_to_string(&capture).map_err(output_failure)?;
            if values.lines().count() != cases.len() {
                return Err(failure(
                    "invalid_native_result",
                    None,
                    "expected one observation for each test case",
                ));
            }
            batch = Some(values);
        } else if mode == CheckRun::Candidate {
            let boundary = if boundaries.is_empty() {
                ReturnBoundary::Direct
            } else if cases.keys().all(|(id, _)| boundaries.contains_key(id)) {
                ReturnBoundary::CExport
            } else {
                ReturnBoundary::Mixed
            };
            return Err(incomplete_candidate(
                None,
                "candidate did not finish a batch of return examples",
                CandidateExecution::ReturnBatch {
                    boundary,
                    execution,
                },
            ));
        }
    }
    let mut values = batch.as_deref().map(str::lines);
    let mut results = BTreeMap::new();
    for (index, (key, case)) in cases.iter().enumerate() {
        let observation = match &mut values {
            Some(lines) => (
                Some(parse_result(
                    graph,
                    key.0,
                    case,
                    lines.next().expect("batch count validated"),
                    probes.is_some(),
                )?),
                success,
            ),
            None => {
                let run = || {
                    let isolated = has_external
                        .then(|| tempfile::tempdir_in(&path))
                        .transpose()
                        .map_err(output_failure)?;
                    let working_directory = isolated
                        .as_ref()
                        .map_or(path.as_path(), tempfile::TempDir::path);
                    let execution = execute_native(
                        &binary,
                        [index.to_string()],
                        working_directory,
                        Stdio::null(),
                    )
                    .map_err(|error| run_failure(key.0, error))?;
                    if mode == CheckRun::Candidate
                        && !matches!(execution, Execution::Exited { code: 0 })
                    {
                        let boundary = if boundaries.contains_key(&key.0) {
                            ReturnBoundary::CExport
                        } else {
                            ReturnBoundary::Direct
                        };
                        return Err(incomplete_candidate(
                            key.0,
                            "candidate did not return a result",
                            CandidateExecution::ReturnCase {
                                boundary,
                                requirement: case.first_example,
                                execution,
                            },
                        ));
                    }
                    let actual = if matches!(execution, Execution::Exited { code: 0 }) {
                        let text = if capture_bytes {
                            read_captured_output(&capture, graph, case, key.0)?
                        } else {
                            fs::read_to_string(&capture).map_err(output_failure)?
                        };
                        Some(parse_result(graph, key.0, case, &text, probes.is_some())?)
                    } else {
                        None
                    };
                    Ok((actual, execution))
                };
                let (first, execution) = run()?;
                if capture_bytes {
                    let (second, repeated) = run()?;
                    let (Some(first), Some(second)) = (&first, &second) else {
                        return Err(failure(
                            "incomplete_library_observation",
                            key.0,
                            format!(
                                "C example {} needs two successful executions, observed {execution:?} and {repeated:?}",
                                case.first_example
                            ),
                        ));
                    };
                    if first.value != second.value || first.captured != second.captured {
                        return Err(failure(
                            "unstable_library_observation",
                            key.0,
                            format!(
                                "C example {} returned different observations",
                                case.first_example
                            ),
                        ));
                    }
                }
                (first, execution)
            }
        };
        results.insert(key, observation);
    }
    Ok(examples
        .iter()
        .map(
            |&Example {
                 requirement,
                 target: function,
                 inputs,
                 expected,
             }| {
                let (returned, execution) = &results[&(function, output::arguments(inputs))];
                let (projected, outputs) = compare_observation(returned.as_ref(), inputs, expected);
                let passed = projected.as_ref() == Some(expected)
                    && outputs
                        .iter()
                        .all(|output| output.first_difference.is_none());
                let actual = if matches!(
                    mode,
                    CheckRun::ObserveRecord | CheckRun::ObserveReference | CheckRun::CaptureLibrary
                ) {
                    returned.as_ref().map(|value| value.value.clone())
                } else {
                    projected
                };
                Check {
                    requirement,
                    passed,
                    coverage: returned.as_ref().and_then(|observed| observed.coverage),
                    reusable: !has_external && !boundaries.contains_key(&function),
                    captured: returned
                        .as_ref()
                        .map(|value| value.captured.clone())
                        .unwrap_or_default(),
                    result: FunctionResult {
                        substitute,
                        function: boundaries
                            .get(&function)
                            .map_or(function, |(_, target, _)| *target),
                        c_export: boundaries.contains_key(&function).then_some(function),
                        expected: expected.clone(),
                        actual,
                        execution: *execution,
                        outputs,
                    },
                }
            },
        )
        .collect())
}

fn compare_observation(
    observed: Option<&Observation<'_>>,
    inputs: &[Input],
    expected: &ReturnValue,
) -> (Option<ReturnValue>, Vec<OutputCheck>) {
    let Some(observed) = observed else {
        return (None, Vec::new());
    };
    let actual = project_value(&observed.value, expected);
    let outputs = output::expected(inputs)
        .map(|item| observed.outputs[&item].clone())
        .collect();
    (Some(actual), outputs)
}

fn project_value(actual: &ReturnValue, expected: &ReturnValue) -> ReturnValue {
    match (actual, expected) {
        (
            ReturnValue::Record {
                record,
                fields: actual,
            },
            ReturnValue::Record { fields, .. },
        ) => ReturnValue::Record {
            record: *record,
            fields: fields
                .iter()
                .map(|(&field, value)| (field, project_value(&actual[&field], value)))
                .collect(),
        },
        (ReturnValue::Sum(actual), ReturnValue::Sum(expected))
            if actual.sum == expected.sum && actual.variant == expected.variant =>
        {
            let mut value = actual.clone();
            if let (Some(payload), Some(wanted)) = (&actual.payload, &expected.payload) {
                value.payload = Some(Box::new(project_value(payload, wanted)));
            }
            ReturnValue::Sum(value)
        }
        _ => actual.clone(),
    }
}

fn record_operand(graph: &Graph, record: Id, fields: &BTreeMap<Id, ReturnValue>) -> String {
    let ty = llvm_type(Type::Record(record));
    let declared = graph
        .record_fields(record)
        .expect("record input type was validated");
    if declared.is_empty() {
        return format!("{ty} zeroinitializer");
    }
    let members: Vec<_> = declared
        .iter()
        .map(|&field| {
            value_operand(
                graph,
                &graph
                    .record_field_value(fields, field)
                    .expect("checked record input"),
            )
        })
        .collect();
    format!("{ty} {{ {} }}", members.join(", "))
}

fn value_operand(graph: &Graph, value: &ReturnValue) -> String {
    match value {
        ReturnValue::Scalar(value) => format!(
            "{} {}",
            llvm_type(value.ty()),
            super::lower::scalar_literal(graph, *value)
        ),
        ReturnValue::Record { record, fields } => record_operand(graph, *record, fields),
        ReturnValue::Sum(value) => sums::operand(graph, value),
    }
}

fn parse_value_fields<'a>(
    graph: &Graph,
    ty: Type,
    fields: &mut impl Iterator<Item = &'a str>,
) -> Option<ReturnValue> {
    match ty {
        Type::Record(record) => parse_record(graph, record, fields),
        Type::Sum(sum) => sums::parse(graph, sum, fields),
        _ => Some(parse_scalar(graph, ty, fields.next()?)?.into()),
    }
}

fn parse_record<'a>(
    graph: &Graph,
    record: Id,
    fields: &mut impl Iterator<Item = &'a str>,
) -> Option<ReturnValue> {
    let mut values = BTreeMap::new();
    for &field in graph.record_fields(record)? {
        let Node::RecordField { ty, .. } = graph.nodes[&field] else {
            return None;
        };
        let value = parse_value_fields(graph, ty, fields)?;
        values.insert(field, value);
    }
    Some(ReturnValue::Record {
        record,
        fields: values,
    })
}

fn parse_result<'a>(
    graph: &Graph,
    function: Id,
    case: &Case<'a>,
    text: &str,
    instrumented: bool,
) -> Outcome<Observation<'a>> {
    let bad = || {
        failure(
            "invalid_native_result",
            function,
            "expected a typed observation from the test driver",
        )
    };
    let mut fields = text.split_whitespace();
    let first = fields.next().ok_or_else(bad)?;
    let value = match (case.ty, first) {
        (Type::Record(_), "r") | (Type::Sum(_), "s") => {
            parse_value_fields(graph, case.ty, &mut fields).ok_or_else(bad)?
        }
        (ty, first) => parse_scalar(graph, ty, first).ok_or_else(bad)?.into(),
    };
    let coverage = if instrumented {
        Some(
            fields
                .next()
                .and_then(|field| field.parse::<u64>().ok())
                .ok_or_else(bad)?,
        )
    } else {
        None
    };
    let outputs = output::parse(&case.outputs, &mut fields).ok_or_else(bad)?;
    let captured = output::parse_captured(&case.captures, &mut fields).ok_or_else(bad)?;
    if fields.next().is_some() {
        return Err(bad());
    }
    Ok(Observation {
        value,
        coverage,
        outputs,
        captured,
    })
}

fn max_observation_words(graph: &Graph, ty: Type) -> usize {
    match ty {
        Type::Record(record) => graph
            .record_fields(record)
            .expect("checked record")
            .iter()
            .map(|field| {
                let Node::RecordField { ty, .. } = graph.nodes[field] else {
                    unreachable!("checked field");
                };
                max_observation_words(graph, ty)
            })
            .sum(),
        Type::Sum(sum) => {
            1 + graph
                .sum_payloads(sum)
                .map(|(_, ty)| max_observation_words(graph, ty))
                .max()
                .unwrap_or(0)
        }
        _ => 1,
    }
}

fn read_captured_output(
    path: &std::path::Path,
    graph: &Graph,
    case: &Case<'_>,
    function: Id,
) -> Outcome<String> {
    // Two hex digits per byte, plus markers and one scalar per return field.
    let fields = max_observation_words(graph, case.ty);
    let scalars = 24 * (fields + 1) + 2 * case.captures.len();
    let expected = scalars
        + case
            .captures
            .iter()
            .map(|(_, bytes)| bytes * 2)
            .sum::<usize>();
    let mut text = String::new();
    fs::File::open(path)
        .map_err(output_failure)?
        .take((expected + 1) as u64)
        .read_to_string(&mut text)
        .map_err(output_failure)?;
    if text.len() > expected {
        return Err(failure(
            "invalid_native_result",
            function,
            "the external observation exceeded the expected fixture output size",
        ));
    }
    Ok(text)
}

fn parse_scalar(graph: &Graph, ty: Type, word: &str) -> Option<Literal> {
    match ty {
        Type::I32 => word.parse().ok().map(Literal::Integer),
        Type::Choice(choice) => graph
            .choice_for_code(choice, word.parse().ok()?)
            .map(Literal::Choice),
        Type::Bool => match word {
            "0" => Some(Literal::Boolean(false)),
            "1" => Some(Literal::Boolean(true)),
            _ => None,
        },
        Type::Size => word.parse().ok().map(|size| Literal::Size { size }),
        Type::I64 => word
            .parse::<u64>()
            .ok()
            .map(|value| Literal::I64 { i64: value as i64 }),
        Type::F64 => word.parse().ok().map(|bits| Literal::F64 {
            f64: Binary64::from_bits(bits),
        }),
        _ => None,
    }
}

fn run_failure(function: impl Into<Option<Id>>, error: io::Error) -> crate::kernel::Failure {
    failure("run_failed", function, error.to_string())
}
