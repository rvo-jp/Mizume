use crate::{
    check::Buildable,
    entry,
    model::{
        CArgument, CLengthEncoding, CSignatureRef, FieldValue, Graph, Id, Literal, Node, Operator,
        Type,
    },
    native::{FoldPlan, fold_lookup, fold_parallel},
};
use std::{
    borrow::Cow,
    collections::BTreeMap,
    fmt::{Arguments, Write},
};

const VIEW_EQUAL: &str = r#"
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
"#;

pub fn llvm(program: &Buildable<'_>, folds: Option<&FoldPlan>) -> String {
    let graph = program.graph();
    let mut module = String::new();
    entry::emit(&mut module, program);
    declare_imports(graph, program.imports().iter().copied(), &mut module);
    let lookups = folds.and_then(|plans| plans.lookup.as_ref());
    let parallel = folds.and_then(|plans| plans.parallel.as_ref());
    functions(
        graph,
        program.nodes(),
        program.nodes(),
        &mut module,
        None,
        FileFoldCode {
            buffer_cap: program.fold_buffer_cap(),
            parallel,
        },
        lookups,
    );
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
    module
}

pub(crate) fn functions<'a>(
    graph: &'a Graph,
    nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    record_nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    module: &mut String,
    probes: Option<&'a BTreeMap<Id, u64>>,
    fold_code: FileFoldCode<'_>,
    lookups: Option<&fold_lookup::Plan>,
) -> bool {
    module.push_str("declare i32 @llvm.fshl.i32(i32, i32, i32)\n");
    let fields = emit_record_types(graph, record_nodes, module);
    let mut uses_arrays = false;
    let mut uses_buffers = false;
    let mut compares_views = false;
    let mut uses_folds = false;
    for (id, node) in nodes {
        if matches!(node, Node::FoldFile { .. }) {
            emit_file_fold(graph, &fields, *id, node, lookups, module);
            uses_folds = true;
        }
        if !matches!(node, Node::Function { .. }) {
            continue;
        }
        let function = Function::emit(
            graph,
            &fields,
            probes,
            fold_code,
            node,
            format_args!("mizume.fn.{id}"),
            module,
        );
        uses_arrays |= !function.arrays.is_empty();
        uses_buffers |= !function.buffers.is_empty();
        compares_views |= function.compares_views;
    }
    if uses_folds {
        module.push_str("declare void @mizume_file_fold(ptr, ptr, ptr, ptr, i32, ptr)\n");
    }
    if let Some(plan) = fold_code.parallel {
        emit_fold_schedules(&fields, lookups, plan, module);
    }
    if uses_arrays {
        module.push_str(
            "declare ptr @malloc(i64)\ndeclare void @free(ptr)\ndeclare void @_Exit(i32) noreturn\n",
        );
    }
    if uses_buffers {
        module.push_str(concat!(
            "declare ptr @mizume_bytes_new(ptr, ptr, ptr)\n",
            "declare void @mizume_bytes_drop(ptr)\n",
            "declare i32 @mizume_bytes_len(ptr)\n",
            "declare ptr @mizume_bytes_data(ptr)\n",
            "declare void @mizume_bytes_truncate(ptr, i64)\n",
            "declare i32 @mizume_bytes_at(ptr, i32)\n",
            "declare void @mizume_bytes_append(ptr, i32)\n",
            "declare void @mizume_bytes_repeat(ptr, i32, i32)\n",
            "declare void @mizume_bytes_append_i32(ptr, i32)\n",
            "declare void @mizume_bytes_save(ptr, ptr)\n",
        ));
    }
    if compares_views {
        view_comparison_runtime(module);
    }
    compares_views
}

fn emit_file_fold(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    lookups: Option<&fold_lookup::Plan>,
    module: &mut String,
) {
    let Node::FoldFile {
        state,
        byte,
        update,
        ..
    } = *node
    else {
        unreachable!("only file fold callbacks are emitted here");
    };
    let ty = llvm_type(fold_state_type(graph, state));
    let mut update_code = Function::new(graph, fields, None, FileFoldCode::default());
    update_code.fold_lookup_calls = lookups.map(|plan| &plan.calls);
    let next_state = update_code.expression(update);
    module.push_str(&update_code.constants);
    writeln!(
        module,
        r#"
define internal void @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length) {{
entry:
  %seed = load {ty}, ptr %state_address
  br label %test
test:
  %offset = phi i64 [ 0, %entry ], [ %next, %advance ]
  %param_{state} = phi {ty} [ %seed, %entry ], [ {next_state}, %advance ]
  %remaining = icmp ult i64 %offset, %length
  br i1 %remaining, label %byte, label %done
byte:
  %address = getelementptr i8, ptr %data, i64 %offset
  %raw = load i8, ptr %address
  %param_{byte} = zext i8 %raw to i32
{update_body}  br label %advance
advance:
  %next = add i64 %offset, 1
  br label %test
done:
  store {ty} %param_{state}, ptr %state_address
  ret void
}}
"#,
        update_body = update_code.body
    )
    .unwrap();
}

fn emit_fold_schedules(
    fields: &BTreeMap<Id, FieldLayout>,
    lookups: Option<&fold_lookup::Plan>,
    plan: &fold_parallel::Plan,
    module: &mut String,
) {
    let mut uses_linear_join = false;
    for (&id, fold) in &plan.folds {
        let (words, columns) = match &fold.update {
            fold_parallel::Update::Independent(reducers) => {
                emit_independent_fold(id, fold.ty, fields, lookups, reducers, module)
            }
            fold_parallel::Update::Coupled { function, fields } => (
                emit_coupled_fold(id, fold.ty, *function, *fields, module),
                Vec::new(),
            ),
            fold_parallel::Update::Finite {
                function,
                fields,
                mode,
                reset_bit,
            } => (
                emit_finite_fold(id, fold.ty, *function, *fields, mode, *reset_bit, module),
                Vec::new(),
            ),
        };
        let column_ptr = if columns.is_empty() {
            "null".to_owned()
        } else {
            uses_linear_join = true;
            let name = format!("@mizume.fold.columns.{id}");
            let elements: Vec<_> = columns
                .iter()
                .flatten()
                .map(|&word| format!("i32 {}", word as i32))
                .collect();
            writeln!(
                module,
                "{name} = private constant [{} x i32] [{}]",
                elements.len(),
                elements.join(", ")
            )
            .unwrap();
            name
        };
        writeln!(
            module,
            "@mizume.fold.schedule.{id} = private constant {{ i32, i32, i32, i32, ptr, ptr, ptr }} {{ i32 {}, i32 {}, i32 {}, i32 {}, ptr {column_ptr}, ptr @mizume.fold.summary.{id}, ptr @mizume.fold.merge.{id} }}",
            plan.receipt.max_lanes, fold_parallel::MIN_LANE_BYTES, words, columns.len()
        ).unwrap();
    }
    if uses_linear_join {
        module.push_str("declare i32 @mizume_fold_linear(ptr, i32, i32, i64)\n");
    }
}

fn emit_independent_fold(
    id: Id,
    state: Type,
    fields: &BTreeMap<Id, FieldLayout>,
    lookups: Option<&fold_lookup::Plan>,
    reducers: &[fold_parallel::Reducer],
    module: &mut String,
) -> (usize, Vec<[u32; 32]>) {
    let mut columns = Vec::new();
    let mut updates = Vec::new();
    let ty = llvm_type(state);
    let mut merged_value = "%original".to_owned();
    writeln!(module,
        "define internal void @mizume.fold.merge.{id}(ptr %state, ptr %summary, i64 %length, ptr %powers) {{\nentry:\n  %original = load {ty}, ptr %state"
    ).unwrap();
    for (index, reducer) in reducers.iter().enumerate() {
        let slot = updates.len();
        let symbol = call_symbol(
            reducer.call,
            reducer.function,
            lookups.map(|plan| &plan.calls),
        );
        updates.push((symbol, "0".to_owned()));
        let field = reducer.field.map(|field| fields[&field].index);
        let previous = if let Some(field) = field {
            writeln!(
                module,
                "  %old{index} = extractvalue {ty} %original, {field}"
            )
            .unwrap();
            format!("%old{index}")
        } else {
            "%original".to_owned()
        };
        writeln!(
            module,
            "  %offset_ptr{index} = getelementptr i32, ptr %summary, i64 {slot}\n  %offset{index} = load i32, ptr %offset_ptr{index}"
        ).unwrap();
        let value = format!("%joined{index}");
        match reducer.join {
            fold_parallel::Join::Additive => {
                writeln!(module, "  {value} = add i32 {previous}, %offset{index}").unwrap();
            }
            fold_parallel::Join::ModularAffine => {
                let second_slot = updates.len();
                updates.push((symbol, "1".to_owned()));
                writeln!(module,
                    "  %second_ptr{index} = getelementptr i32, ptr %summary, i64 {second_slot}\n  %second{index} = load i32, ptr %second_ptr{index}\n  %scale{index} = sub i32 %second{index}, %offset{index}\n  %scaled{index} = mul i32 %scale{index}, {previous}\n  {value} = add i32 %scaled{index}, %offset{index}"
                ).unwrap();
            }
            fold_parallel::Join::LinearXor(matrix) => {
                let matrix_index = columns.len();
                columns.push(matrix);
                writeln!(module,
                    "  %advanced{index} = call i32 @mizume_fold_linear(ptr %powers, i32 {matrix_index}, i32 {previous}, i64 %length)\n  {value} = xor i32 %advanced{index}, %offset{index}"
                ).unwrap();
            }
        }
        if let Some(field) = field {
            let next = format!("%merged{index}");
            writeln!(
                module,
                "  {next} = insertvalue {ty} {merged_value}, i32 {value}, {field}"
            )
            .unwrap();
            merged_value = next;
        } else {
            merged_value = value;
        }
    }
    writeln!(
        module,
        "  store {ty} {merged_value}, ptr %state\n  ret void\n}}"
    )
    .unwrap();
    emit_fold_summary(id, Type::I32, 1, &[], None, &updates, module);
    (updates.len(), columns)
}

fn emit_coupled_fold(
    id: Id,
    state: Type,
    function: Id,
    fields: usize,
    module: &mut String,
) -> usize {
    let ty = llvm_type(state);
    writeln!(module,
        "define internal void @mizume.fold.merge.{id}(ptr %state, ptr %summary, i64 %length, ptr %powers) {{\nentry:\n  %original = load {ty}, ptr %state"
    ).unwrap();
    for field in 0..fields {
        writeln!(
            module,
            "  %old{field} = extractvalue {ty} %original, {field}"
        )
        .unwrap();
    }
    let mut record = "%original".to_owned();
    for row in 0..fields {
        writeln!(module,
            "  %origin_ptr{row} = getelementptr i32, ptr %summary, i64 {row}\n  %origin{row} = load i32, ptr %origin_ptr{row}"
        ).unwrap();
        let mut value = format!("%origin{row}");
        for column in 0..fields {
            let slot = (column + 1) * fields + row;
            let next = format!("%partial{row}_{column}");
            writeln!(module,
                "  %basis_ptr{row}_{column} = getelementptr i32, ptr %summary, i64 {slot}\n  %basis{row}_{column} = load i32, ptr %basis_ptr{row}_{column}\n  %scale{row}_{column} = sub i32 %basis{row}_{column}, %origin{row}\n  %product{row}_{column} = mul i32 %scale{row}_{column}, %old{column}\n  {next} = add i32 {value}, %product{row}_{column}"
            ).unwrap();
            value = next;
        }
        let next = format!("%merged{row}");
        writeln!(
            module,
            "  {next} = insertvalue {ty} {record}, i32 {value}, {row}"
        )
        .unwrap();
        record = next;
    }
    writeln!(module, "  store {ty} {record}, ptr %state\n  ret void\n}}").unwrap();
    let mut updates = vec![(("mizume.fn", function), "zeroinitializer".to_owned())];
    for active in 0..fields {
        let initial: Vec<_> = (0..fields)
            .map(|field| if field == active { "i32 1" } else { "i32 0" })
            .collect();
        updates.push((
            ("mizume.fn", function),
            format!("{{ {} }}", initial.join(", ")),
        ));
    }
    emit_fold_summary(id, state, fields, &[], None, &updates, module);
    updates.len() * fields
}

fn emit_finite_fold(
    id: Id,
    state: Type,
    function: Id,
    fields: usize,
    mode: &[usize],
    reset_bit: Option<usize>,
    module: &mut String,
) -> usize {
    let ty = llvm_type(state);
    writeln!(module,
        "define internal void @mizume.fold.merge.{id}(ptr %state, ptr %summary, i64 %length, ptr %powers) {{\nentry:\n  %original = load {ty}, ptr %state"
    ).unwrap();
    let mut mode_index = "0".to_owned();
    for (bit, &field) in mode.iter().enumerate() {
        writeln!(module,
            "  %flag{bit} = extractvalue {ty} %original, {field}\n  %bit{bit} = zext i1 %flag{bit} to i64\n  %shifted{bit} = shl i64 %bit{bit}, {bit}\n  %mode{bit} = or i64 {mode_index}, %shifted{bit}"
        ).unwrap();
        mode_index = format!("%mode{bit}");
    }
    writeln!(module,
        "  %start = mul i64 {mode_index}, {fields}\n  %selected = getelementptr i32, ptr %summary, i64 %start"
    ).unwrap();
    let mut record = "%original".to_owned();
    for field in 0..fields {
        writeln!(module,
            "  %part_ptr{field} = getelementptr i32, ptr %selected, i64 {field}\n  %part{field} = load i32, ptr %part_ptr{field}"
        ).unwrap();
        let field_ty = if mode.contains(&field) {
            writeln!(module, "  %joined{field} = trunc i32 %part{field} to i1").unwrap();
            "i1"
        } else {
            writeln!(module,
                "  %old{field} = extractvalue {ty} %original, {field}\n  %joined{field} = add i32 %old{field}, %part{field}"
            ).unwrap();
            "i32"
        };
        let next = format!("%merged{field}");
        writeln!(
            module,
            "  {next} = insertvalue {ty} {record}, {field_ty} %joined{field}, {field}"
        )
        .unwrap();
        record = next;
    }
    writeln!(module, "  store {ty} {record}, ptr %state\n  ret void\n}}").unwrap();
    let modes = 1usize << mode.len();
    let updates: Vec<_> = (0..modes)
        .map(|index| {
            let initial: Vec<_> = (0..fields)
                .map(
                    |field| match mode.iter().position(|&mode_field| mode_field == field) {
                        Some(bit) if index & (1 << bit) != 0 => "i1 true",
                        Some(_) => "i1 false",
                        None => "i32 0",
                    },
                )
                .collect();
            (
                ("mizume.fn", function),
                format!("{{ {} }}", initial.join(", ")),
            )
        })
        .collect();
    emit_fold_summary(id, state, fields, mode, reset_bit, &updates, module);
    updates.len() * fields
}

fn emit_fold_summary(
    id: Id,
    state: Type,
    fields: usize,
    mode: &[usize],
    reset_bit: Option<usize>,
    updates: &[((&str, Id), String)],
    module: &mut String,
) {
    let ty = llvm_type(state);
    let reset_mask = reset_bit.map_or(0, |bit| 1 << bit);
    writeln!(module,
        "define internal void @mizume.fold.summary.{id}(ptr %summary, ptr %data, i64 %length) {{\nentry:"
    ).unwrap();
    let start = if reset_bit.is_some() {
        module.push_str("  %is_empty = icmp eq i64 %length, 0\n  br i1 %is_empty, label %empty, label %start\nempty:\n");
        for update in 0..updates.len() {
            for field in 0..fields {
                let slot = update * fields + field;
                let word = mode
                    .iter()
                    .position(|&bit| bit == field)
                    .map_or(0, |bit| (update >> bit) & 1);
                writeln!(module, "  %empty_ptr{slot} = getelementptr i32, ptr %summary, i64 {slot}\n  store i32 {word}, ptr %empty_ptr{slot}").unwrap();
            }
        }
        module.push_str("  ret void\nstart:\n");
        "start"
    } else {
        "entry"
    };
    writeln!(
        module,
        "  br label %test\ntest:\n  %position = phi i64 [ 0, %{start} ], [ %next, %byte ]"
    )
    .unwrap();
    for (slot, (_, initial)) in updates.iter().enumerate() {
        if slot & reset_mask != 0 {
            continue;
        }
        writeln!(
            module,
            "  %value{slot} = phi {ty} [ {initial}, %{start} ], [ %next{slot}, %byte ]"
        )
        .unwrap();
    }
    module.push_str(
        "  %remaining = icmp ult i64 %position, %length\n  br i1 %remaining, label %byte, label %done\nbyte:\n  %address = getelementptr i8, ptr %data, i64 %position\n  %raw = load i8, ptr %address\n  %octet = zext i8 %raw to i32\n"
    );
    for (slot, ((prefix, target), _)) in updates.iter().enumerate() {
        if slot & reset_mask != 0 {
            continue;
        }
        writeln!(
            module,
            "  %next{slot} = call {ty} @{prefix}.{target}({ty} %value{slot}, i32 %octet)"
        )
        .unwrap();
    }
    module.push_str("  %next = add i64 %position, 1\n  br label %test\ndone:\n");
    if reset_bit.is_some() {
        module.push_str(
            "  %first_byte = load i8, ptr %data\n  %first_octet = zext i8 %first_byte to i32\n",
        );
        for (slot, ((prefix, target), initial)) in updates.iter().enumerate() {
            writeln!(
                module,
                "  %first{slot} = call {ty} @{prefix}.{target}({ty} {initial}, i32 %first_octet)"
            )
            .unwrap();
        }
    }
    for update in 0..updates.len() {
        // The proven bit only matters to the first byte. Keep its counter
        // adjustment, then reuse the representative's later state.
        let representative = update & !reset_mask;
        for field in 0..fields {
            let slot = update * fields + field;
            let mut value = if matches!(state, Type::Record(_)) {
                writeln!(
                    module,
                    "  %result{slot} = extractvalue {ty} %value{representative}, {field}"
                )
                .unwrap();
                format!("%result{slot}")
            } else {
                format!("%value{update}")
            };
            if mode.contains(&field) {
                writeln!(module, "  %flag{slot} = zext i1 {value} to i32").unwrap();
                value = format!("%flag{slot}");
            } else if update != representative {
                writeln!(module,
                    "  %initial_diff{slot} = extractvalue {ty} %first{update}, {field}\n  %initial_rep{slot} = extractvalue {ty} %first{representative}, {field}\n  %delta{slot} = sub i32 %initial_diff{slot}, %initial_rep{slot}\n  %adjusted{slot} = add i32 {value}, %delta{slot}"
                ).unwrap();
                value = format!("%adjusted{slot}");
            }
            writeln!(module,
                "  %dest{slot} = getelementptr i32, ptr %summary, i64 {slot}\n  store i32 {value}, ptr %dest{slot}"
            ).unwrap();
        }
    }
    module.push_str("  ret void\n}\n");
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

fn fold_state_type(graph: &Graph, state: Id) -> Type {
    let Node::Parameter { ty, .. } = graph.nodes[&state] else {
        unreachable!("fold bindings are parameters");
    };
    ty
}

pub(crate) fn view_comparison_runtime(module: &mut String) {
    module.push_str(VIEW_EQUAL);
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

pub(crate) fn scalar_literal(literal: Literal) -> String {
    match literal {
        Literal::Integer(value) => value.to_string(),
        Literal::Size { size } => size.to_string(),
        Literal::Boolean(value) => value.to_string(),
    }
}

pub(crate) fn llvm_type(ty: Type) -> Cow<'static, str> {
    Cow::Borrowed(match ty {
        Type::I32 => "i32",
        Type::Bool => "i1",
        Type::Size => "i64",
        Type::Path => "{ ptr, ptr }",
        Type::ByteView | Type::ByteOutput => "{ ptr, i64 }",
        Type::Record(record) => return Cow::Owned(format!("%mizume.record.{record}")),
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
            let mut parameters = acquire_params
                .iter()
                .map(|ty| llvm_type(ty.graph_type()))
                .collect::<Vec<_>>();
            if let Some(borrow) = acquire_borrow {
                parameters.insert(borrow.argument.unwrap_or(0), Cow::Borrowed("ptr"));
            }
            let parameters = parameters.join(", ");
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
        let params: Vec<_> = arguments
            .iter()
            .map(|arg| match *arg {
                CArgument::Value { parameter } => llvm_type(
                    signature
                        .params()
                        .nth(parameter)
                        .expect("validated C argument")
                        .graph_type(),
                ),
                CArgument::Address { .. } | CArgument::Resource => Cow::Borrowed("ptr"),
                CArgument::Length {
                    parameter,
                    encoding,
                } => Cow::Borrowed(match encoding {
                    CLengthEncoding::I32 => "i32",
                    CLengthEncoding::Size if signature.passes_length_by_reference(parameter) => {
                        "ptr"
                    }
                    CLengthEncoding::Size => "i64",
                }),
            })
            .collect();
        writeln!(
            module,
            "declare {} @{symbol}({})",
            llvm_type(signature.returns().graph_type()),
            params.join(", ")
        )
        .unwrap();
    }
}

#[derive(Clone, Copy)]
struct FieldLayout {
    record: Id,
    index: usize,
    ty: Type,
}

fn emit_record_types<'a>(
    graph: &Graph,
    nodes: impl Iterator<Item = (&'a Id, &'a Node)>,
    module: &mut String,
) -> BTreeMap<Id, FieldLayout> {
    let mut layouts = BTreeMap::new();
    for (&record, node) in nodes {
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
    compares_views: bool,
}

#[derive(Clone, Copy, Default)]
pub(crate) struct FileFoldCode<'a> {
    buffer_cap: Option<u32>,
    parallel: Option<&'a fold_parallel::Plan>,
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
            compares_views: false,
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
                Node::Set { binding, value } => {
                    let Node::Let { ty, .. } = self.graph.nodes[&binding] else {
                        unreachable!("assignment targets were validated")
                    };
                    self.store(binding, value, ty);
                }
                Node::Array {
                    ref elements,
                    repeat,
                    ..
                } => self.declare_array(id, elements, repeat),
                Node::StoreElement {
                    array,
                    index,
                    value,
                } => {
                    let ty = self.checked_element(id, array, index);
                    let value = self.expression(value);
                    writeln!(self.body, "  store {ty} {value}, ptr %element_{id}").unwrap();
                }
                Node::ByteBuffer { source, .. } => self.declare_buffer(id, source),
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
                Node::SaveBytes { buffer, path } => {
                    let path = self.expression(path);
                    self.load_buffer(id, buffer);
                    let path_ty = llvm_type(Type::Path);
                    writeln!(
                        self.body,
                        "  %file_destination_{id} = extractvalue {path_ty} {path}, 0\n  call void @mizume_bytes_save(ptr %bytes_{id}, ptr %file_destination_{id})"
                    )
                    .unwrap();
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    let condition = self.expression(condition);
                    writeln!(
                        self.body,
                        "  br i1 {condition}, label %then_{id}, label %else_{id}\nthen_{id}:"
                    )
                    .unwrap();
                    self.block(then_block);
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
                Node::WithCResource { .. } => self.with_c_resource(id),
                _ => unreachable!("containment was validated"),
            }
        }
    }

    fn declare_buffer(&mut self, id: Id, source: Option<Id>) {
        self.buffers.push(id);
        writeln!(
            self.allocas,
            "  %buffer_{id} = alloca ptr\n  store ptr null, ptr %buffer_{id}"
        )
        .unwrap();
        let (source, budget) = if let Some(path) = source {
            let path = self.expression(path);
            let path_ty = llvm_type(Type::Path);
            writeln!(
                self.body,
                "  %file_source_{id} = extractvalue {path_ty} {path}, 0\n  %file_budget_{id} = extractvalue {path_ty} {path}, 1"
            ).unwrap();
            (format!("%file_source_{id}"), format!("%file_budget_{id}"))
        } else {
            ("null".to_owned(), "null".to_owned())
        };
        self.load_buffer(id, id);
        writeln!(self.body, "  %new_bytes_{id} = call ptr @mizume_bytes_new(ptr %bytes_{id}, ptr {source}, ptr {budget})\n  store ptr %new_bytes_{id}, ptr %buffer_{id}").unwrap();
    }

    fn load_buffer(&mut self, id: Id, buffer: Id) {
        writeln!(self.body, "  %bytes_{id} = load ptr, ptr %buffer_{buffer}").unwrap();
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

    fn declare_array(&mut self, id: Id, elements: &[Id], repeat: Option<u32>) {
        let (ty, length) = self.array_layout(id);
        let allocation = length.max(1);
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

    fn checked_element(&mut self, id: Id, array: Id, index: Id) -> Cow<'static, str> {
        let (ty, length) = self.array_layout(array);
        let index = self.expression(index);
        self.checks_bounds = true;
        writeln!(
            self.body,
            r#"  %in_bounds_{id} = icmp ult i32 {index}, {length}
  br i1 %in_bounds_{id}, label %index_{id}, label %bounds_failure
index_{id}:
  %base_{id} = load ptr, ptr %array_{array}
  %offset_{id} = zext i32 {index} to i64
  %element_{id} = getelementptr inbounds [{length} x {ty}], ptr %base_{id}, i64 0, i64 %offset_{id}"#
        )
        .unwrap();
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
        if !self.arrays.is_empty() {
            self.body
                .push_str("allocation_failure:\n  call void @_Exit(i32 66)\n  unreachable\n");
        }
        if self.checks_bounds {
            self.body
                .push_str("bounds_failure:\n  call void @_Exit(i32 65)\n  unreachable\n");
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

    fn read_view(&mut self, id: Id, view: Id, index: Id, word_fallback: Option<i32>) {
        let view = self.expression(view);
        let index = self.expression(index);
        writeln!(
            self.body,
            "  %length_{id} = extractvalue {{ ptr, i64 }} {view}, 1"
        )
        .unwrap();
        if word_fallback.is_some() {
            // Subtract from the length so an index near SIZE_MAX cannot wrap into bounds.
            writeln!(self.body, "  %wide_{id} = icmp uge i64 %length_{id}, 4\n  %last_{id} = sub i64 %length_{id}, 4\n  %fits_{id} = icmp ule i64 {index}, %last_{id}\n  %valid_{id} = and i1 %wide_{id}, %fits_{id}").unwrap();
        } else {
            writeln!(
                self.body,
                "  %valid_{id} = icmp ult i64 {index}, %length_{id}"
            )
            .unwrap();
        }
        writeln!(
            self.body,
            r#"  br i1 %valid_{id}, label %load_{id}, label %absent_{id}
load_{id}:
  %base_{id} = extractvalue {{ ptr, i64 }} {view}, 0
  %addr_{id} = getelementptr i8, ptr %base_{id}, i64 {index}"#
        )
        .unwrap();
        if word_fallback.is_some() {
            // The native targets are little-endian; the foreign address may be unaligned.
            writeln!(
                self.body,
                "  %loaded_{id} = load i32, ptr %addr_{id}, align 1"
            )
            .unwrap();
        } else {
            writeln!(self.body, "  %raw_{id} = load i8, ptr %addr_{id}, align 1\n  %loaded_{id} = zext i8 %raw_{id} to i32").unwrap();
        }
        let absent = word_fallback.unwrap_or(-1);
        writeln!(
            self.body,
            r#"  br label %read_done_{id}
absent_{id}:
  br label %read_done_{id}
read_done_{id}:
  %v_{id} = phi i32 [ %loaded_{id}, %load_{id} ], [ {absent}, %absent_{id} ]"#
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

    fn record_value(&mut self, id: Id, record: Id, fields: &[FieldValue]) -> String {
        let ty = Type::Record(record);
        let mut aggregate = "zeroinitializer".to_owned();
        for (position, FieldValue { field, value }) in fields.iter().enumerate() {
            let value = self.expression(*value);
            let next = format!("%record_{id}_{position}");
            self.insert_field(ty, &aggregate, *field, &value, &next);
            aggregate = next;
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
        let mut arguments = acquire_params
            .iter()
            .zip(args)
            .map(|(ty, &argument)| {
                let value = self.expression(argument);
                format!("{} {value}", llvm_type(ty.graph_type()))
            })
            .collect::<Vec<_>>();
        if let Some(borrow) = acquire_borrow {
            let owner = acquire_scope.expect("parent acquisition scope was validated");
            arguments.insert(
                borrow.argument.unwrap_or(0),
                format!("ptr %resource_{owner}"),
            );
        }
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
            let retained = scalar_literal(retry.retained_result);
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
                writeln!(self.body, "  %c_ptr_{id}_{index} = extractvalue {{ ptr, i64 }} {value}, 0\n  %c_len_{id}_{index} = extractvalue {{ ptr, i64 }} {value}, 1").unwrap();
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

    fn expression(&mut self, id: Id) -> String {
        if let Some(bit) = self.probes.and_then(|probes| probes.get(&id)) {
            writeln!(self.body,
                "  %coverage_before_{id} = load i64, ptr @mizume.coverage\n  %coverage_after_{id} = or i64 %coverage_before_{id}, {bit}\n  store i64 %coverage_after_{id}, ptr @mizume.coverage"
            ).unwrap();
        }
        match &self.graph.nodes[&id] {
            Node::RecordValue { record, fields } => return self.record_value(id, *record, fields),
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
            Node::SizeLowI32 { value } => {
                let size = self.expression(*value);
                writeln!(self.body, "  %v_{id} = trunc i64 {size} to i32").unwrap();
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
            Node::ViewU32Le {
                view,
                index,
                on_short,
            } => self.read_view(id, *view, *index, Some(*on_short)),
            Node::ViewEqual { left, right, range } => {
                let left = self.expression(*left);
                let right = self.expression(*right);
                self.compares_views = true;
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
            Node::I32Table {
                index,
                values,
                default,
            } => return self.immutable_lookup(id, *index, values, *default),
            Node::I32 { value } => return value.to_string(),
            Node::Bool { value } => return value.to_string(),
            Node::Read { binding } => match self.graph.nodes[binding] {
                Node::Parameter { .. } => return format!("%param_{binding}"),
                Node::Let { ty, .. } => {
                    writeln!(
                        self.body,
                        "  %v_{id} = load {}, ptr %slot_{binding}",
                        llvm_type(ty)
                    )
                    .unwrap();
                }
                _ => unreachable!("bindings were validated"),
            },
            Node::LoadElement { array, index } => {
                let ty = self.checked_element(id, *array, *index);
                writeln!(self.body, "  %v_{id} = load {ty}, ptr %element_{id}").unwrap();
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
            Node::BufferView { buffer, .. } => {
                self.load_buffer(id, *buffer);
                writeln!(self.body, "  %view_data_{id} = call ptr @mizume_bytes_data(ptr %bytes_{id})\n  %view_len32_{id} = call i32 @mizume_bytes_len(ptr %bytes_{id})\n  %view_len64_{id} = zext i32 %view_len32_{id} to i64\n  %view_ptr_{id} = insertvalue {{ ptr, i64 }} poison, ptr %view_data_{id}, 0\n  %v_{id} = insertvalue {{ ptr, i64 }} %view_ptr_{id}, i64 %view_len64_{id}, 1").unwrap();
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
            Node::FoldFile {
                path,
                initial,
                state,
                max_buffer_bytes,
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
                let path_ty = llvm_type(Type::Path);
                let state_ty = llvm_type(fold_state_type(self.graph, *state));
                writeln!(self.allocas, "  %fold_state_{id} = alloca {state_ty}").unwrap();
                writeln!(self.body,
                    "  %file_source_{id} = extractvalue {path_ty} {path}, 0\n  %file_budget_{id} = extractvalue {path_ty} {path}, 1\n  store {state_ty} {initial}, ptr %fold_state_{id}\n  call void @mizume_file_fold(ptr %file_source_{id}, ptr %file_budget_{id}, ptr %fold_state_{id}, ptr @mizume.fold.{id}, i32 {max_buffer_bytes}, ptr {schedule})\n  %v_{id} = load {state_ty}, ptr %fold_state_{id}"
                ).unwrap();
            }
            Node::Binary { op, left, right } => {
                let left = self.expression(*left);
                let mut right = self.expression(*right);
                let instruction = match op {
                    Operator::SizeAdd | Operator::Add => "add",
                    Operator::SizeSubtract | Operator::Subtract => "sub",
                    Operator::SizeLessThan => "icmp ult",
                    Operator::Multiply => "mul",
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
                    Operator::LessThan => "icmp slt",
                    Operator::Equal => "icmp eq",
                    Operator::And => "and",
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
                let mut operands = String::new();
                for (&arg, &param) in args.iter().zip(params) {
                    let Node::Parameter { ty, .. } = self.graph.nodes[&param] else {
                        unreachable!("parameters were validated")
                    };
                    if !operands.is_empty() {
                        operands.push_str(", ");
                    }
                    let value = self.expression(arg);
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
