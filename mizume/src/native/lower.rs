mod file_folds;
mod sha256;
pub(super) mod sums;
mod view_bounds;
mod view_fold;
mod view_scan;
use file_folds::{
    LineContext, emit_file_fold, emit_fold_schedules, fold_state_type, validation_layout,
};

use super::{FoldPlan, entry, fold_lookup, fold_parallel};
use crate::{
    check::Buildable,
    effects::fold_path_decision,
    model::{
        CAbiType, CArgument, CLengthEncoding, CResourceBorrow, CSignatureRef, FieldValue,
        FileInputRange, FileValidation, Graph, Id, JsonField, LineCounts, Literal, Node, Operator,
        RelativeFileRead, Type, WordFormat,
    },
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt::{Arguments, Write},
};

// This callback code crosses the private line runner ABI and is normalized to 65.
const LINE_REJECTED: i32 = -1;
const LINE_DATA_ERROR: i32 = 65;
// The bytes_limit result of mizume_file_bytes in file_runtime.c.
const FILE_BYTES_LIMIT_EXCEEDED: i32 = 3;

const VIEW_COMPARISONS: &str = r#"
declare i32 @memcmp(ptr, ptr, i64)
define internal i1 @mizume.view_equal({ ptr, i64 } %left, { ptr, i64 } %right) {
entry:
  %length = extractvalue { ptr, i64 } %left, 1
  %other_length = extractvalue { ptr, i64 } %right, 1
  %same_length = icmp eq i64 %length, %other_length
  br i1 %same_length, label %compare, label %different
compare:
  %same_bytes = call i1 @mizume.view_equal_range({ ptr, i64 } %left, { ptr, i64 } %right, i64 0, i64 0, i64 %length)
  ret i1 %same_bytes
different:
  ret i1 false
}

define internal i1 @mizume.view_equal_range({ ptr, i64 } %left, { ptr, i64 } %right, i64 %left_offset, i64 %right_offset, i64 %length) {
entry:
  %left_size = extractvalue { ptr, i64 } %left, 1
  %right_size = extractvalue { ptr, i64 } %right, 1
  %left_start_valid = icmp ule i64 %left_offset, %left_size
  %right_start_valid = icmp ule i64 %right_offset, %right_size
  %left_remaining = sub i64 %left_size, %left_offset
  %right_remaining = sub i64 %right_size, %right_offset
  %left_range_valid = icmp ule i64 %length, %left_remaining
  %right_range_valid = icmp ule i64 %length, %right_remaining
  %left_valid = and i1 %left_start_valid, %left_range_valid
  %right_valid = and i1 %right_start_valid, %right_range_valid
  %valid = and i1 %left_valid, %right_valid
  br i1 %valid, label %check_empty, label %different
check_empty:
  %empty = icmp eq i64 %length, 0
  br i1 %empty, label %equal, label %compare
compare:
  %left_address = extractvalue { ptr, i64 } %left, 0
  %right_address = extractvalue { ptr, i64 } %right, 0
  %a = getelementptr i8, ptr %left_address, i64 %left_offset
  %b = getelementptr i8, ptr %right_address, i64 %right_offset
  %difference = call i32 @memcmp(ptr %a, ptr %b, i64 %length)
  %same_bytes = icmp eq i32 %difference, 0
  ret i1 %same_bytes
equal:
  ret i1 true
different:
  ret i1 false
}

define internal i32 @mizume.view_compare({ ptr, i64 } %left, { ptr, i64 } %right) {
entry:
  %left_size = extractvalue { ptr, i64 } %left, 1
  %right_size = extractvalue { ptr, i64 } %right, 1
  %shorter = icmp ult i64 %left_size, %right_size
  %length = select i1 %shorter, i64 %left_size, i64 %right_size
  %nonempty = icmp ne i64 %length, 0
  br i1 %nonempty, label %compare, label %compare_sizes
compare:
  %a = extractvalue { ptr, i64 } %left, 0
  %b = extractvalue { ptr, i64 } %right, 0
  %difference = call i32 @memcmp(ptr %a, ptr %b, i64 %length)
  %same_prefix = icmp eq i32 %difference, 0
  br i1 %same_prefix, label %compare_sizes, label %by_byte
by_byte:
  %before = icmp slt i32 %difference, 0
  %by_content = select i1 %before, i32 -1, i32 1
  ret i32 %by_content
compare_sizes:
  %same_size = icmp eq i64 %left_size, %right_size
  %unequal_size = select i1 %shorter, i32 -1, i32 1
  %by_size = select i1 %same_size, i32 0, i32 %unequal_size
  ret i32 %by_size
}
"#;

pub(super) fn llvm(
    program: &Buildable<'_>,
    folds: Option<&FoldPlan>,
    crc32: Option<&crate::native::crc32::Plan>,
    crc32_builtin: Option<&crate::native::crc32::BuiltinPlan>,
    sha256: Option<&crate::native::sha256::Plan>,
    loads_arm_hwcap: bool,
) -> (String, bool) {
    let graph = program.graph();
    let mut module = String::new();
    declare_imports(graph, program.imports().iter().copied(), &mut module);
    if crc32.is_some() {
        module.push_str("declare dso_local i64 @crc32_z(i64, ptr, i64)\n");
    }
    if let Some(plan) = crc32_builtin {
        view_fold::emit_crc32_helper(plan.implementation, &mut module);
    }
    if loads_arm_hwcap {
        module.push_str(ARM_HWCAP);
    }
    let lookups = folds.and_then(|plans| plans.lookup.as_ref());
    let parallel = folds.and_then(|plans| plans.parallel.as_ref());
    let compares_views = functions(
        graph,
        program.nodes(),
        program.nodes(),
        &mut module,
        None,
        FunctionLowering {
            folds: FileFoldCode {
                buffer_cap: program.fold_buffer_cap(),
                parallel,
                deferred_output: program.transactional_output().is_some(),
                crc32: crc32.map(|plan| &plan.folds),
                crc32_builtin: crc32_builtin.map(|plan| &plan.folds),
            },
            lookups,
            sha256,
        },
    );
    // The native entry may extract payloads from program-defined aggregate types.
    entry::emit(&mut module, program, loads_arm_hwcap);
    if let Some(plan) = lookups {
        let fields = BTreeMap::new();
        for (function, node) in &plan.graph.nodes {
            if !matches!(node, Node::Function { .. }) {
                continue;
            }
            Function::emit(
                &plan.graph,
                &fields,
                None,
                FileFoldCode::default(),
                node,
                format_args!("mizume.fold.lookup.{function}"),
                &mut module,
            );
        }
    }
    (module, compares_views)
}

pub(super) fn uses_byte_storage(graph: &Graph, node: &Node) -> bool {
    matches!(
        node,
        Node::ByteBuffer { .. }
            | Node::WithBytes { .. }
            | Node::WithFileBytes { .. }
            | Node::Function {
                returns: Type::OwnedBytes,
                ..
            }
            | Node::SumVariant {
                payload: Some(Type::OwnedBytes),
                ..
            }
    ) || matches!(node, Node::MatchSum { sum, .. } if graph.owned_bytes_variant(*sum).is_some())
}

// GNU/Linux arm64 reports available instructions in the AT_HWCAP (16) entry.
const ARM_HWCAP: &str = r#"@mizume.arm64.hwcap = internal global i64 0
declare dso_local i64 @getauxval(i64)
define internal void @mizume.arm64.load_hwcap() {
entry:
  %features = call i64 @getauxval(i64 16)
  store i64 %features, ptr @mizume.arm64.hwcap
  ret void
}
"#;

pub(crate) fn byte_constant(
    module: &mut String,
    symbol: impl std::fmt::Display,
    bytes: impl AsRef<[u8]>,
    terminated: bool,
) {
    let bytes = bytes.as_ref();
    let length = bytes.len() + usize::from(terminated);
    write!(
        module,
        "@{symbol} = private unnamed_addr constant [{length} x i8] c\""
    )
    .unwrap();
    for byte in bytes.iter().copied().chain(terminated.then_some(0)) {
        write!(module, "\\{byte:02X}").unwrap();
    }
    module.push_str("\"\n");
}

fn record_field(graph: &Graph, field: Id) -> (&str, Type) {
    let Node::RecordField { name, ty, .. } = &graph.nodes[&field] else {
        unreachable!("validated record field");
    };
    (name, *ty)
}

fn emit_choice_writer(graph: &Graph, choice: Id, ir: &mut String) {
    let variants = graph.choice_variants(choice).expect("checked choice type");
    let mut cases = String::new();
    let mut bodies = String::new();
    for &variant in variants {
        let (_, name, code) = graph
            .choice_variant(variant)
            .expect("checked choice variant");
        let json = serde_json::to_string(name).expect("a UTF-8 string serializes");
        let label = format!("mizume.choice.name.{variant}");
        byte_constant(ir, &label, &json, false);
        writeln!(cases, "    i32 {code}, label %variant_{variant}").unwrap();
        writeln!(bodies, "variant_{variant}:\n  call void @mizume_bytes_append_text(ptr %buffer, ptr @{label}, i64 {})\n  ret void", json.len()).unwrap();
    }
    writeln!(ir, "define internal void @mizume.append.choice.{choice}(ptr %buffer, i32 %value) {{\nentry:\n  switch i32 %value, label %invalid [\n{cases}  ]\n{bodies}invalid:\n  unreachable\n}}").unwrap();
}

pub(crate) fn functions<'a>(
    graph: &'a Graph,
    nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    type_nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    module: &mut String,
    probes: Option<&'a BTreeMap<Id, u64>>,
    lowering: FunctionLowering<'_>,
) -> bool {
    let FunctionLowering {
        folds: fold_code,
        lookups,
        sha256: sha256_plan,
    } = lowering;
    module.push_str(concat!(
        "declare i32 @llvm.fshl.i32(i32, i32, i32)\n",
        "declare i64 @llvm.umax.i64(i64, i64)\n",
        "declare i16 @llvm.bswap.i16(i16)\n",
        "declare i32 @llvm.bswap.i32(i32)\n",
        "declare void @llvm.memmove.p0.p0.i64(ptr, ptr, i64, i1 immarg)\n",
    ));
    let fields = emit_owned_types(graph, type_nodes, module);
    let mut uses_arrays = false;
    let mut checks_array_bounds = false;
    let mut uses_buffers = false;
    let mut uses_checked_save = false;
    let mut compares_views = false;
    let mut searches_views = false;
    let mut uses_folds = false;
    let mut uses_transform = false;
    let mut uses_lines = false;
    let mut uses_line_index = false;
    let mut uses_file_ranges = false;
    let mut uses_directory_input = false;
    let mut uses_blocks = false;
    let mut uses_dash_paths = false;
    let mut pairs_lines = false;
    let mut renders_pairs = false;
    let mut selects_lines = false;
    let mut choice_writers = BTreeSet::new();
    for (id, node) in nodes {
        uses_buffers |= uses_byte_storage(graph, node);
        match node {
            Node::WithLineIndex { .. } => {
                uses_line_index = true;
            }
            Node::WithFileInput { .. } => {
                uses_file_ranges = true;
            }
            Node::WithDirectoryInput { .. } => {
                uses_directory_input = true;
            }
            Node::SaveBytes {
                protect_inputs,
                regular_destination,
                ..
            } => {
                uses_checked_save |= *regular_destination || !protect_inputs.is_empty();
            }
            Node::AppendText { text, .. } => {
                byte_constant(module, format_args!("mizume.text.{id}"), text, false);
            }
            Node::ByteViewLiteral { bytes } => {
                byte_constant(
                    module,
                    format_args!("mizume.bytes.literal.{id}"),
                    bytes,
                    false,
                );
            }
            Node::AppendChoiceJson { choice, .. } => {
                choice_writers.insert(*choice);
            }
            Node::AppendJsonLine { fields, record, .. } => {
                let analysis = graph.cached_analysis().expect("JSON fields were checked");
                let mut collect = |ty| {
                    if let Type::Choice(choice) = ty {
                        choice_writers.insert(choice);
                    }
                };
                for field in fields.iter().flatten() {
                    if let Some(value) = field.value {
                        collect(analysis.json_type(value));
                    }
                }
                if let Some(value) = record {
                    let Type::Record(record) = analysis.json_type(*value) else {
                        unreachable!("checked JSON record");
                    };
                    for field in graph.record_fields(record).expect("record fields") {
                        collect(record_field(graph, *field).1);
                    }
                }
            }
            _ => {}
        }
        if let Node::FoldFile {
            output,
            line,
            block,
            stdin_max_bytes,
            ..
        } = node
        {
            uses_dash_paths |= stdin_max_bytes.is_some()
                || output.as_ref().is_some_and(|output| output.stdout_on_dash);
            emit_file_fold(graph, &fields, *id, node, lookups, module);
            uses_folds |= line.is_none() && block.is_none();
            uses_blocks |= block.is_some();
            uses_transform |= line.is_none() && block.is_none() && output.is_some();
            uses_lines |= line.is_some() && output.is_none();
            selects_lines |= line.is_some() && output.is_some();
        }
        if let Node::FoldLinePair {
            left,
            right,
            output,
            ..
        } = node
        {
            uses_dash_paths |= left.stdin_max_bytes.is_some()
                || right.stdin_max_bytes.is_some()
                || output.as_ref().is_some_and(|output| output.stdout_on_dash);
            renders_pairs |= output
                .as_ref()
                .is_some_and(|output| output.render.is_some());
            file_folds::emit_line_pair(graph, &fields, *id, node, module);
            pairs_lines = true;
        }
        if let Node::FoldView { .. } = node {
            if fold_code.crc32.is_some_and(|folds| folds.contains(id)) {
                view_fold::emit_crc32(*id, module);
            } else if fold_code
                .crc32_builtin
                .is_some_and(|folds| folds.contains(id))
            {
                view_fold::emit_builtin_crc32_fold(*id, module);
            } else {
                searches_views |= view_fold::emit(graph, &fields, *id, node, module);
            }
        }
        compares_views |= matches!(node, Node::ViewEqual { .. } | Node::ViewCompare { .. });
        if let Node::ViewFind { ranges, .. } = node {
            view_scan::emit(*id, ranges, module);
            searches_views = true;
        }
        if let Node::ViewTrimWhere {
            byte, predicate, ..
        } = node
        {
            searches_views |= view_scan::emit_trim(graph, &fields, *id, *byte, *predicate, module);
        }
        if matches!(node, Node::ViewFindWhere { .. }) {
            searches_views |= view_scan::emit_where(graph, &fields, *id, node, module);
        }
        if !matches!(node, Node::Function { .. }) {
            continue;
        }
        let acceleration = sha256_plan.filter(|plan| plan.function == *id);
        let symbol = if acceleration.is_some() {
            "mizume.sha256.portable"
        } else {
            "mizume.fn"
        };
        let function = Function::emit(
            graph,
            &fields,
            probes,
            fold_code,
            node,
            format_args!("{symbol}.{id}"),
            module,
        );
        if let Some(plan) = acceleration {
            sha256::emit(plan, module);
        }
        uses_arrays |= !function.arrays.is_empty();
        checks_array_bounds |= function.checks_bounds;
    }
    for choice in choice_writers {
        emit_choice_writer(graph, choice, module);
    }
    if uses_folds {
        module.push_str("declare void @mizume_file_fold(ptr, ptr, ptr, ptr, i32, ptr)\ndeclare i32 @mizume_file_fold_status(ptr, ptr, ptr, ptr, i32, ptr)\n");
    }
    if uses_transform {
        module.push_str("declare i32 @mizume_file_transform(ptr, ptr, ptr, i32, ptr, ptr, i32)\n");
    }
    if uses_dash_paths {
        module.push_str("declare i32 @mizume_path_is_dash(ptr)\n");
    }
    if uses_lines {
        module.push_str(
            "declare i32 @mizume_file_lines(ptr, ptr, ptr, ptr, i32, i32, ptr, i32, i32)\n",
        );
    }
    if uses_line_index {
        module.push_str(concat!(
            "declare ptr @mizume_line_index_new(i32, i32, i32)\n",
            "declare i32 @mizume_line_index_insert(ptr, ptr, i64, i32)\n",
            "declare i32 @mizume_line_index_insert_payload(ptr, ptr, i64, ptr, i64)\n",
            "declare i64 @mizume_line_index_payload(ptr, ptr, i64, ptr)\n",
            "declare i32 @mizume_line_index_seal(ptr)\n",
            "declare i32 @mizume_line_index_find(ptr, ptr, i64)\n",
            "declare void @mizume_line_index_drop(ptr)\n",
        ));
    }
    if uses_blocks {
        module.push_str(
            "declare i32 @mizume_file_blocks(ptr, ptr, ptr, ptr, i32, i32, i32, i32, ptr, ptr, ptr, ptr, ptr)\n",
        );
    }
    if pairs_lines {
        module.push_str(
            "declare i32 @mizume_file_line_pair(ptr, ptr, ptr, ptr, ptr, ptr, i32, i32, i32, ptr, i64, i32, i32, i32)\n",
        );
    }
    if selects_lines {
        module.push_str(concat!(
            "declare i32 @mizume_file_select_lines(ptr, ptr, ptr, i32, i32, ptr, ptr, ptr, ptr, i32, i32, i32)\n",
            "declare i32 @mizume_file_count_line_keys(ptr, ptr, ptr, i32, i32, ptr, ptr, ptr, ptr, i32, i32, i32, i32)\n",
            "declare i32 @mizume_line_fallback(ptr, i32)\n",
        ));
    }
    if selects_lines || renders_pairs {
        module.push_str(concat!(
            "declare i32 @mizume_line_append_bytes(ptr, ptr, i64)\n",
            "declare i32 @mizume_line_append_size(ptr, i64)\n",
            "declare i32 @mizume_line_append_i64(ptr, i64)\n",
        ));
    }
    if let Some(plan) = fold_code.parallel {
        emit_fold_schedules(&fields, lookups, plan, module);
    }
    if uses_arrays {
        module.push_str("declare ptr @malloc(i64)\ndeclare void @free(ptr)\n");
    }
    if uses_arrays || checks_array_bounds {
        writeln!(
            module,
            "declare void @{}(i32) noreturn",
            fold_code.abort_function()
        )
        .unwrap();
    }
    if uses_buffers {
        module.push_str(concat!(
            "declare ptr @mizume_bytes_new(ptr, ptr, ptr, ptr)\n",
            "declare i32 @mizume_file_bytes(ptr, ptr, ptr, i32)\n",
            "declare void @mizume_bytes_drop(ptr)\n",
            "declare i32 @mizume_bytes_len(ptr)\n",
            "declare ptr @mizume_bytes_data(ptr)\n",
            "declare void @mizume_bytes_truncate(ptr, i64)\n",
            "declare i32 @mizume_bytes_at(ptr, i32)\n",
            "declare void @mizume_bytes_append(ptr, i32)\n",
            "declare void @mizume_bytes_append_view(ptr, ptr, i64)\n",
            "declare void @mizume_bytes_repeat(ptr, i32, i32)\n",
            "declare void @mizume_bytes_append_i32(ptr, i32)\n",
            "declare void @mizume_bytes_append_size(ptr, i64)\n",
            "declare void @mizume_bytes_append_i64(ptr, i64)\n",
            "declare void @mizume_bytes_append_text(ptr, ptr, i64)\n",
            "declare void @mizume_bytes_save(ptr, ptr)\n",
            "declare void @mizume_bytes_write_stream(ptr, i32)\n",
        ));
    }
    if uses_checked_save {
        module.push_str("declare void @mizume_bytes_save_checked(ptr, ptr, ptr, i64, i32)\n");
    }
    if uses_file_ranges {
        module.push_str(concat!(
            "declare i32 @mizume_range_open(ptr, ptr)\n",
            "declare void @mizume_range_close(i32)\n",
            "declare ptr @mizume_bytes_range(ptr, i32, ptr, i64, i64, i64)\n",
        ));
    }
    if uses_directory_input {
        module.push_str(concat!(
            "declare ptr @mizume_directory_open(ptr)\n",
            "declare void @mizume_directory_close(ptr, ptr)\n",
            "declare ptr @mizume_bytes_relative(ptr, ptr, ptr, ptr, i64, i64, ptr)\n",
            "declare i32 @mizume_relative_range_open(ptr, ptr, i64, i64, ptr)\n",
            "declare void @mizume_relative_range_close(i32, ptr, i64, ptr)\n",
        ));
    }
    if compares_views {
        view_comparison_runtime(module);
    }
    if searches_views {
        module.push_str(view_scan::INTRINSIC);
    }
    compares_views
}

fn call_symbol(
    call: Id,
    function: Id,
    lookups: Option<&BTreeMap<Id, fold_lookup::GeneratedStep>>,
) -> (&'static str, Id) {
    lookups
        .and_then(|calls| calls.get(&call))
        .map_or(("mizume.fn", function), |generated| {
            ("mizume.fold.lookup", generated.function)
        })
}

pub(crate) fn view_comparison_runtime(module: &mut String) {
    module.push_str(VIEW_COMPARISONS);
}

pub(crate) fn fixture_comparison(graph: &Graph, id: Id) -> String {
    let mut module = String::new();
    let fields = BTreeMap::new();
    let function = Function::emit(
        graph,
        &fields,
        None,
        FileFoldCode::default(),
        &graph.nodes[&id],
        format_args!("mizume.test.fixture_difference"),
        &mut module,
    );
    assert!(
        function.constants.is_empty()
            && function.arrays.is_empty()
            && function.buffers.is_empty()
            && !function.checks_bounds,
        "the bundled fixture comparison must lower without program-local runtime definitions",
    );
    module
}

pub(crate) fn scalar_literal(graph: &Graph, literal: Literal) -> String {
    match literal {
        Literal::Integer(value) => value.to_string(),
        Literal::I64 { i64 } => i64.to_string(),
        Literal::Size { size } => size.to_string(),
        Literal::F64 { f64 } => format!("0x{:016X}", f64.bits()),
        Literal::Boolean(value) => value.to_string(),
        Literal::Choice(value) => graph
            .code_for_choice(value)
            .expect("checked choice literal")
            .to_string(),
    }
}

pub(super) fn emit_buffer_view(ir: &mut String, buffer: &str, result: &str) {
    let view = llvm_type(Type::ByteView);
    writeln!(
        ir,
        r#"  {result}_data = call ptr @mizume_bytes_data(ptr {buffer})
  {result}_size = call i32 @mizume_bytes_len(ptr {buffer})
  {result}_length = zext i32 {result}_size to i64
  {result}_span = insertvalue {view} poison, ptr {result}_data, 0
  {result} = insertvalue {view} {result}_span, i64 {result}_length, 1"#
    )
    .unwrap();
}

pub(crate) fn llvm_type(ty: Type) -> Cow<'static, str> {
    Cow::Borrowed(match ty {
        Type::I32 | Type::Choice(_) => "i32",
        Type::Bool => "i1",
        Type::Size | Type::I64 => "i64",
        Type::F64 => "double",
        Type::Path => "{ ptr, ptr }",
        Type::ByteView | Type::ByteOutput => "{ ptr, i64 }",
        Type::OwnedBytes => "ptr",
        Type::ArtifactView => "{ i32, i64, ptr }",
        Type::LineIndexView(_) => "ptr",
        Type::Record(record) | Type::BorrowedRecord(record) => {
            return Cow::Owned(format!("%mizume.record.{record}"));
        }
        Type::Sum(sum) => return Cow::Owned(format!("%mizume.sum.{sum}")),
    })
}

pub(crate) fn declare_imports(
    graph: &Graph,
    declarations: impl Iterator<Item = Id>,
    module: &mut String,
) {
    for id in declarations {
        if let Node::CResource {
            acquire,
            acquire_params,
            acquire_borrow,
            release,
            release_returns,
            release_retry,
            ..
        } = &graph.nodes[&id]
        {
            let result =
                release_returns.map_or(Cow::Borrowed("void"), |ty| llvm_type(ty.graph_type()));
            let layout = CArgument::natural(
                acquire_params.iter().copied(),
                acquire_borrow.map(CResourceBorrow::acquisition_position),
            );
            let parameters = llvm_c_parameters(&layout, |index| acquire_params[index], |_| false);
            writeln!(
                module,
                "declare ptr @{acquire}({parameters})\ndeclare {result} @{release}(ptr)"
            )
            .unwrap();
            if let Some(retry) = release_retry {
                let retained = retry
                    .fallback_returns
                    .map_or(Cow::Borrowed("void"), |ty| llvm_type(ty.graph_type()));
                writeln!(module, "declare {retained} @{}(ptr)", retry.fallback).unwrap();
            }
            continue;
        }
        let Node::CImport {
            symbol,
            signature,
            result,
            borrow,
            layout,
            ..
        } = &graph.nodes[&id]
        else {
            unreachable!("C imports were validated")
        };
        let signature = CSignatureRef::typed(signature, result.as_ref());
        let arguments = signature.c_arguments(
            *borrow,
            layout.as_ref().map(|layout| layout.arguments.as_slice()),
        );
        let params = llvm_c_parameters(
            &arguments,
            |parameter| {
                signature
                    .params()
                    .nth(parameter)
                    .expect("validated C argument")
            },
            |parameter| signature.passes_length_by_reference(parameter),
        );
        writeln!(
            module,
            "declare {} @{symbol}({params})",
            llvm_type(signature.returns().graph_type()),
        )
        .unwrap();
    }
}

fn llvm_c_parameters(
    layout: &[CArgument],
    parameter_type: impl Fn(usize) -> CAbiType,
    length_by_reference: impl Fn(usize) -> bool,
) -> String {
    let parameters: Vec<_> = layout
        .iter()
        .map(|argument| match *argument {
            CArgument::Value { parameter } => llvm_type(parameter_type(parameter).graph_type()),
            CArgument::Address { .. } | CArgument::Resource => Cow::Borrowed("ptr"),
            CArgument::Length {
                parameter,
                encoding,
            } => Cow::Borrowed(match encoding {
                CLengthEncoding::I32 => "i32",
                CLengthEncoding::Size if length_by_reference(parameter) => "ptr",
                CLengthEncoding::Size => "i64",
            }),
        })
        .collect();
    parameters.join(", ")
}

#[derive(Clone, Copy)]
struct FieldLayout {
    record: Id,
    index: usize,
    ty: Type,
}

fn emit_owned_types<'a>(
    graph: &Graph,
    nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    module: &mut String,
) -> BTreeMap<Id, FieldLayout> {
    let mut layouts = BTreeMap::new();
    for (&record, node) in nodes {
        if matches!(node, Node::SumType { .. }) {
            sums::emit_type(graph, record, module);
            continue;
        }
        let Node::RecordType { fields, .. } = node else {
            continue;
        };
        write!(module, "{} = type {{", llvm_type(Type::Record(record))).unwrap();
        for (index, &field) in fields.iter().enumerate() {
            let Node::RecordField { ty, .. } = graph.nodes[&field] else {
                unreachable!("record fields were validated");
            };
            if index != 0 {
                module.push_str(", ");
            }
            write!(module, "{}", llvm_type(ty)).unwrap();
            layouts.insert(field, FieldLayout { record, index, ty });
        }
        module.push_str("}\n");
    }
    layouts
}

struct Function<'a> {
    graph: &'a Graph,
    fields: &'a BTreeMap<Id, FieldLayout>,
    probes: Option<&'a BTreeMap<Id, u64>>,
    file_fold: FileFoldCode<'a>,
    fold_lookup_calls: Option<&'a BTreeMap<Id, fold_lookup::GeneratedStep>>,
    constants: String,
    allocas: String,
    body: String,
    arrays: Vec<Id>,
    buffers: Vec<Id>,
    checks_bounds: bool,
    view_bounds: Option<view_bounds::Loop>,
}

#[derive(Clone, Copy, Default)]
pub(crate) struct FunctionLowering<'a> {
    pub(crate) folds: FileFoldCode<'a>,
    pub(crate) lookups: Option<&'a fold_lookup::Plan>,
    pub(crate) sha256: Option<&'a crate::native::sha256::Plan>,
}

#[derive(Clone, Copy, Default)]
pub(crate) struct FileFoldCode<'a> {
    buffer_cap: Option<u32>,
    parallel: Option<&'a fold_parallel::Plan>,
    deferred_output: bool,
    crc32: Option<&'a BTreeSet<Id>>,
    crc32_builtin: Option<&'a BTreeSet<Id>>,
}

impl FileFoldCode<'_> {
    fn abort_function(self) -> &'static str {
        if self.deferred_output {
            "mizume_abort"
        } else {
            "_Exit"
        }
    }
}

impl<'a> Function<'a> {
    fn new(
        graph: &'a Graph,
        fields: &'a BTreeMap<Id, FieldLayout>,
        probes: Option<&'a BTreeMap<Id, u64>>,
        file_fold: FileFoldCode<'a>,
    ) -> Self {
        Self {
            graph,
            fields,
            probes,
            file_fold,
            fold_lookup_calls: None,
            constants: String::new(),
            allocas: String::new(),
            body: String::new(),
            arrays: Vec::new(),
            buffers: Vec::new(),
            checks_bounds: false,
            view_bounds: None,
        }
    }

    fn emit(
        graph: &'a Graph,
        fields: &'a BTreeMap<Id, FieldLayout>,
        probes: Option<&'a BTreeMap<Id, u64>>,
        file_fold: FileFoldCode<'a>,
        node: &Node,
        symbol: Arguments<'_>,
        module: &mut String,
    ) -> Self {
        let Node::Function {
            params,
            body,
            returns,
            result,
            ..
        } = node
        else {
            unreachable!("only functions can be emitted");
        };
        let mut function = Self::new(graph, fields, probes, file_fold);
        function.block(*body);
        let result = function.expression(*result);
        function.finish(*returns, &result);
        module.push_str(&function.constants);
        write!(module, "define internal {} @{symbol}(", llvm_type(*returns)).unwrap();
        for (index, param) in params.iter().enumerate() {
            if index > 0 {
                module.push_str(", ");
            }
            let Node::Parameter { ty, .. } = graph.nodes[param] else {
                unreachable!("parameters were validated");
            };
            write!(module, "{} %param_{param}", llvm_type(ty)).unwrap();
        }
        writeln!(
            module,
            ") {{\nentry:\n{}{}}}\n",
            function.allocas, function.body
        )
        .unwrap();
        function
    }

    fn block(&mut self, id: Id) {
        self.block_after(id, None);
    }

    fn block_after(&mut self, id: Id, proven_condition: Option<Id>) {
        let Node::Block { statements } = &self.graph.nodes[&id] else {
            unreachable!("containment was validated")
        };
        for &id in statements {
            match self.graph.nodes[&id] {
                Node::Let { ty, value, .. } => {
                    // Allocate once per call, even if the declaration is inside a loop.
                    writeln!(self.allocas, "  %slot_{id} = alloca {}", llvm_type(ty)).unwrap();
                    self.store(id, value, ty);
                }
                Node::Discard { value } => {
                    self.expression(value);
                }
                Node::Set { binding, value } => {
                    let Node::Let { ty, .. } = self.graph.nodes[&binding] else {
                        unreachable!("assignment targets were validated")
                    };
                    self.store(binding, value, ty);
                }
                Node::Array {
                    ref elements,
                    repeat,
                    inline,
                    ..
                } => {
                    self.declare_array(id, elements, repeat, inline);
                }
                Node::StoreElement {
                    array,
                    index,
                    value,
                    status,
                } => {
                    let absent = status.map(|_| format!("store_absent_{id}"));
                    let ty = self.checked_element(id, array, index, absent.as_deref());
                    let value = self.expression(value);
                    writeln!(self.body, "  store {ty} {value}, ptr %element_{id}").unwrap();
                    if let Some(binding) = status {
                        writeln!(
                            self.body,
                            r#"  store i1 true, ptr %slot_{binding}
  br label %store_done_{id}
store_absent_{id}:
  store i1 false, ptr %slot_{binding}
  br label %store_done_{id}
store_done_{id}:"#
                        )
                        .unwrap();
                    }
                }
                Node::ByteBuffer {
                    source,
                    expected_contents,
                    ref range,
                    ref relative,
                    ..
                } => self.declare_buffer(
                    id,
                    source.map(|path| (path, expected_contents)),
                    range.as_ref(),
                    relative.as_deref(),
                ),
                Node::AppendByte { buffer, value } | Node::AppendI32 { buffer, value } => {
                    let operation = if matches!(self.graph.nodes[&id], Node::AppendByte { .. }) {
                        "mizume_bytes_append"
                    } else {
                        "mizume_bytes_append_i32"
                    };
                    let value = self.expression(value);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @{operation}(ptr %bytes_{id}, i32 {value})"
                    )
                    .unwrap();
                }
                Node::AppendChoiceJson {
                    buffer,
                    value,
                    choice,
                } => {
                    let value = self.expression(value);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume.append.choice.{choice}(ptr %bytes_{id}, i32 {value})"
                    )
                    .unwrap();
                }
                Node::AppendJsonLine {
                    buffer,
                    ref fields,
                    record,
                } => {
                    if let Some(record) = record {
                        self.append_json_record(id, buffer, record);
                    } else {
                        self.append_json_line(id, buffer, fields.as_deref().expect("JSON fields"));
                    }
                }
                Node::AppendText { buffer, ref text } => {
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume_bytes_append_text(ptr %bytes_{id}, ptr @mizume.text.{id}, i64 {})",
                        text.len(),
                    )
                    .unwrap();
                }
                Node::AppendView { buffer, view } => {
                    let source = self.expression(view);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        r#"  %append_data_{id} = extractvalue {{ ptr, i64 }} {source}, 0
  %append_length_{id} = extractvalue {{ ptr, i64 }} {source}, 1
  call void @mizume_bytes_append_view(ptr %bytes_{id}, ptr %append_data_{id}, i64 %append_length_{id})"#
                    )
                    .unwrap();
                }
                Node::AppendSize { buffer, value } => {
                    let value = self.expression(value);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume_bytes_append_size(ptr %bytes_{id}, i64 {value})"
                    )
                    .unwrap();
                }
                Node::AppendRepeatedByte {
                    buffer,
                    value,
                    count,
                } => {
                    let value = self.expression(value);
                    let count = self.expression(count);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume_bytes_repeat(ptr %bytes_{id}, i32 {value}, i32 {count})"
                    ).unwrap();
                }
                Node::TruncateBytes { buffer, length } => {
                    let length = self.expression(length);
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume_bytes_truncate(ptr %bytes_{id}, i64 {length})"
                    )
                    .unwrap();
                }
                Node::WriteStream { buffer, stream } => {
                    let destination = match stream {
                        crate::model::StandardStream::Stdout => 0,
                        crate::model::StandardStream::Stderr => 1,
                    };
                    self.load_buffer(id, buffer);
                    writeln!(
                        self.body,
                        "  call void @mizume_bytes_write_stream(ptr %bytes_{id}, i32 {destination})"
                    )
                    .unwrap();
                }
                Node::SaveBytes {
                    buffer,
                    path,
                    ref protect_inputs,
                    regular_destination,
                } => {
                    self.save_bytes(id, buffer, path, protect_inputs, regular_destination);
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    let source_condition = condition;
                    let condition = self.expression(condition);
                    writeln!(
                        self.body,
                        "  br i1 {condition}, label %then_{id}, label %else_{id}\nthen_{id}:"
                    )
                    .unwrap();
                    self.block_after(then_block, Some(source_condition));
                    writeln!(self.body, "  br label %join_{id}\nelse_{id}:").unwrap();
                    self.block(else_block);
                    writeln!(self.body, "  br label %join_{id}\njoin_{id}:").unwrap();
                }
                Node::While { condition, body } => {
                    writeln!(self.body, "  br label %test_{id}\ntest_{id}:").unwrap();
                    let condition = self.expression(condition);
                    writeln!(
                        self.body,
                        "  br i1 {condition}, label %loop_{id}, label %end_{id}\nloop_{id}:"
                    )
                    .unwrap();
                    self.block(body);
                    writeln!(self.body, "  br label %test_{id}\nend_{id}:").unwrap();
                }
                Node::ForRange {
                    index,
                    start,
                    end,
                    body,
                    next,
                } => {
                    let known_views = proven_condition.and_then(|condition| {
                        view_bounds::Loop::from_guard(self.graph, condition, index, end)
                    });
                    let start = self.expression(start);
                    let end = self.expression(end);
                    writeln!(self.allocas, "  %range_{id} = alloca i64").unwrap();
                    writeln!(
                        self.body,
                        r#"  store i64 {start}, ptr %range_{id}
  br label %range_test_{id}
range_test_{id}:
  %param_{index} = load i64, ptr %range_{id}
  %range_more_{id} = icmp ult i64 %param_{index}, {end}
  br i1 %range_more_{id}, label %range_body_{id}, label %range_done_{id}
range_body_{id}:"#
                    )
                    .unwrap();
                    let outer_views = std::mem::replace(&mut self.view_bounds, known_views);
                    self.block(body);
                    self.view_bounds = outer_views;
                    let increment = format!("%range_increment_{id}");
                    writeln!(self.body, "  {increment} = add nuw i64 %param_{index}, 1").unwrap();
                    let next = if let Some(next) = next {
                        let proposed = self.expression(next);
                        writeln!(
                            self.body,
                            "  %range_next_{id} = call i64 @llvm.umax.i64(i64 {increment}, i64 {proposed})"
                        )
                        .unwrap();
                        format!("%range_next_{id}")
                    } else {
                        increment
                    };
                    writeln!(
                        self.body,
                        "  store i64 {next}, ptr %range_{id}\n  br label %range_test_{id}\nrange_done_{id}:"
                    )
                    .unwrap();
                }
                Node::WithBytes { value, body } => {
                    let bytes = self.expression(value);
                    writeln!(self.allocas, "  %buffer_{id} = alloca ptr").unwrap();
                    writeln!(self.body, "  store ptr {bytes}, ptr %buffer_{id}").unwrap();
                    self.block(body);
                    writeln!(self.body, "  call void @mizume_bytes_drop(ptr {bytes})").unwrap();
                }
                Node::WithFileBytes {
                    path,
                    body,
                    on_missing,
                    on_unavailable,
                    on_limit,
                } => {
                    self.with_file_bytes(id, path, body, on_missing, on_unavailable, on_limit);
                }
                Node::WithFileInput {
                    path: Some(path),
                    extent,
                    body,
                    ..
                } => {
                    let path = self.expression(path);
                    let ty = llvm_type(Type::Path);
                    writeln!(self.allocas, "  %extent_{id} = alloca i64").unwrap();
                    writeln!(
                        self.body,
                        r#"  %range_path_{id} = extractvalue {ty} {path}, 0
  %range_budget_{id} = extractvalue {ty} {path}, 1
  %range_fd_{id} = call i32 @mizume_range_open(ptr %range_path_{id}, ptr %extent_{id})
  %param_{extent} = load i64, ptr %extent_{id}"#
                    )
                    .unwrap();
                    self.block(body);
                    writeln!(
                        self.body,
                        "  call void @mizume_range_close(i32 %range_fd_{id})"
                    )
                    .unwrap();
                }
                Node::WithFileInput {
                    artifact: Some(reference),
                    extent,
                    body,
                    ..
                } => {
                    let candidate = self.expression(reference);
                    let ty = llvm_type(Type::ArtifactView);
                    writeln!(self.body,
                        "  %range_fd_{id} = extractvalue {ty} {candidate}, 0\n  %param_{extent} = extractvalue {ty} {candidate}, 1\n  %range_budget_{id} = extractvalue {ty} {candidate}, 2").unwrap();
                    self.block(body);
                }
                Node::WithFileInput {
                    relative: Some(ref relative),
                    extent,
                    body,
                    ..
                } => self.with_relative_file_input(id, relative, extent, body),
                Node::WithDirectoryInput {
                    path,
                    max_read_bytes,
                    body,
                    on_unavailable,
                    close_status,
                } => self.with_directory_input(
                    id,
                    path,
                    max_read_bytes,
                    body,
                    on_unavailable,
                    close_status,
                ),
                Node::WithLineIndex { .. } => self.with_line_index(id),
                Node::WithCResource { .. } => self.with_c_resource(id),
                _ => unreachable!("containment was validated"),
            }
        }
    }

    fn append_json_line(&mut self, id: Id, buffer: Id, fields: &[JsonField]) {
        let analysis = self
            .graph
            .cached_analysis()
            .expect("JSON fields were checked");
        self.load_buffer(id, buffer);
        for (index, field) in fields.iter().enumerate() {
            let label = format!("mizume.json.{id}.{index}");
            self.append_json_key(id, &label, &field.name, index);
            let Some(expression) = field.value else {
                self.append_json_text(id, &format!("{label}.null"), "null");
                continue;
            };
            if let Some(condition) = field.when {
                let condition = self.expression(condition);
                writeln!(self.body,
                    "  br i1 {condition}, label %{label}.present, label %{label}.absent\n{label}.absent:"
                ).unwrap();
                self.append_json_text(id, &format!("{label}.null"), "null");
                writeln!(self.body, "  br label %{label}.done\n{label}.present:").unwrap();
            }
            let value = self.expression(expression);
            self.append_json_scalar(id, &label, analysis.json_type(expression), &value);
            if field.when.is_some() {
                writeln!(self.body, "  br label %{label}.done\n{label}.done:").unwrap();
            }
        }
        self.end_json_line(id, fields.is_empty());
    }

    fn append_json_record(&mut self, id: Id, buffer: Id, record: Id) {
        let analysis = self
            .graph
            .cached_analysis()
            .expect("JSON record was checked");
        let ty = analysis.json_type(record);
        let Type::Record(record_type) = ty else {
            unreachable!("checked JSON record");
        };
        let value = self.expression(record);
        let ty = llvm_type(ty);
        let fields = self
            .graph
            .record_fields(record_type)
            .expect("record fields");
        self.load_buffer(id, buffer);
        for (index, field) in fields.iter().enumerate() {
            let (name, field_type) = record_field(self.graph, *field);
            let label = format!("mizume.json.{id}.{index}");
            writeln!(
                self.body,
                "  %{label}.value = extractvalue {ty} {value}, {index}"
            )
            .unwrap();
            self.append_json_key(id, &label, name, index);
            self.append_json_scalar(id, &label, field_type, &format!("%{label}.value"));
        }
        self.end_json_line(id, fields.is_empty());
    }

    fn append_json_key(&mut self, id: Id, label: &str, name: &str, index: usize) {
        let name = serde_json::to_string(name).expect("a UTF-8 name serializes");
        let start = if index == 0 { "{" } else { "," };
        self.append_json_text(id, &format!("{label}.key"), &format!("{start}{name}:"));
    }

    fn end_json_line(&mut self, id: Id, empty: bool) {
        let end = if empty { "{}\n" } else { "}\n" };
        self.append_json_text(id, &format!("mizume.json.{id}.end"), end);
    }

    fn append_json_scalar(&mut self, id: Id, label: &str, ty: Type, value: &str) {
        match ty {
            Type::I32 => writeln!(
                self.body,
                "  call void @mizume_bytes_append_i32(ptr %bytes_{id}, i32 {value})"
            )
            .unwrap(),
            Type::Size => writeln!(
                self.body,
                "  call void @mizume_bytes_append_size(ptr %bytes_{id}, i64 {value})"
            )
            .unwrap(),
            Type::I64 => writeln!(
                self.body,
                "  call void @mizume_bytes_append_i64(ptr %bytes_{id}, i64 {value})"
            )
            .unwrap(),
            Type::Choice(choice) => writeln!(
                self.body,
                "  call void @mizume.append.choice.{choice}(ptr %bytes_{id}, i32 {value})"
            )
            .unwrap(),
            Type::Bool => {
                byte_constant(
                    &mut self.constants,
                    format_args!("{label}.true"),
                    "true",
                    false,
                );
                byte_constant(
                    &mut self.constants,
                    format_args!("{label}.false"),
                    "false",
                    false,
                );
                writeln!(self.body,
                    "  %{label}.bool = select i1 {value}, ptr @{label}.true, ptr @{label}.false\n  %{label}.length = select i1 {value}, i64 4, i64 5\n  call void @mizume_bytes_append_text(ptr %bytes_{id}, ptr %{label}.bool, i64 %{label}.length)").unwrap();
            }
            _ => unreachable!("checked JSON scalar"),
        }
    }

    fn append_json_text(&mut self, buffer: Id, symbol: &str, text: &str) {
        byte_constant(&mut self.constants, symbol, text, false);
        writeln!(
            self.body,
            "  call void @mizume_bytes_append_text(ptr %bytes_{buffer}, ptr @{symbol}, i64 {})",
            text.len(),
        )
        .unwrap();
    }

    fn with_file_bytes(
        &mut self,
        id: Id,
        path: Id,
        body: Id,
        on_missing: Id,
        on_unavailable: Id,
        on_limit: Option<Id>,
    ) {
        let path = self.expression(path);
        let ty = llvm_type(Type::Path);
        let observe_limit = i32::from(on_limit.is_some());
        writeln!(self.allocas, "  %buffer_{id} = alloca ptr").unwrap();
        writeln!(self.body, r#"  %observation_path_{id} = extractvalue {ty} {path}, 0
  %observation_budget_{id} = extractvalue {ty} {path}, 1
  %observation_status_{id} = call i32 @mizume_file_bytes(ptr %observation_path_{id}, ptr %observation_budget_{id}, ptr %buffer_{id}, i32 {observe_limit})
  switch i32 %observation_status_{id}, label %observation_unavailable_{id} [
    i32 0, label %observation_ready_{id}
    i32 1, label %observation_missing_{id}"#).unwrap();
        if on_limit.is_some() {
            writeln!(
                self.body,
                "    i32 {FILE_BYTES_LIMIT_EXCEEDED}, label %observation_limit_{id}"
            )
            .unwrap();
        }
        writeln!(
            self.body,
            r#"  ]
observation_ready_{id}:
  %observed_bytes_{id} = load ptr, ptr %buffer_{id}"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            r#"  call void @mizume_bytes_drop(ptr %observed_bytes_{id})
  br label %observation_done_{id}
observation_missing_{id}:"#
        )
        .unwrap();
        self.block(on_missing);
        writeln!(
            self.body,
            "  br label %observation_done_{id}\nobservation_unavailable_{id}:"
        )
        .unwrap();
        self.block(on_unavailable);
        writeln!(self.body, "  br label %observation_done_{id}").unwrap();
        if let Some(on_limit) = on_limit {
            writeln!(self.body, "observation_limit_{id}:").unwrap();
            self.block(on_limit);
            writeln!(self.body, "  br label %observation_done_{id}").unwrap();
        }
        writeln!(self.body, "observation_done_{id}:").unwrap();
    }

    fn with_directory_input(
        &mut self,
        id: Id,
        path: Id,
        max_read_bytes: Option<Id>,
        body: Id,
        on_unavailable: Id,
        close_status: Option<Id>,
    ) {
        let path = self.expression(path);
        let limit = max_read_bytes.map(|limit| self.expression(limit));
        let ty = llvm_type(Type::Path);
        let budget = format!("directory_budget_{id}");
        if let Some(limit) = limit {
            let parent = format!("%directory_parent_budget_{id}");
            writeln!(self.body, "  {parent} = extractvalue {ty} {path}, 1").unwrap();
            entry::allocate_budget(&mut self.allocas, &budget, true);
            entry::initialize_budget(&mut self.body, &budget, u64::MAX, Some(&limit), &parent);
        } else {
            writeln!(self.body, "  %{budget} = extractvalue {ty} {path}, 1").unwrap();
        }
        writeln!(
            self.body,
            r#"  %directory_path_{id} = extractvalue {ty} {path}, 0
  %directory_{id} = call ptr @mizume_directory_open(ptr %directory_path_{id})
  %directory_open_{id} = icmp ne ptr %directory_{id}, null
  br i1 %directory_open_{id}, label %directory_body_{id}, label %directory_unavailable_{id}
directory_body_{id}:"#
        )
        .unwrap();
        self.block(body);
        let status =
            close_status.map_or_else(|| "null".to_owned(), |status| format!("%slot_{status}"));
        writeln!(
            self.body,
            r#"  call void @mizume_directory_close(ptr %directory_{id}, ptr {status})
  br label %directory_done_{id}
directory_unavailable_{id}:"#
        )
        .unwrap();
        self.block(on_unavailable);
        writeln!(
            self.body,
            "  br label %directory_done_{id}\ndirectory_done_{id}:"
        )
        .unwrap();
    }

    fn with_relative_file_input(
        &mut self,
        id: Id,
        source: &RelativeFileRead,
        extent: Id,
        body: Id,
    ) {
        let RelativeFileRead {
            directory,
            name,
            length,
            status,
        } = *source;
        let name = self.expression(name);
        let length = self.expression(length);
        writeln!(
            self.body,
            r#"  %range_name_{id} = extractvalue {{ ptr, i64 }} {name}, 0
  %range_name_len_{id} = extractvalue {{ ptr, i64 }} {name}, 1
  %range_fd_{id} = call i32 @mizume_relative_range_open(ptr %directory_{directory}, ptr %range_name_{id}, i64 %range_name_len_{id}, i64 {length}, ptr %slot_{status})
  %range_available_{id} = icmp sge i32 %range_fd_{id}, 0
  br i1 %range_available_{id}, label %relative_file_body_{id}, label %relative_file_done_{id}
relative_file_body_{id}:
  %range_budget_{id} = getelementptr i8, ptr %directory_budget_{directory}, i64 0
  %param_{extent} = add i64 {length}, 0"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            r#"  call void @mizume_relative_range_close(i32 %range_fd_{id}, ptr %range_budget_{id}, i64 %param_{extent}, ptr %slot_{status})
  br label %relative_file_done_{id}
relative_file_done_{id}:"#
        )
        .unwrap();
    }

    fn declare_buffer(
        &mut self,
        id: Id,
        source: Option<(Id, Option<Id>)>,
        range: Option<&FileInputRange>,
        relative: Option<&RelativeFileRead>,
    ) {
        self.buffers.push(id);
        writeln!(
            self.allocas,
            "  %buffer_{id} = alloca ptr\n  store ptr null, ptr %buffer_{id}"
        )
        .unwrap();
        if let Some(FileInputRange {
            input,
            offset,
            length,
        }) = range
        {
            let offset = self.expression(*offset);
            let length = self.expression(*length);
            let Node::WithFileInput { extent, .. } = self.graph.nodes[input] else {
                unreachable!("the opened input has been checked");
            };
            self.load_buffer(id, id);
            writeln!(
                self.body,
                r#"  %new_bytes_{id} = call ptr @mizume_bytes_range(ptr %bytes_{id}, i32 %range_fd_{input}, ptr %range_budget_{input}, i64 %param_{extent}, i64 {offset}, i64 {length})
  store ptr %new_bytes_{id}, ptr %buffer_{id}"#
            )
            .unwrap();
            return;
        }
        if let Some(RelativeFileRead {
            directory,
            name,
            length,
            status,
        }) = relative
        {
            let name = self.expression(*name);
            let length = self.expression(*length);
            self.load_buffer(id, id);
            writeln!(
                self.body,
                r#"  %relative_name_{id} = extractvalue {{ ptr, i64 }} {name}, 0
  %relative_name_len_{id} = extractvalue {{ ptr, i64 }} {name}, 1
  %new_bytes_{id} = call ptr @mizume_bytes_relative(ptr %bytes_{id}, ptr %directory_{directory}, ptr %directory_budget_{directory}, ptr %relative_name_{id}, i64 %relative_name_len_{id}, i64 {length}, ptr %slot_{status})
  store ptr %new_bytes_{id}, ptr %buffer_{id}"#
            )
            .unwrap();
            return;
        }
        let (source, budget, expected) = if let Some((path, expected_contents)) = source {
            let path = self.expression(path);
            let path_ty = llvm_type(Type::Path);
            writeln!(
                self.body,
                "  %file_source_{id} = extractvalue {path_ty} {path}, 0\n  %file_budget_{id} = extractvalue {path_ty} {path}, 1"
            ).unwrap();
            let expected = if let Some(contents) = expected_contents {
                let contents = self.expression(contents);
                let view = llvm_type(Type::ByteView);
                writeln!(self.allocas, "  %expected_{id} = alloca {view}").unwrap();
                writeln!(self.body, "  store {view} {contents}, ptr %expected_{id}").unwrap();
                format!("%expected_{id}")
            } else {
                "null".to_owned()
            };
            (
                format!("%file_source_{id}"),
                format!("%file_budget_{id}"),
                expected,
            )
        } else {
            ("null".to_owned(), "null".to_owned(), "null".to_owned())
        };
        self.load_buffer(id, id);
        writeln!(self.body, r#"  %new_bytes_{id} = call ptr @mizume_bytes_new(ptr %bytes_{id}, ptr {source}, ptr {budget}, ptr {expected})
  store ptr %new_bytes_{id}, ptr %buffer_{id}"#).unwrap();
    }

    fn load_buffer(&mut self, id: Id, buffer: Id) {
        writeln!(self.body, "  %bytes_{id} = load ptr, ptr %buffer_{buffer}").unwrap();
    }

    fn save_bytes(
        &mut self,
        id: Id,
        buffer: Id,
        path: Id,
        protect_inputs: &[Id],
        regular_destination: bool,
    ) {
        let path = self.expression(path);
        self.load_buffer(id, buffer);
        let path_ty = llvm_type(Type::Path);
        writeln!(
            self.body,
            "  %file_destination_{id} = extractvalue {path_ty} {path}, 0"
        )
        .unwrap();
        if protect_inputs.is_empty() && !regular_destination {
            writeln!(
                self.body,
                "  call void @mizume_bytes_save(ptr %bytes_{id}, ptr %file_destination_{id})"
            )
            .unwrap();
            return;
        }
        let count = protect_inputs.len();
        let regular_destination = i32::from(regular_destination);
        let protected_array = if count == 0 {
            "null".to_owned()
        } else {
            writeln!(
                self.allocas,
                "  %protected_paths_{id} = alloca [{count} x ptr]"
            )
            .unwrap();
            for (index, &input) in protect_inputs.iter().enumerate() {
                let input = self.expression(input);
                writeln!(
                    self.body,
                    "  %protected_path_{id}_{index} = extractvalue {path_ty} {input}, 0\n  %protected_slot_{id}_{index} = getelementptr [{count} x ptr], ptr %protected_paths_{id}, i64 0, i64 {index}\n  store ptr %protected_path_{id}_{index}, ptr %protected_slot_{id}_{index}"
                )
                .unwrap();
            }
            format!("%protected_paths_{id}")
        };
        writeln!(
            self.body,
            "  call void @mizume_bytes_save_checked(ptr %bytes_{id}, ptr %file_destination_{id}, ptr {protected_array}, i64 {count}, i32 {regular_destination})"
        )
        .unwrap();
    }

    fn array_layout(&self, id: Id) -> (Cow<'static, str>, usize) {
        let Node::Array {
            ty,
            elements,
            repeat,
            ..
        } = &self.graph.nodes[&id]
        else {
            unreachable!("array bindings were validated")
        };
        (
            llvm_type(*ty),
            repeat.map_or(elements.len(), |count| count as usize),
        )
    }

    fn declare_array(&mut self, id: Id, elements: &[Id], repeat: Option<u32>, inline: bool) {
        let (ty, length) = self.array_layout(id);
        let allocation = length.max(1);
        if inline {
            writeln!(self.allocas, "  %data_{id} = alloca [{allocation} x {ty}]").unwrap();
        } else {
            self.arrays.push(id);
            // The slot belongs to this function activation. A declaration reached
            // again in a loop resets its values and reuses the same allocation.
            writeln!(
                self.allocas,
                "  %array_{id} = alloca ptr\n  store ptr null, ptr %array_{id}"
            )
            .unwrap();
            writeln!(
                self.body,
                r#"  %old_array_{id} = load ptr, ptr %array_{id}
  %need_array_{id} = icmp eq ptr %old_array_{id}, null
  br i1 %need_array_{id}, label %allocate_{id}, label %initialize_{id}
allocate_{id}:
  %extent_{id} = getelementptr [{allocation} x {ty}], ptr null, i64 1
  %bytes_{id} = ptrtoint ptr %extent_{id} to i64
  %allocation_{id} = call ptr @malloc(i64 %bytes_{id})
  %allocated_{id} = icmp ne ptr %allocation_{id}, null
  br i1 %allocated_{id}, label %remember_{id}, label %allocation_failure
remember_{id}:
  store ptr %allocation_{id}, ptr %array_{id}
  br label %initialize_{id}
initialize_{id}:
  %data_{id} = load ptr, ptr %array_{id}"#
            )
            .unwrap();
        }
        if repeat.is_some() {
            let value = self.expression(elements[0]);
            if length > 0 {
                writeln!(
                    self.body,
                    r#"  br label %fill_start_{id}
fill_start_{id}:
  br label %fill_{id}
fill_{id}:
  %at_{id} = phi i64 [ 0, %fill_start_{id} ], [ %next_{id}, %fill_{id} ]
  %cell_{id} = getelementptr inbounds {ty}, ptr %data_{id}, i64 %at_{id}
  store {ty} {value}, ptr %cell_{id}
  %next_{id} = add nuw i64 %at_{id}, 1
  %filled_{id} = icmp eq i64 %next_{id}, {length}
  br i1 %filled_{id}, label %fill_done_{id}, label %fill_{id}
fill_done_{id}:"#
                )
                .unwrap();
            }
            return;
        }
        for (index, &element) in elements.iter().enumerate() {
            let value = self.expression(element);
            writeln!(
                self.body,
                "  %init_{id}_{index} = getelementptr inbounds [{length} x {ty}], ptr %data_{id}, i64 0, i64 {index}\n  store {ty} {value}, ptr %init_{id}_{index}"
            )
            .unwrap();
        }
    }

    fn checked_element(
        &mut self,
        id: Id,
        array: Id,
        index: Id,
        absent: Option<&str>,
    ) -> Cow<'static, str> {
        let (ty, length) = self.array_layout(array);
        let index = self.expression(index);
        self.checks_bounds |= absent.is_none();
        let absent = absent.unwrap_or("bounds_failure");
        writeln!(
            self.body,
            r#"  %in_bounds_{id} = icmp ult i32 {index}, {length}
  br i1 %in_bounds_{id}, label %index_{id}, label %{absent}
index_{id}:"#
        )
        .unwrap();
        let base = if matches!(self.graph.nodes[&array], Node::Array { inline: true, .. }) {
            format!("%data_{array}")
        } else {
            writeln!(self.body, "  %base_{id} = load ptr, ptr %array_{array}").unwrap();
            format!("%base_{id}")
        };
        writeln!(self.body,
            "  %offset_{id} = zext i32 {index} to i64\n  %element_{id} = getelementptr inbounds [{length} x {ty}], ptr {base}, i64 0, i64 %offset_{id}").unwrap();
        ty
    }

    fn finish(&mut self, returns: Type, result: &str) {
        for buffer in &self.buffers {
            writeln!(self.body, "  %drop_bytes_{buffer} = load ptr, ptr %buffer_{buffer}\n  call void @mizume_bytes_drop(ptr %drop_bytes_{buffer})").unwrap();
        }
        for array in &self.arrays {
            writeln!(
                self.body,
                "  %release_{array} = load ptr, ptr %array_{array}\n  call void @free(ptr %release_{array})"
            )
            .unwrap();
        }
        writeln!(self.body, "  ret {} {result}", llvm_type(returns)).unwrap();
        let abort = self.file_fold.abort_function();
        if !self.arrays.is_empty() {
            writeln!(
                self.body,
                "allocation_failure:\n  call void @{abort}(i32 66)\n  unreachable"
            )
            .unwrap();
        }
        if self.checks_bounds {
            writeln!(
                self.body,
                "bounds_failure:\n  call void @{abort}(i32 65)\n  unreachable"
            )
            .unwrap();
        }
    }

    fn store(&mut self, binding: Id, value: Id, ty: Type) {
        let value = self.expression(value);
        writeln!(
            self.body,
            "  store {} {value}, ptr %slot_{binding}",
            llvm_type(ty)
        )
        .unwrap();
    }

    fn read_view(&mut self, id: Id, view: Id, index: Id, word: Option<(WordFormat, i32)>) {
        let (width, swap, absent) = match word {
            None => (1, false, -1),
            Some((format, fallback)) => (format.width(), format.is_big_endian(), fallback),
        };
        let proven = self
            .view_bounds
            .as_ref()
            .is_some_and(|bounds| bounds.proves(self.graph, view, index, width));
        let view = self.expression(view);
        let index = self.expression(index);
        if !proven {
            writeln!(
                self.body,
                "  %length_{id} = extractvalue {{ ptr, i64 }} {view}, 1"
            )
            .unwrap();
            if width == 1 {
                writeln!(
                    self.body,
                    "  %valid_{id} = icmp ult i64 {index}, %length_{id}"
                )
                .unwrap();
            } else {
                // Subtract from the length so an index near SIZE_MAX cannot wrap into bounds.
                writeln!(self.body, "  %wide_{id} = icmp uge i64 %length_{id}, {width}\n  %last_{id} = sub i64 %length_{id}, {width}\n  %fits_{id} = icmp ule i64 {index}, %last_{id}\n  %valid_{id} = and i1 %wide_{id}, %fits_{id}").unwrap();
            }
            writeln!(
                self.body,
                "  br i1 %valid_{id}, label %load_{id}, label %absent_{id}\nload_{id}:"
            )
            .unwrap();
        }
        let bits = width * 8;
        let loaded = if proven {
            format!("%v_{id}")
        } else {
            format!("%loaded_{id}")
        };
        let mut value = if swap || bits < 32 {
            format!("%raw_{id}")
        } else {
            loaded.clone()
        };
        // The native targets are little-endian; the foreign address may be unaligned.
        writeln!(
            self.body,
            r#"  %base_{id} = extractvalue {{ ptr, i64 }} {view}, 0
  %addr_{id} = getelementptr i8, ptr %base_{id}, i64 {index}
  {value} = load i{bits}, ptr %addr_{id}, align 1"#
        )
        .unwrap();
        if swap {
            let swapped = if bits < 32 {
                format!("%swapped_{id}")
            } else {
                loaded.clone()
            };
            writeln!(
                self.body,
                "  {swapped} = call i{bits} @llvm.bswap.i{bits}(i{bits} {value})"
            )
            .unwrap();
            value = swapped;
        }
        if bits < 32 {
            writeln!(self.body, "  {loaded} = zext i{bits} {value} to i32").unwrap();
        }
        if !proven {
            writeln!(
                self.body,
                r#"  br label %read_done_{id}
absent_{id}:
  br label %read_done_{id}
read_done_{id}:
  %v_{id} = phi i32 [ {loaded}, %load_{id} ], [ {absent}, %absent_{id} ]"#
            )
            .unwrap();
        }
    }

    fn copy_view(&mut self, id: Id, source: Id, output: Id, offset: Id) {
        let source = self.expression(source);
        let output = self.expression(output);
        let offset = self.expression(offset);
        writeln!(
            self.body,
            r#"  %copy_count_{id} = extractvalue {{ ptr, i64 }} {source}, 1
  %copy_capacity_{id} = extractvalue {{ ptr, i64 }} {output}, 1
  %copy_offset_valid_{id} = icmp ule i64 {offset}, %copy_capacity_{id}
  %copy_remaining_{id} = sub i64 %copy_capacity_{id}, {offset}
  %copy_count_valid_{id} = icmp ule i64 %copy_count_{id}, %copy_remaining_{id}
  %v_{id} = and i1 %copy_offset_valid_{id}, %copy_count_valid_{id}
  %copy_nonempty_{id} = icmp ne i64 %copy_count_{id}, 0
  %copy_active_{id} = and i1 %v_{id}, %copy_nonempty_{id}
  br i1 %copy_active_{id}, label %copy_{id}, label %copy_done_{id}
copy_{id}:
  %copy_from_{id} = extractvalue {{ ptr, i64 }} {source}, 0
  %copy_base_{id} = extractvalue {{ ptr, i64 }} {output}, 0
  %copy_to_{id} = getelementptr i8, ptr %copy_base_{id}, i64 {offset}
  call void @llvm.memmove.p0.p0.i64(ptr align 1 %copy_to_{id}, ptr align 1 %copy_from_{id}, i64 %copy_count_{id}, i1 false)
  br label %copy_done_{id}
copy_done_{id}:"#
        )
        .unwrap();
    }

    fn write_view_byte(&mut self, id: Id, view: Id, index: Id, value: Id) {
        let view = self.expression(view);
        let index = self.expression(index);
        let value = self.expression(value);
        writeln!(
            self.body,
            r#"  %length_{id} = extractvalue {{ ptr, i64 }} {view}, 1
  %fits_{id} = icmp ult i64 {index}, %length_{id}
  %byte_{id} = icmp ule i32 {value}, 255
  %v_{id} = and i1 %fits_{id}, %byte_{id}
  br i1 %v_{id}, label %write_{id}, label %write_done_{id}
write_{id}:
  %base_{id} = extractvalue {{ ptr, i64 }} {view}, 0
  %addr_{id} = getelementptr i8, ptr %base_{id}, i64 {index}
  %raw_{id} = trunc i32 {value} to i8
  store i8 %raw_{id}, ptr %addr_{id}, align 1
  br label %write_done_{id}
write_done_{id}:"#
        )
        .unwrap();
    }

    fn immutable_lookup(&mut self, id: Id, index: Id, values: &[i32], default: i32) -> String {
        let index = self.expression(index);
        if values.is_empty() {
            return default.to_string();
        }
        let len = values.len();
        let size = len + 1;
        write!(
            self.constants,
            "@mizume.table.{id} = private unnamed_addr constant [{size} x i32] ["
        )
        .unwrap();
        for value in values {
            write!(self.constants, "i32 {value}, ").unwrap();
        }
        writeln!(self.constants, "i32 {default}]").unwrap();
        // Sign extension followed by unsigned comparison also rejects negative indices.
        writeln!(self.body, "  %index_{id} = sext i32 {index} to i64").unwrap();
        writeln!(
            self.body,
            "  %inside_{id} = icmp ult i64 %index_{id}, {len}"
        )
        .unwrap();
        writeln!(
            self.body,
            "  %safe_{id} = select i1 %inside_{id}, i64 %index_{id}, i64 {len}"
        )
        .unwrap();
        writeln!(self.body, "  %table_ptr_{id} = getelementptr inbounds [{size} x i32], ptr @mizume.table.{id}, i64 0, i64 %safe_{id}").unwrap();
        writeln!(self.body, "  %v_{id} = load i32, ptr %table_ptr_{id}").unwrap();
        format!("%v_{id}")
    }

    fn record_value(
        &mut self,
        id: Id,
        record: Id,
        fields: &[FieldValue],
        base: Option<Id>,
    ) -> String {
        let ty = Type::Record(record);
        let mut aggregate = base.map_or_else(
            || "zeroinitializer".to_owned(),
            |value| self.expression(value),
        );
        for (position, FieldValue { field, value }) in fields.iter().enumerate() {
            let value = self.expression(*value);
            let next = format!("%record_{id}_{position}");
            self.insert_field(ty, &aggregate, *field, &value, &next);
            aggregate = next;
        }
        if base.is_none() {
            for (field, default) in self.graph.omitted_record_defaults(record, fields) {
                let value = scalar_literal(self.graph, default);
                let next = format!("%record_{id}_default_{field}");
                self.insert_field(ty, &aggregate, field, &value, &next);
                aggregate = next;
            }
        }
        aggregate
    }

    fn insert_field(&mut self, record: Type, aggregate: &str, field: Id, value: &str, next: &str) {
        let layout = self.fields[&field];
        writeln!(
            self.body,
            "  {next} = insertvalue {} {aggregate}, {} {value}, {}",
            llvm_type(record),
            llvm_type(layout.ty),
            layout.index
        )
        .unwrap();
    }

    fn with_line_index(&mut self, id: Id) {
        let Node::WithLineIndex {
            binding,
            build,
            body,
            on_failure,
        } = self.graph.nodes[&id]
        else {
            unreachable!("expected a line-index scope");
        };
        let Node::FoldFile {
            line: Some(ref line),
            status: Some(status),
            ..
        } = self.graph.nodes[&build]
        else {
            unreachable!("the build fold was checked");
        };
        let collection = line
            .collect_index
            .as_ref()
            .expect("the build has an index collector");
        let payload_limit = collection
            .payload
            .as_ref()
            .map_or(0, |payload| payload.max_bytes);
        writeln!(
            self.body,
            r#"  %build_line_index_{build} = call ptr @mizume_line_index_new(i32 {}, i32 {}, i32 {payload_limit})
  %allocated_index_{id} = icmp ne ptr %build_line_index_{build}, null
  br i1 %allocated_index_{id}, label %index_build_{id}, label %index_unavailable_{id}
index_unavailable_{id}:
  store i32 66, ptr %slot_{status}
  br label %index_failure_{id}
index_build_{id}:"#,
            collection.max_entries, collection.max_key_bytes,
        )
        .unwrap();
        self.expression(build);
        writeln!(
            self.body,
            r#"  br i1 %file_ok_{build}, label %index_body_{id}, label %index_failure_{id}
index_body_{id}:
  %line_index_{binding} = freeze ptr %build_line_index_{build}"#
        )
        .unwrap();
        self.block(body);
        writeln!(
            self.body,
            r#"  call void @mizume_line_index_drop(ptr %build_line_index_{build})
  br label %index_end_{id}
index_failure_{id}:
  call void @mizume_line_index_drop(ptr %build_line_index_{build})"#
        )
        .unwrap();
        self.block(on_failure);
        writeln!(self.body, "  br label %index_end_{id}\nindex_end_{id}:").unwrap();
    }

    fn with_c_resource(&mut self, scope: Id) {
        let Node::WithCResource {
            resource,
            acquire_scope,
            ref args,
            body,
            on_unavailable,
            release_result,
            on_release_retained,
        } = self.graph.nodes[&scope]
        else {
            unreachable!("expected an owned resource scope");
        };
        let Node::CResource {
            acquire,
            acquire_params,
            acquire_borrow,
            release,
            release_returns,
            release_retry,
            ..
        } = &self.graph.nodes[&resource]
        else {
            unreachable!("resource scope was validated");
        };
        let values: Vec<_> = args
            .iter()
            .map(|&argument| self.expression(argument))
            .collect();
        let layout = CArgument::natural(
            acquire_params.iter().copied(),
            acquire_borrow.map(CResourceBorrow::acquisition_position),
        );
        let arguments: Vec<_> = layout
            .iter()
            .map(|argument| match *argument {
                CArgument::Value { parameter } => format!(
                    "{} {}",
                    llvm_type(acquire_params[parameter].graph_type()),
                    values[parameter]
                ),
                CArgument::Address { parameter } => {
                    self.c_byte_components(scope, parameter, &values[parameter]);
                    format!("ptr %c_ptr_{scope}_{parameter}")
                }
                CArgument::Length { parameter, .. } => format!("i64 %c_len_{scope}_{parameter}"),
                CArgument::Resource => {
                    let owner = acquire_scope.expect("validated parent acquisition scope");
                    format!("ptr %resource_{owner}")
                }
            })
            .collect();
        let arguments = arguments.join(", ");
        writeln!(
            self.body,
            r#"  %resource_{scope} = call ptr @{acquire}({arguments})
  %acquired_{scope} = icmp ne ptr %resource_{scope}, null
  br i1 %acquired_{scope}, label %resource_body_{scope}, label %resource_unavailable_{scope}
resource_body_{scope}:"#
        )
        .unwrap();
        self.block(body);
        let result = release_returns.map_or(Cow::Borrowed("void"), |ty| llvm_type(ty.graph_type()));
        let end = format!("resource_end_{scope}");
        let first = format!("%released_{scope}");
        self.c_release(
            scope,
            release,
            &result,
            (release_result.is_some() || release_retry.is_some()).then_some(first.as_str()),
            release_result,
        );
        if let Some(retry) = release_retry {
            let retained = scalar_literal(self.graph, retry.retained_result);
            let fallback = format!("resource_fallback_{scope}");
            let retry_label = format!("resource_retry_{scope}");
            let next = if on_release_retained.is_some() {
                &retry_label
            } else {
                &fallback
            };
            writeln!(self.body, "  %retained_{scope} = icmp eq {result} {first}, {retained}\n  br i1 %retained_{scope}, label %{next}, label %{end}").unwrap();
            if let Some(recovery) = on_release_retained {
                writeln!(self.body, "{retry_label}:").unwrap();
                self.block(recovery);
                let second = format!("%retried_{scope}");
                self.c_release(scope, release, &result, Some(&second), release_result);
                writeln!(self.body, "  %retained_again_{scope} = icmp eq {result} {second}, {retained}\n  br i1 %retained_again_{scope}, label %{fallback}, label %{end}").unwrap();
            }
            writeln!(self.body, "{fallback}:").unwrap();
            let result = retry
                .fallback_returns
                .map_or(Cow::Borrowed("void"), |ty| llvm_type(ty.graph_type()));
            self.c_release(scope, &retry.fallback, &result, None, None);
        }
        writeln!(
            self.body,
            "  br label %{end}\nresource_unavailable_{scope}:"
        )
        .unwrap();
        self.block(on_unavailable);
        writeln!(self.body, "  br label %{end}\n{end}:").unwrap();
    }

    fn c_release(
        &mut self,
        scope: Id,
        symbol: &str,
        result: &str,
        output: Option<&str>,
        binding: Option<Id>,
    ) {
        write!(self.body, "  ").unwrap();
        if let Some(output) = output {
            write!(self.body, "{output} = ").unwrap();
        }
        writeln!(self.body, "call {result} @{symbol}(ptr %resource_{scope})").unwrap();
        if let Some(binding) = binding {
            let output = output.expect("capture names the release result");
            writeln!(self.body, "  store {result} {output}, ptr %slot_{binding}").unwrap();
        }
    }

    fn c_byte_components(&mut self, id: Id, parameter: usize, value: &str) {
        writeln!(
            self.body,
            "  %c_ptr_{id}_{parameter} = extractvalue {{ ptr, i64 }} {value}, 0\n  %c_len_{id}_{parameter} = extractvalue {{ ptr, i64 }} {value}, 1"
        )
        .unwrap();
    }

    fn call_c(&mut self, id: Id, import: Id, args: &[Id], scope: Option<Id>) -> String {
        let Node::CImport {
            symbol,
            signature,
            result,
            non_null_empty,
            borrow,
            layout,
            ..
        } = &self.graph.nodes[&import]
        else {
            unreachable!("C calls were validated")
        };
        let signature = CSignatureRef::typed(signature, result.as_ref());
        let mut values = Vec::new();
        for (index, (&arg, (param, counted))) in
            args.iter().zip(signature.abi_parameters()).enumerate()
        {
            let value = self.expression(arg);
            let ty = param.graph_type();
            if ty.is_borrowed_bytes() {
                self.c_byte_components(id, index, &value);
                let pointer = if non_null_empty.contains(&index) {
                    writeln!(self.allocas, "  %c_empty_{id}_{index} = alloca i8").unwrap();
                    writeln!(self.body, r#"  store i8 0, ptr %c_empty_{id}_{index}
  %c_zero_{id}_{index} = icmp eq i64 %c_len_{id}_{index}, 0
  %c_null_{id}_{index} = icmp eq ptr %c_ptr_{id}_{index}, null
  %c_needs_address_{id}_{index} = and i1 %c_zero_{id}_{index}, %c_null_{id}_{index}
  %c_address_{id}_{index} = select i1 %c_needs_address_{id}_{index}, ptr %c_empty_{id}_{index}, ptr %c_ptr_{id}_{index}"#).unwrap();
                    format!("%c_address_{id}_{index}")
                } else {
                    format!("%c_ptr_{id}_{index}")
                };
                values.push(format!("ptr {pointer}"));
                if counted {
                    writeln!(self.allocas, "  %c_count_{id}_{index} = alloca i64").unwrap();
                    writeln!(
                        self.body,
                        "  store i64 %c_len_{id}_{index}, ptr %c_count_{id}_{index}"
                    )
                    .unwrap();
                }
            } else {
                values.push(format!("{} {value}", llvm_type(ty)));
            }
        }
        let arguments = signature.c_arguments(
            *borrow,
            layout.as_ref().map(|layout| layout.arguments.as_slice()),
        );
        let mut operands = Vec::new();
        let mut overflow = None;
        for argument in arguments.iter() {
            let operand = match *argument {
                CArgument::Value { parameter } | CArgument::Address { parameter } => {
                    values[parameter].clone()
                }
                CArgument::Resource => {
                    format!("ptr %resource_{}", scope.expect("validated resource scope"))
                }
                CArgument::Length {
                    parameter,
                    encoding: CLengthEncoding::Size,
                } => {
                    if signature.passes_length_by_reference(parameter) {
                        format!("ptr %c_count_{id}_{parameter}")
                    } else {
                        format!("i64 %c_len_{id}_{parameter}")
                    }
                }
                CArgument::Length {
                    parameter,
                    encoding: CLengthEncoding::I32,
                } => {
                    let limit = format!("%c_overflow_{id}_{parameter}");
                    writeln!(
                        self.body,
                        "  {limit} = icmp ugt i64 %c_len_{id}_{parameter}, {}",
                        i32::MAX
                    )
                    .unwrap();
                    overflow = Some(if let Some(previous) = overflow {
                        let combined = format!("%c_range_{id}_{parameter}");
                        writeln!(self.body, "  {combined} = or i1 {previous}, {limit}").unwrap();
                        combined
                    } else {
                        limit
                    });
                    let narrowed = format!("%c_i32_len_{id}_{parameter}");
                    writeln!(
                        self.body,
                        "  {narrowed} = trunc i64 %c_len_{id}_{parameter} to i32"
                    )
                    .unwrap();
                    format!("i32 {narrowed}")
                }
            };
            operands.push(operand);
        }
        let value = format!("%v_{id}");
        let return_type = llvm_type(signature.returns().graph_type());
        let operands = operands.join(", ");
        if let Some(overflow) = overflow {
            let fallback = scalar_literal(
                self.graph,
                layout
                    .as_ref()
                    .and_then(|layout| layout.on_overflow)
                    .expect("validated C overflow result"),
            );
            writeln!(
                self.body,
                r#"  br i1 {overflow}, label %c_skip_{id}, label %c_invoke_{id}
c_invoke_{id}:
  %c_called_{id} = call {return_type} @{symbol}({operands})
  br label %c_done_{id}
c_skip_{id}:
  br label %c_done_{id}
c_done_{id}:
  {value} = phi {return_type} [ %c_called_{id}, %c_invoke_{id} ], [ {fallback}, %c_skip_{id} ]"#
            )
            .unwrap();
        } else {
            writeln!(
                self.body,
                "  {value} = call {return_type} @{symbol}({operands})"
            )
            .unwrap();
        }
        let Some(result) = result else {
            return value;
        };
        let record = Type::Record(result.record);
        let mut aggregate = format!("%c_result_{id}");
        self.insert_field(
            record,
            "zeroinitializer",
            result.returned,
            &value,
            &aggregate,
        );
        for length in &result.lengths {
            let index = length.parameter;
            let observed = format!("%c_written_{id}_{index}");
            writeln!(
                self.body,
                "  {observed} = load i64, ptr %c_count_{id}_{index}"
            )
            .unwrap();
            let next = format!("%c_result_{id}_{index}");
            self.insert_field(record, &aggregate, length.field, &observed, &next);
            aggregate = next;
        }
        aggregate
    }

    fn validation_plan(&mut self, id: Id, validation: &FileValidation, layout: &str) -> String {
        let ty = llvm_type(fold_state_type(self.graph, validation.state));
        if let Some(enabled) = validation.enabled {
            let enabled = self.expression(enabled);
            writeln!(self.body,
                "  br i1 {enabled}, label %validation_init_{id}, label %validation_skip_{id}\nvalidation_init_{id}:").unwrap();
        }
        let initial = self.expression(validation.initial);
        writeln!(self.body,
            "  %validator_{id} = getelementptr {layout}, ptr %fold_state_{id}, i32 0, i32 1\n  store {ty} {initial}, ptr %validator_{id}").unwrap();
        let enabled = format!("@mizume.transform.validated.{id}");
        if validation.enabled.is_some() {
            writeln!(self.body,
                "  br label %validation_ready_{id}\nvalidation_skip_{id}:\n  br label %validation_ready_{id}\nvalidation_ready_{id}:\n  %validation_plan_{id} = phi ptr [ {enabled}, %validation_init_{id} ], [ @mizume.transform.plan.{id}, %validation_skip_{id} ]").unwrap();
            format!("%validation_plan_{id}")
        } else {
            enabled
        }
    }

    fn input_path(
        &mut self,
        label: &str,
        value: &str,
        stdin_max_bytes: Option<u32>,
    ) -> (String, String) {
        let path_type = llvm_type(Type::Path);
        writeln!(self.body,
            "  %{label}_path = extractvalue {path_type} {value}, 0\n  %{label}_budget = extractvalue {path_type} {value}, 1"
        ).unwrap();
        let Some(maximum) = stdin_max_bytes else {
            return (format!("%{label}_path"), format!("%{label}_budget"));
        };
        let stdin_budget = format!("{label}_stdin_budget");
        entry::allocate_budget(&mut self.allocas, &stdin_budget, false);
        entry::initialize_budget(
            &mut self.body,
            &stdin_budget,
            u64::from(maximum),
            None,
            "null",
        );
        writeln!(
            self.body,
            r#"  %{label}_dash = call i32 @mizume_path_is_dash(ptr %{label}_path)
  %{label}_stdin = icmp ne i32 %{label}_dash, 0
  %{label}_source = select i1 %{label}_stdin, ptr null, ptr %{label}_path
  %{label}_limit = select i1 %{label}_stdin, ptr %{label}_stdin_budget, ptr %{label}_budget"#
        )
        .unwrap();
        (format!("%{label}_source"), format!("%{label}_limit"))
    }

    fn output_path(&mut self, id: Id, path: Id, stdout_on_dash: bool) -> String {
        let path_ty = llvm_type(Type::Path);
        let destination = self.expression(path);
        writeln!(
            self.body,
            "  %file_destination_{id} = extractvalue {path_ty} {destination}, 0"
        )
        .unwrap();
        if stdout_on_dash {
            writeln!(self.body, r#"  %destination_dash_{id} = call i32 @mizume_path_is_dash(ptr %file_destination_{id})
  %use_stdout_{id} = icmp ne i32 %destination_dash_{id}, 0
  %fold_destination_{id} = select i1 %use_stdout_{id}, ptr null, ptr %file_destination_{id}"#).unwrap();
            format!("%fold_destination_{id}")
        } else {
            format!("%file_destination_{id}")
        }
    }

    fn save_published_output(
        &mut self,
        id: Id,
        status: Option<Id>,
        stdout_used: Option<Id>,
        counts: Option<(&LineCounts, &str)>,
    ) {
        if stdout_used.is_none() && counts.is_none() {
            return;
        }
        if status.is_some() {
            writeln!(
                self.body,
                "  br i1 %file_ok_{id}, label %save_output_{id}, label %output_done_{id}\nsave_output_{id}:"
            )
            .unwrap();
        }
        if let Some(binding) = stdout_used {
            writeln!(
                self.body,
                "  store i1 %use_stdout_{id}, ptr %slot_{binding}"
            )
            .unwrap();
        }
        if let Some((counts, address)) = counts {
            writeln!(
                self.body,
                "  %row_counts_{id} = load {{ i64, i64 }}, ptr {address}"
            )
            .unwrap();
            for (index, binding) in [counts.kept, counts.skipped].into_iter().enumerate() {
                writeln!(self.body,
                    "  %line_count_{id}_{index} = extractvalue {{ i64, i64 }} %row_counts_{id}, {index}\n  store i64 %line_count_{id}_{index}, ptr %slot_{binding}"
                ).unwrap();
            }
        }
        if status.is_some() {
            writeln!(self.body, "  br label %output_done_{id}\noutput_done_{id}:").unwrap();
        }
    }

    fn read_fold_result(
        &mut self,
        id: Id,
        ty: &str,
        initial: &str,
        status: Option<Id>,
        observed: Option<Id>,
    ) {
        if let Some(binding) = status {
            writeln!(self.body,
                "  %file_ok_{id} = icmp eq i32 %file_status_{id}, 0\n  %fold_result_{id} = load {ty}, ptr %fold_state_{id}"
            ).unwrap();
            let public_status = if let Some(observed) = observed {
                writeln!(self.body,
                    "  %rejected_{id} = icmp eq i32 %file_status_{id}, {LINE_REJECTED}\n  %public_status_{id} = select i1 %rejected_{id}, i32 {LINE_DATA_ERROR}, i32 %file_status_{id}\n  br i1 %rejected_{id}, label %save_rejection_{id}, label %rejection_done_{id}\nsave_rejection_{id}:\n  store {ty} %fold_result_{id}, ptr %slot_{observed}\n  br label %rejection_done_{id}\nrejection_done_{id}:"
                ).unwrap();
                format!("%public_status_{id}")
            } else {
                format!("%file_status_{id}")
            };
            writeln!(self.body,
                "  store i32 {public_status}, ptr %slot_{binding}\n  %v_{id} = select i1 %file_ok_{id}, {ty} %fold_result_{id}, {ty} {initial}"
            ).unwrap();
        } else {
            writeln!(self.body, "  %v_{id} = load {ty}, ptr %fold_state_{id}").unwrap();
        }
    }

    fn line_index_value(&self, binding: Id) -> String {
        match &self.graph.nodes[&binding] {
            Node::LineIndexBinding { .. } => format!("%line_index_{binding}"),
            Node::Parameter {
                ty: Type::LineIndexView(_),
                ..
            } => format!("%param_{binding}"),
            _ => unreachable!("validated line index"),
        }
    }

    fn bound_value(&mut self, binding: Id, name: Arguments<'_>) -> String {
        match self.graph.nodes[&binding] {
            Node::LineIndexBinding { .. } => self.line_index_value(binding),
            Node::Parameter { .. } => format!("%param_{binding}"),
            Node::Let { ty, .. } => {
                let ty = llvm_type(ty);
                writeln!(self.body, "  %{name} = load {ty}, ptr %slot_{binding}").unwrap();
                format!("%{name}")
            }
            _ => unreachable!("validated scalar binding"),
        }
    }

    fn policy_path(&mut self, id: Id) -> String {
        let mut next = 0;
        let path = llvm_type(Type::Path);
        fold_path_decision(
            self.graph,
            id,
            |binding| format!("%param_{binding}"),
            |guard, yes, no| {
                let chosen = format!("%path_{id}_{next}");
                next += 1;
                writeln!(
                    self.body,
                    "  {chosen} = select i1 %param_{guard}, {path} {yes}, {path} {no}"
                )
                .unwrap();
                chosen
            },
        )
        .expect("checked file policy path")
    }

    fn expression(&mut self, id: Id) -> String {
        if let Some(bit) = self.probes.and_then(|probes| probes.get(&id)) {
            writeln!(self.body,
                "  %coverage_before_{id} = load i64, ptr @mizume.coverage\n  %coverage_after_{id} = or i64 %coverage_before_{id}, {bit}\n  store i64 %coverage_after_{id}, ptr @mizume.coverage"
            ).unwrap();
        }
        match &self.graph.nodes[&id] {
            Node::SumValue {
                sum,
                variant,
                payload,
            } => self.sum_value(id, *sum, *variant, *payload),
            Node::MatchSum {
                sum,
                value,
                returns,
                arms,
            } => self.match_sum(id, *sum, *value, *returns, arms),
            Node::RecordValue { record, fields } => {
                return self.record_value(id, *record, fields, None);
            }
            Node::RecordUpdate {
                record,
                base,
                fields,
            } => {
                return self.record_value(id, *record, fields, Some(*base));
            }
            Node::RecordGet { value, field } => {
                let layout = self.fields[field];
                let value = self.expression(*value);
                writeln!(
                    self.body,
                    "  %v_{id} = extractvalue {} {value}, {}",
                    llvm_type(Type::Record(layout.record)),
                    layout.index
                )
                .unwrap();
            }
            Node::Size { value } => return value.to_string(),
            Node::F64 { value } => {
                return scalar_literal(self.graph, Literal::F64 { f64: *value });
            }
            Node::SizeLowI32 { value } => {
                let size = self.expression(*value);
                writeln!(self.body, "  %v_{id} = trunc i64 {size} to i32").unwrap();
            }
            Node::I64FromSizeBits { value } | Node::SizeFromI64Bits { value } => {
                return self.expression(*value);
            }
            Node::SizeFromU32 { value } => {
                let word = self.expression(*value);
                writeln!(self.body, "  %v_{id} = zext i32 {word} to i64").unwrap();
            }
            Node::ByteViewLiteral { bytes } => {
                return format!("{{ ptr @mizume.bytes.literal.{id}, i64 {} }}", bytes.len());
            }
            Node::ViewLen { view } => {
                let view = self.expression(*view);
                writeln!(
                    self.body,
                    "  %v_{id} = extractvalue {{ ptr, i64 }} {view}, 1"
                )
                .unwrap();
            }
            Node::ViewByte { view, index } => self.read_view(id, *view, *index, None),
            Node::ViewSlice { view, start, end } => {
                let view = self.expression(*view);
                let start = self.expression(*start);
                let end = self.expression(*end);
                writeln!(
                    self.body,
                    r#"  %slice_data_{id} = extractvalue {{ ptr, i64 }} {view}, 0
  %slice_bound_{id} = extractvalue {{ ptr, i64 }} {view}, 1
  %slice_ordered_{id} = icmp ule i64 {start}, {end}
  %slice_inside_{id} = icmp ule i64 {end}, %slice_bound_{id}
  %slice_valid_{id} = and i1 %slice_ordered_{id}, %slice_inside_{id}
  %slice_offset_{id} = select i1 %slice_valid_{id}, i64 {start}, i64 0
  %slice_pointer_{id} = getelementptr i8, ptr %slice_data_{id}, i64 %slice_offset_{id}
  %slice_selected_{id} = select i1 %slice_valid_{id}, ptr %slice_pointer_{id}, ptr null
  %slice_count_{id} = sub i64 {end}, {start}
  %slice_length_{id} = select i1 %slice_valid_{id}, i64 %slice_count_{id}, i64 0
  %slice_{id} = insertvalue {{ ptr, i64 }} poison, ptr %slice_selected_{id}, 0
  %v_{id} = insertvalue {{ ptr, i64 }} %slice_{id}, i64 %slice_length_{id}, 1"#
                )
                .unwrap();
            }
            Node::ViewU32Le {
                view,
                index,
                on_short,
            } => self.read_view(id, *view, *index, Some((WordFormat::U32Le, *on_short))),
            Node::ViewWord {
                view,
                index,
                format,
                on_short,
            } => self.read_view(id, *view, *index, Some((*format, *on_short))),
            Node::ViewTrimWhere { view, .. } => {
                let view = self.expression(*view);
                writeln!(
                    self.body,
                    "  %v_{id} = call {{ ptr, i64 }} @mizume.view_trim.{id}({{ ptr, i64 }} {view})"
                )
                .unwrap();
            }
            Node::ViewFind { view, start, .. } | Node::ViewFindWhere { view, start, .. } => {
                let view = self.expression(*view);
                let start = self.expression(*start);
                writeln!(
                    self.body,
                    "  %v_{id} = call i64 @mizume.view_find.{id}({{ ptr, i64 }} {view}, i64 {start})"
                )
                .unwrap();
            }
            Node::ViewCompare { left, right } => {
                let left = self.expression(*left);
                let right = self.expression(*right);
                writeln!(self.body,
                    "  %v_{id} = call i32 @mizume.view_compare({{ ptr, i64 }} {left}, {{ ptr, i64 }} {right})"
                ).unwrap();
            }
            Node::ViewEqual { left, right, range } => {
                let left = self.expression(*left);
                let right = self.expression(*right);
                let (function, bounds) = if let Some(range) = range {
                    let left_offset = self.expression(range.left_offset);
                    let right_offset = self.expression(range.right_offset);
                    let length = self.expression(range.length);
                    (
                        "view_equal_range",
                        format!(", i64 {left_offset}, i64 {right_offset}, i64 {length}"),
                    )
                } else {
                    ("view_equal", String::new())
                };
                writeln!(
                    self.body,
                    "  %v_{id} = call i1 @mizume.{function}({{ ptr, i64 }} {left}, {{ ptr, i64 }} {right}{bounds})"
                )
                .unwrap();
            }
            Node::ViewWriteByte { view, index, value } => {
                self.write_view_byte(id, *view, *index, *value)
            }
            Node::ViewCopy {
                source,
                output,
                offset,
            } => self.copy_view(id, *source, *output, *offset),
            Node::I32Table {
                index,
                values,
                default,
            } => return self.immutable_lookup(id, *index, values, *default),
            Node::Choose { variant, .. } => {
                return self
                    .graph
                    .choice_variant(*variant)
                    .expect("checked variant")
                    .2
                    .to_string();
            }
            Node::ChoiceIs { value, variant, .. } => {
                let value = self.expression(*value);
                let (_, _, code) = self
                    .graph
                    .choice_variant(*variant)
                    .expect("checked variant");
                writeln!(self.body, "  %v_{id} = icmp eq i32 {value}, {code}").unwrap();
            }
            Node::ChoiceFromCode {
                value,
                choice,
                fallback,
            } => {
                let codes: BTreeMap<_, _> = self
                    .graph
                    .choice_variants(*choice)
                    .expect("checked choice type")
                    .iter()
                    .map(|&variant| {
                        let (_, _, code) =
                            self.graph.choice_variant(variant).expect("checked variant");
                        (code, variant)
                    })
                    .collect();
                let already_valid = match &self.graph.nodes[value] {
                    Node::I32Table {
                        values, default, ..
                    } => {
                        codes.contains_key(default)
                            && values.iter().all(|value| codes.contains_key(value))
                    }
                    _ => false,
                };
                let value = self.expression(*value);
                if already_valid {
                    return value;
                }
                let mut matched = "false".to_owned();
                for (code, variant) in codes {
                    let next = format!("%choice_match_{id}_{variant}");
                    writeln!(self.body, "  %choice_case_{id}_{variant} = icmp eq i32 {value}, {code}\n  {next} = or i1 {matched}, %choice_case_{id}_{variant}").unwrap();
                    matched = next;
                }
                let (_, _, fallback) = self
                    .graph
                    .choice_variant(*fallback)
                    .expect("checked fallback");
                writeln!(
                    self.body,
                    "  %v_{id} = select i1 {matched}, i32 {value}, i32 {fallback}"
                )
                .unwrap();
            }
            Node::ChoiceCode { value } => return self.expression(*value),
            Node::I32 { value } => return value.to_string(),
            Node::I64 { value } => return value.to_string(),
            Node::Bool { value } => return value.to_string(),
            Node::PolicyPath(_) => return self.policy_path(id),
            Node::Read { binding } => {
                return self.bound_value(*binding, format_args!("v_{id}"));
            }
            Node::LoadElement {
                array,
                index,
                otherwise,
            } => {
                let absent = otherwise.map(|_| format!("load_absent_{id}"));
                let ty = self.checked_element(id, *array, *index, absent.as_deref());
                if let Some(fallback) = otherwise {
                    writeln!(self.allocas, "  %array_value_{id} = alloca {ty}").unwrap();
                    writeln!(
                        self.body,
                        r#"  %found_{id} = load {ty}, ptr %element_{id}
  store {ty} %found_{id}, ptr %array_value_{id}
  br label %load_done_{id}
load_absent_{id}:"#
                    )
                    .unwrap();
                    let value = self.expression(*fallback);
                    writeln!(
                        self.body,
                        r#"  store {ty} {value}, ptr %array_value_{id}
  br label %load_done_{id}
load_done_{id}:
  %v_{id} = load {ty}, ptr %array_value_{id}"#
                    )
                    .unwrap();
                } else {
                    writeln!(self.body, "  %v_{id} = load {ty}, ptr %element_{id}").unwrap();
                }
            }
            Node::ArrayLen { array } => return self.array_layout(*array).1.to_string(),
            Node::ByteLen { buffer } => {
                self.load_buffer(id, *buffer);
                writeln!(
                    self.body,
                    "  %v_{id} = call i32 @mizume_bytes_len(ptr %bytes_{id})"
                )
                .unwrap();
            }
            Node::SealBytes { buffer } => {
                self.load_buffer(id, *buffer);
                // The caller now owns these bytes. The callee still drops its other buffers.
                writeln!(self.body, "  store ptr null, ptr %buffer_{buffer}").unwrap();
                return format!("%bytes_{id}");
            }
            Node::BufferView { buffer, .. } => {
                self.load_buffer(id, *buffer);
                emit_buffer_view(&mut self.body, &format!("%bytes_{id}"), &format!("%v_{id}"));
            }
            Node::ByteAt { buffer, index } => {
                let index = self.expression(*index);
                self.load_buffer(id, *buffer);
                writeln!(
                    self.body,
                    "  %v_{id} = call i32 @mizume_bytes_at(ptr %bytes_{id}, i32 {index})"
                )
                .unwrap();
            }
            Node::FoldView {
                view,
                initial,
                state,
                ..
            } => {
                let view = self.expression(*view);
                let initial = self.expression(*initial);
                let ty = llvm_type(fold_state_type(self.graph, *state));
                writeln!(
                    self.body,
                    "  %v_{id} = call {ty} @mizume.view.fold.{id}({{ ptr, i64 }} {view}, {ty} {initial})"
                )
                .unwrap();
            }
            Node::LineIndexFlag { index, key } => {
                let key = self.expression(*key);
                let view = llvm_type(Type::ByteView);
                let index = self.line_index_value(*index);
                writeln!(self.body, r#"  %index_key_data_{id} = extractvalue {view} {key}, 0
  %index_key_length_{id} = extractvalue {view} {key}, 1
  %v_{id} = call i32 @mizume_line_index_find(ptr {index}, ptr %index_key_data_{id}, i64 %index_key_length_{id})"#).unwrap();
            }
            Node::FoldFile {
                path,
                stdin_max_bytes,
                initial,
                state,
                max_buffer_bytes,
                status,
                output,
                line,
                block,
                ..
            } => {
                let path = self.expression(*path);
                let initial = self.expression(*initial);
                let max_buffer_bytes = self
                    .file_fold
                    .buffer_cap
                    .map_or(*max_buffer_bytes, |host| host.min(*max_buffer_bytes));
                let schedule = self
                    .file_fold
                    .parallel
                    .filter(|plan| plan.folds.contains_key(&id))
                    .map_or_else(
                        || "null".to_owned(),
                        |_| format!("@mizume.fold.schedule.{id}"),
                    );
                let state_ty = llvm_type(fold_state_type(self.graph, *state));
                let validation = output
                    .as_ref()
                    .and_then(|output| output.validation.as_ref());
                let context = line
                    .as_ref()
                    .map(|line| LineContext::new(self.graph, &state_ty, line));
                let storage = validation.map_or_else(
                    || {
                        context
                            .as_ref()
                            .map_or_else(|| state_ty.to_string(), |context| context.storage.clone())
                    },
                    |stage| validation_layout(self.graph, *state, stage.state),
                );
                writeln!(self.allocas, "  %fold_state_{id} = alloca {storage}").unwrap();
                writeln!(
                    self.body,
                    "  store {state_ty} {initial}, ptr %fold_state_{id}"
                )
                .unwrap();
                let (source, budget) =
                    self.input_path(&format!("file_{id}"), &path, *stdin_max_bytes);
                if let Some(context) = &context {
                    context.store(self, id);
                }
                let boundary = if line.as_ref().is_some_and(|line| line.boundary.is_some()) {
                    format!("@mizume.boundary.{id}")
                } else {
                    "null".to_owned()
                };
                let args = format!(
                    "ptr {source}, ptr {budget}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, ptr {schedule}"
                );
                let counts = output
                    .as_ref()
                    .and_then(|output| output.line_counts.as_ref());
                let counts_address = if counts.is_some() {
                    writeln!(self.allocas, "  %line_counts_{id} = alloca {{ i64, i64 }}").unwrap();
                    format!("%line_counts_{id}")
                } else {
                    "null".to_owned()
                };
                let (operation, operands) = if let Some(block) = block {
                    let (sink, plan, before, after) = if let Some(output) = output {
                        let sink = output.path.map_or_else(
                            || "null".into(),
                            |path| self.output_path(id, path, false),
                        );
                        let [before, after] = [
                            ("before", output.copy_prefix),
                            ("after", output.copy_suffix),
                        ]
                        .map(|(end, buffer)| {
                            let Some(buffer) = buffer else {
                                return "null".to_owned();
                            };
                            let address = format!("%copy_buffer_{id}_{end}");
                            writeln!(self.body, "  {address} = load ptr, ptr %buffer_{buffer}")
                                .unwrap();
                            address
                        });
                        (sink, format!("@mizume.block.copy.{id}"), before, after)
                    } else {
                        ("null".into(), "null".into(), "null".into(), "null".into())
                    };
                    let (width, request) = if let Some(request) = &block.request {
                        (request.fragment_bytes, format!("@mizume.fold.request.{id}"))
                    } else {
                        (block.width.expect("checked fixed width"), "null".to_owned())
                    };
                    let args = format!(
                        "ptr {source}, ptr {budget}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, i32 {width}, i32 {}, i32 {}, ptr {sink}, ptr {plan}, ptr {request}, ptr {before}, ptr {after}",
                        block.prefix_bytes.unwrap_or(0),
                        u8::from(status.is_none()),
                    );
                    ("mizume_file_blocks", args)
                } else if let Some(output) = output {
                    let sink = output.path.map_or_else(
                        || "null".into(),
                        |path| self.output_path(id, path, output.stdout_on_dash),
                    );
                    let exit_on_failure = u8::from(status.is_none());
                    if let Some(line) = line {
                        let reader = format!(
                            "ptr {source}, ptr {budget}, ptr %fold_state_{id}, i32 {max_buffer_bytes}, i32 {}, ptr {sink}, ptr @mizume.select.plan.{id}",
                            line.max_bytes,
                        );
                        let history = u8::from(line.previous.is_some());
                        if let Some(count_keys) = &output.count_keys {
                            let arguments = format!(
                                "{reader}, ptr @mizume.key.render.{id}, ptr {boundary}, i32 {exit_on_failure}, i32 {history}, i32 {}, i32 {}",
                                count_keys.max_keys, count_keys.max_key_bytes,
                            );
                            ("mizume_file_count_line_keys", arguments)
                        } else {
                            let enabled = if let Some(condition) = output.stdout_when {
                                let condition = self.expression(condition);
                                writeln!(
                                    self.body,
                                    "  %stdout_enabled_{id} = zext i1 {condition} to i32"
                                )
                                .unwrap();
                                format!("%stdout_enabled_{id}")
                            } else {
                                "1".to_owned()
                            };
                            let arguments = format!(
                                "{reader}, ptr {counts_address}, ptr {boundary}, i32 {exit_on_failure}, i32 {history}, i32 {enabled}"
                            );
                            ("mizume_file_select_lines", arguments)
                        }
                    } else {
                        let plan = if let Some(validation) = validation {
                            self.validation_plan(id, validation, &storage)
                        } else {
                            format!("@mizume.transform.plan.{id}")
                        };
                        let arguments = format!(
                            "ptr {source}, ptr {budget}, ptr %fold_state_{id}, i32 {max_buffer_bytes}, ptr {sink}, ptr {plan}, i32 {exit_on_failure}",
                        );
                        ("mizume_file_transform", arguments)
                    }
                } else if let Some(line) = line {
                    (
                        "mizume_file_lines",
                        format!(
                            "ptr {source}, ptr {budget}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, i32 {}, ptr {boundary}, i32 {}, i32 {}",
                            line.max_bytes,
                            u8::from(status.is_none()),
                            u8::from(line.previous.is_some()),
                        ),
                    )
                } else {
                    ("mizume_file_fold_status", args)
                };
                let collection = line.as_ref().and_then(|line| line.collect_index.as_ref());
                if collection.is_some() {
                    writeln!(self.body, r#"  %index_read_status_{id} = call i32 @{operation}({operands})
  %index_read_ok_{id} = icmp eq i32 %index_read_status_{id}, 0
  br i1 %index_read_ok_{id}, label %seal_index_{id}, label %skip_seal_{id}
seal_index_{id}:
  %seal_status_{id} = call i32 @mizume.finish.index.{id}(ptr %fold_state_{id})
  br label %index_status_{id}
skip_seal_{id}:
  br label %index_status_{id}
index_status_{id}:
  %file_status_{id} = phi i32 [ %seal_status_{id}, %seal_index_{id} ], [ %index_read_status_{id}, %skip_seal_{id} ]"#).unwrap();
                } else if status.is_some() {
                    writeln!(
                        self.body,
                        "  %file_status_{id} = call i32 @{operation}({operands})"
                    )
                    .unwrap();
                } else if output.is_some() || line.is_some() || block.is_some() {
                    writeln!(self.body, "  call i32 @{operation}({operands})").unwrap();
                } else {
                    writeln!(self.body, "  call void @mizume_file_fold({operands})").unwrap();
                }
                self.read_fold_result(
                    id,
                    &state_ty,
                    &initial,
                    *status,
                    output
                        .as_ref()
                        .and_then(|output| output.rejected_state)
                        .or_else(|| collection.and_then(|collection| collection.rejected_state)),
                );
                self.save_published_output(
                    id,
                    *status,
                    output.as_ref().and_then(|output| output.stdout_used),
                    counts.map(|counts| (counts, counts_address.as_str())),
                );
            }
            Node::FoldLinePair {
                left,
                right,
                order,
                captures,
                initial,
                state,
                max_buffer_bytes,
                max_line_bytes,
                status,
                output,
                ..
            } => {
                let history =
                    u8::from(left.previous.is_some()) | (u8::from(right.previous.is_some()) << 1);
                let ensure_lf = u8::from(output.as_ref().is_some_and(|output| output.ensure_lf));
                let left_path = self.expression(left.path);
                let right_path = self.expression(right.path);
                let initial = self.expression(*initial);
                let state_type = llvm_type(fold_state_type(self.graph, *state));
                let capacity = self
                    .file_fold
                    .buffer_cap
                    .map_or(*max_buffer_bytes, |host| host.min(*max_buffer_bytes));
                let exits = u8::from(status.is_none());
                let writing = u8::from(output.is_some());
                let context = file_folds::PairContext::new(
                    self.graph,
                    &state_type,
                    left,
                    right,
                    order.as_ref(),
                    captures,
                );
                writeln!(
                    self.allocas,
                    "  %fold_state_{id} = alloca {}",
                    context.storage
                )
                .unwrap();
                let (left_source, left_budget) =
                    self.input_path(&format!("left_file_{id}"), &left_path, left.stdin_max_bytes);
                let (right_source, right_budget) = self.input_path(
                    &format!("right_file_{id}"),
                    &right_path,
                    right.stdin_max_bytes,
                );
                let (destination, output_limit) = if let Some(output) = output {
                    (
                        self.output_path(id, output.path, output.stdout_on_dash),
                        output.max_bytes,
                    )
                } else {
                    ("null".to_owned(), 0)
                };
                context.initialize(self, id);
                writeln!(self.body,
                    "  store {state_type} {initial}, ptr %fold_state_{id}\n  %file_status_{id} = call i32 @mizume_file_line_pair(ptr {left_source}, ptr {left_budget}, ptr {right_source}, ptr {right_budget}, ptr %fold_state_{id}, ptr @mizume.line_pair.step.{id}, i32 {capacity}, i32 {max_line_bytes}, i32 {exits}, ptr {destination}, i64 {output_limit}, i32 {history}, i32 {ensure_lf}, i32 {writing})"
                ).unwrap();
                self.read_fold_result(
                    id,
                    &state_type,
                    &initial,
                    *status,
                    output.as_ref().and_then(|output| output.rejected_state),
                );
                self.save_published_output(
                    id,
                    *status,
                    output.as_ref().and_then(|output| output.stdout_used),
                    None,
                );
            }
            Node::IfValue {
                condition,
                when_true,
                when_false,
                returns,
            } => {
                let condition = self.expression(*condition);
                let ty = llvm_type(*returns);
                writeln!(self.body,
                    "  br i1 {condition}, label %value_true_{id}, label %value_false_{id}\nvalue_true_{id}:"
                ).unwrap();
                let yes = self.expression(*when_true);
                writeln!(self.body,
                    "  br label %value_true_edge_{id}\nvalue_true_edge_{id}:\n  br label %value_join_{id}\nvalue_false_{id}:"
                ).unwrap();
                let no = self.expression(*when_false);
                writeln!(self.body,
                    "  br label %value_false_edge_{id}\nvalue_false_edge_{id}:\n  br label %value_join_{id}\nvalue_join_{id}:\n  %v_{id} = phi {ty} [ {yes}, %value_true_edge_{id} ], [ {no}, %value_false_edge_{id} ]"
                ).unwrap();
            }
            Node::IntegerDivision {
                operation,
                dividend,
                divisor,
                otherwise,
                ty,
            } => {
                use crate::model::DivisionOperation::{Quotient, Remainder};

                let dividend = self.expression(*dividend);
                let divisor = self.expression(*divisor);
                let signed_minimum = ty.signed_minimum();
                let ty = llvm_type(*ty);
                let zero = format!("%divisor_zero_{id}");
                writeln!(self.body, "  {zero} = icmp eq {ty} {divisor}, 0").unwrap();
                let invalid = if let Some(minimum) = signed_minimum {
                    writeln!(self.body,
                        "  %minimum_{id} = icmp eq {ty} {dividend}, {minimum}\n  %minus_one_{id} = icmp eq {ty} {divisor}, -1\n  %division_overflow_{id} = and i1 %minimum_{id}, %minus_one_{id}\n  %division_invalid_{id} = or i1 {zero}, %division_overflow_{id}"
                    ).unwrap();
                    format!("%division_invalid_{id}")
                } else {
                    zero
                };
                let instruction = match (signed_minimum.is_some(), operation) {
                    (true, Quotient) => "sdiv",
                    (true, Remainder) => "srem",
                    (false, Quotient) => "udiv",
                    (false, Remainder) => "urem",
                };
                writeln!(self.body,
                    "  br i1 {invalid}, label %division_fallback_{id}, label %division_valid_{id}\ndivision_valid_{id}:\n  %divided_{id} = {instruction} {ty} {dividend}, {divisor}\n  br label %division_join_{id}\ndivision_fallback_{id}:"
                ).unwrap();
                let fallback = self.expression(*otherwise);
                writeln!(self.body,
                    "  br label %division_fallback_edge_{id}\ndivision_fallback_edge_{id}:\n  br label %division_join_{id}\ndivision_join_{id}:\n  %v_{id} = phi {ty} [ %divided_{id}, %division_valid_{id} ], [ {fallback}, %division_fallback_edge_{id} ]"
                ).unwrap();
            }
            Node::Binary { op, left, right } => {
                let left = self.expression(*left);
                let mut right = self.expression(*right);
                let instruction = match op {
                    Operator::SizeAdd | Operator::I64Add | Operator::Add => "add",
                    Operator::SizeSubtract | Operator::I64Subtract | Operator::Subtract => "sub",
                    Operator::SizeLessThan => "icmp ult",
                    Operator::Multiply | Operator::I64Multiply | Operator::SizeMultiply => "mul",
                    Operator::BitXor => "xor",
                    Operator::LogicalShiftRight | Operator::SizeShiftRight => {
                        let ty = llvm_type(op.operand());
                        let mask = if *op == Operator::SizeShiftRight {
                            63
                        } else {
                            31
                        };
                        writeln!(self.body, "  %shift_{id} = and {ty} {right}, {mask}").unwrap();
                        right = format!("%shift_{id}");
                        "lshr"
                    }
                    Operator::RotateLeft => {
                        writeln!(self.body, "  %v_{id} = call i32 @llvm.fshl.i32(i32 {left}, i32 {left}, i32 {right})").unwrap();
                        return format!("%v_{id}");
                    }
                    Operator::LessThan | Operator::I64LessThan => "icmp slt",
                    Operator::Equal | Operator::I64Equal | Operator::SizeEqual => "icmp eq",
                    Operator::F64Add => "fadd",
                    Operator::F64Multiply => "fmul",
                    Operator::F64Equal => "fcmp oeq",
                    Operator::BitAnd | Operator::And => "and",
                    Operator::Or => "or",
                };
                writeln!(
                    self.body,
                    "  %v_{id} = {instruction} {} {left}, {right}",
                    llvm_type(op.operand())
                )
                .unwrap();
            }
            Node::Call { function, args } => {
                let Node::Function {
                    params, returns, ..
                } = &self.graph.nodes[function]
                else {
                    unreachable!("calls were validated")
                };
                let invocation = args.invocation(params).expect("validated call bindings");
                let values = invocation
                    .evaluate(|arg| Ok::<_, std::convert::Infallible>(self.expression(arg)))
                    .unwrap();
                let mut operands = String::new();
                for (value, &param) in values.iter().zip(params) {
                    let Node::Parameter { ty, .. } = self.graph.nodes[&param] else {
                        unreachable!("parameters were validated")
                    };
                    if !operands.is_empty() {
                        operands.push_str(", ");
                    }
                    write!(operands, "{} {value}", llvm_type(ty)).unwrap();
                }
                let (prefix, target) = call_symbol(id, *function, self.fold_lookup_calls);
                writeln!(
                    self.body,
                    "  %v_{id} = call {} @{prefix}.{target}({operands})",
                    llvm_type(*returns)
                )
                .unwrap();
            }
            Node::UnsafeCCall {
                import,
                args,
                scope,
            } => {
                return self.call_c(id, *import, args, *scope);
            }
            _ => unreachable!("buildable expressions were validated"),
        }
        format!("%v_{id}")
    }
}

#[cfg(all(
    test,
    any(
        all(
            target_os = "macos",
            any(target_arch = "aarch64", target_arch = "x86_64")
        ),
        all(
            target_os = "linux",
            any(target_arch = "aarch64", target_arch = "x86_64"),
            target_env = "gnu"
        )
    )
))]
mod tests;
