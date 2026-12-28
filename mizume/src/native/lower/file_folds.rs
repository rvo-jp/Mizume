//! Lower file-fold callbacks and the summaries used for ordered joining.
mod calls;
mod captures;
mod copy;
mod lines;
mod pair;
use super::{FieldLayout, FileFoldCode, Function, call_symbol, llvm_type};
use crate::{
    model::{
        BinaryLayout, BlockShape, FileEmission, FileTransform, FileValidation, FileWordPatch,
        FoldInput, Graph, Id, Node, Type,
    },
    native::{
        affine_fold::{self, IdentityRun, schedule::CopySchedule},
        fold_lookup, fold_parallel,
    },
};
use captures::Captures;
pub(super) use pair::{emit as emit_line_pair, emit_value as emit_line_pair_value};
use std::{collections::BTreeMap, fmt::Write};

// This callback code crosses the private file runner ABI and is normalized to 65.
const FOLD_REJECTED: i32 = -1;
const FOLD_DATA_ERROR: i32 = 65;

fn fold_rejection_status(observed: bool) -> i32 {
    if observed {
        FOLD_REJECTED
    } else {
        FOLD_DATA_ERROR
    }
}

pub(super) fn emit_file_fold(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    lookups: Option<&fold_lookup::Plan>,
    module: &mut String,
) {
    let Node::FoldFile {
        state,
        update,
        until,
        ref output,
        ..
    } = *node
    else {
        unreachable!("only file fold callbacks are emitted here");
    };
    let input = FoldInput::selected(node).expect("checked fold input");
    if let FoldInput::Line(line) = input {
        lines::emit(graph, fields, id, node, line, module);
        return;
    }
    if let FoldInput::Block(block) = input {
        let ty = llvm_type(fold_state_type(graph, state));
        let mut code = Function::new(graph, fields, None, FileFoldCode::default());
        let view = llvm_type(Type::ByteView);
        let encoding = output
            .as_ref()
            .and_then(|output| output.encode_layout)
            .map(|layout| {
                (
                    layout,
                    BinaryLayout::resolve(graph, layout)
                        .expect("checked output layout")
                        .width,
                )
            });
        let binding = block.binding;
        let typed_layout = match block.shape() {
            Some(BlockShape::Framed {
                layout,
                decode: true,
            }) => Some(layout),
            _ => None,
        };
        let frame = if typed_layout.is_some() {
            "%frame_view".to_owned()
        } else {
            format!("%param_{binding}")
        };
        writeln!(code.body, "  %view = insertvalue {view} poison, ptr %data, 0\n  {frame} = insertvalue {view} %view, i64 %length, 1").unwrap();
        if let Some(layout) = typed_layout {
            let (record, valid) = code.decode_binary_record("frame", layout, &frame, "0");
            let Node::Parameter { ty, .. } = graph.nodes[&binding] else {
                unreachable!("validated binary frame binding");
            };
            let ty = llvm_type(ty);
            writeln!(
                code.body,
                r#"  br i1 {valid}, label %frame_decoded, label %frame_invalid
frame_invalid:
  ret i32 -1
frame_decoded:"#
            )
            .unwrap();
            if let Some((layout, width)) = encoding {
                writeln!(code.body, "  %output_base = insertvalue {view} poison, ptr %encoded, 0\n  %output_frame = insertvalue {view} %output_base, i64 {width}, 1").unwrap();
                let valid = code.encode_binary_value(
                    "encoded_frame",
                    layout,
                    "%output_frame",
                    "0",
                    &record,
                );
                writeln!(
                    code.body,
                    "  br i1 {valid}, label %frame_encoded, label %frame_invalid\nframe_encoded:"
                )
                .unwrap();
            }
            writeln!(code.body, "  %param_{binding} = freeze {ty} {record}").unwrap();
        }
        let next = code.expression(update);
        module.push_str(&code.constants);
        let mut finish = String::from("  ret i32 0\n");
        if let Some(stop) = until.or_else(|| output.as_ref().and_then(|output| output.reject_when))
        {
            emit_until(graph, fields, id, state, stop, &ty, module);
            finish = format!(
                "  %done = call i1 @mizume.fold.until.{id}({ty} {next})\n  %stop = zext i1 %done to i32\n  ret i32 %stop\n"
            );
        }
        if let Some(output) = output {
            let finish = if let Some(accept) = output.accept {
                let mut guard = Function::new(graph, fields, None, FileFoldCode::default());
                let accepted = guard.expression(accept);
                module.push_str(&guard.constants);
                writeln!(
                    module,
                    "define internal i32 @mizume.block.accept.{id}(ptr %state_address) {{\nentry:\n  %param_{state} = load {ty}, ptr %state_address\n{}  %accepted = zext i1 {accepted} to i32\n  ret i32 %accepted\n}}",
                    guard.body,
                )
                .unwrap();
                format!("@mizume.block.accept.{id}")
            } else {
                "null".into()
            };
            let ending = Function::new(graph, fields, None, FileFoldCode::default());
            emit_block_output_plan(
                ending,
                id,
                state,
                &finish,
                output,
                encoding.map_or(0, |(_, width)| width),
                module,
            );
        }
        let mut completion = String::new();
        if let Some(BlockShape::Requested(request)) = block.shape() {
            let mut plan = Function::new(graph, fields, None, FileFoldCode::default());
            let bytes = plan.expression(request.bytes);
            module.push_str(&plan.constants);
            writeln!(
                module,
                "define internal i64 @mizume.fold.request.{id}(ptr %state_address) {{\nentry:\n  %param_{state} = load {ty}, ptr %state_address\n{}  ret i64 {bytes}\n}}",
                plan.body,
            )
            .unwrap();
            writeln!(
                completion,
                "  %param_{} = icmp ne i32 %complete, 0",
                request.complete
            )
            .unwrap();
        }
        if let Some(BlockShape::Framed { layout, .. }) = block.shape() {
            super::binary_records::emit_binary_frame_width(graph, id, layout, module);
        }
        writeln!(
            module,
            r#"define internal i32 @mizume.fold.{id}(ptr %state_address, ptr %data, i64 %length, i32 %complete, ptr %encoded) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
{completion}{body}  store {ty} {next}, ptr %state_address
{finish}}}"#,
            body = code.body,
        )
        .unwrap();
        return;
    }
    let FoldInput::Byte(byte) = input else {
        unreachable!("a line or block emits its own callback");
    };
    let ty = llvm_type(fold_state_type(graph, state));
    let mut update_code = Function::new(graph, fields, None, FileFoldCode::default());
    update_code.fold_lookup_calls = lookups.map(|plan| &plan.calls);
    let next_state = update_code.expression(update);
    module.push_str(&update_code.constants);
    let mut output_body = String::new();
    let mut output_entry = "";
    let mut output_args = "";
    let mut output_done = "";
    let mut output_failed = "";
    let mut validation_code = None;
    let observes_rejection = output
        .as_ref()
        .is_some_and(|output| output.rejected_state.is_some());
    let refusal = fold_rejection_status(observes_rejection);
    if let Some(output) = output {
        let mut emit = Function::new(graph, fields, None, FileFoldCode::default());
        emit_bytes(&mut emit, &output.on_byte);
        module.push_str(&emit.constants);
        output_body = emit.body;
        output_entry = "  %count = alloca i64\n  store i64 0, ptr %count\n";
        output_args = ", ptr %output, ptr %written";
        output_done = "  %total = load i64, ptr %count\n  store i64 %total, ptr %written\n";
        output_failed = "invalid_output:\n  ret i32 65\n";
        let finish = if !output.on_end.is_empty() || output.accept.is_some() {
            let mut emit = Function::new(graph, fields, None, FileFoldCode::default());
            let rejected = if let Some(accept) = output.accept {
                let accept = emit.expression(accept);
                writeln!(
                    emit.body,
                    "  br i1 {accept}, label %accepted, label %predicate_rejected\naccepted:"
                )
                .unwrap();
                format!("predicate_rejected:\n  ret i32 {refusal}\n")
            } else {
                String::new()
            };
            emit_bytes(&mut emit, &output.on_end);
            module.push_str(&emit.constants);
            writeln!(
                module,
                "define internal i32 @mizume.fold.finish.{id}(ptr %state_address, ptr %output, ptr %written) {{\nentry:\n{output_entry}  %param_{state} = load {ty}, ptr %state_address\n{}{output_done}  ret i32 0\n{rejected}{output_failed}}}",
                emit.body,
            )
            .unwrap();
            format!("@mizume.fold.finish.{id}")
        } else {
            "null".into()
        };
        let plans = [("plan", format!("@mizume.fold.{id}"), finish.clone())];
        let checked = output.validation.as_ref().map(|validation| {
            validation_code = Some(emit_validation(
                graph, fields, id, state, validation, &finish, module,
            ));
            (
                "validated",
                format!("@mizume.fold.checked.{id}"),
                format!("@mizume.validation.accept.{id}"),
            )
        });
        for (name, callback, finish) in plans.into_iter().chain(checked) {
            writeln!(
                module,
                "@mizume.transform.{name}.{id} = private constant {{ ptr, ptr, i32, i32 }} {{ ptr {callback}, ptr {finish}, i32 {}, i32 {} }}",
                output.on_byte.len(), output.on_end.len(),
            ).unwrap();
        }
    }
    let mut after_update = String::new();
    let mut termination = String::new();
    if let Some(until) = until {
        emit_until(graph, fields, id, state, until, &ty, module);
        write!(
            after_update,
            "  %stop = call i1 @mizume.fold.until.{id}({ty} {next_state})\n  br i1 %stop, label %stopped, label %advance"
        )
        .unwrap();
        write!(
            termination,
            "stopped:\n  store {ty} {next_state}, ptr %state_address\n  ret i32 1\n"
        )
        .unwrap();
    } else if let Some(reject) = output.as_ref().and_then(|output| output.reject_when) {
        let mut check = Function::new(graph, fields, None, FileFoldCode::default());
        let reject = check.expression(reject);
        module.push_str(&check.constants);
        writeln!(module,
            "define internal i1 @mizume.fold.reject.{id}({ty} %param_{state}) {{\nentry:\n{}  ret i1 {reject}\n}}",
            check.body).unwrap();
        writeln!(after_update,
            "  %rejected = call i1 @mizume.fold.reject.{id}({ty} {next_state})\n  br i1 %rejected, label %predicate_rejected, label %advance").unwrap();
        termination.push_str("predicate_rejected:\n");
        if observes_rejection {
            writeln!(termination, "  store {ty} {next_state}, ptr %state_address").unwrap();
        }
        writeln!(termination, "  ret i32 {refusal}").unwrap();
    } else {
        after_update.push_str("  br label %advance");
    }
    let identity = output
        .as_ref()
        .filter(|output| output.reject_when.is_none())
        .and_then(|output| affine_fold::identity_run(graph, state, byte, update, &output.on_byte));
    let callback = if let Some(identity) = identity {
        emit_copy_windows(module, id, identity);
        format!("mizume.fold.scalar.{id}")
    } else {
        format!("mizume.fold.{id}")
    };
    let ordinary = (callback, None);
    let checked = validation_code
        .as_ref()
        .map(|code| (format!("mizume.fold.checked.{id}"), Some(code)));
    for (callback, validation) in std::iter::once(ordinary).chain(checked) {
        let validator_entry = validation.map_or("", |code| code.entry.as_str());
        let validator_state = validation.map_or("", |code| code.state.as_str());
        let validator_step = validation.map_or("", |code| code.step.as_str());
        let validator_done = validation.map_or("", |code| code.done.as_str());
        writeln!(
            module,
            r#"
define internal i32 @{callback}(ptr %state_address, ptr %data, i64 %length{output_args}) {{
entry:
{output_entry}{validator_entry}  %seed = load {ty}, ptr %state_address
  br label %test
test:
  %offset = phi i64 [ 0, %entry ], [ %next, %advance ]
  %param_{state} = phi {ty} [ %seed, %entry ], [ {next_state}, %advance ]
{validator_state}  %remaining = icmp ult i64 %offset, %length
  br i1 %remaining, label %byte, label %done
byte:
  %address = getelementptr i8, ptr %data, i64 %offset
  %raw = load i8, ptr %address
  %param_{byte} = zext i8 %raw to i32
{validator_step}{output_body}{update_body}{after_update}
advance:
  %next = add i64 %offset, 1
  br label %test
done:
  store {ty} %param_{state}, ptr %state_address
{validator_done}{output_done}  ret i32 0
{termination}{output_failed}}}
"#,
            update_body = update_code.body
        )
        .unwrap();
    }
}

fn emit_until(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    state: Id,
    until: Id,
    ty: &str,
    module: &mut String,
) {
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let stop = code.expression(until);
    module.push_str(&code.constants);
    writeln!(
        module,
        "define internal i1 @mizume.fold.until.{id}({ty} %param_{state}) {{\nentry:\n{}  ret i1 {stop}\n}}",
        code.body
    ).unwrap();
}

fn validation_layout(graph: &Graph, state: Id, validation: Id) -> String {
    let state = llvm_type(fold_state_type(graph, state));
    let validation = llvm_type(fold_state_type(graph, validation));
    format!("{{ {state}, {validation} }}")
}

struct ValidationCode {
    entry: String,
    state: String,
    step: String,
    done: String,
}

fn emit_validation(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    primary_state: Id,
    validation: &FileValidation,
    primary_finish: &str,
    module: &mut String,
) -> ValidationCode {
    let state = validation.state;
    let ty = llvm_type(fold_state_type(graph, state));
    let layout = validation_layout(graph, primary_state, state);
    let address =
        format!("  %validator = getelementptr {layout}, ptr %state_address, i32 0, i32 1\n");
    let mut check = Function::new(graph, fields, None, FileFoldCode::default());
    let accepted = check.expression(validation.accept);
    module.push_str(&check.constants);
    let finish = if primary_finish == "null" {
        "  store i64 0, ptr %written\n  ret i32 0".to_owned()
    } else {
        format!(
            "  %status = call i32 {primary_finish}(ptr %state_address, ptr %output, ptr %written)\n  ret i32 %status"
        )
    };
    writeln!(
        module,
        r#"
define internal i32 @mizume.validation.accept.{id}(ptr %state_address, ptr %output, ptr %written) {{
entry:
{address}  %param_{state} = load {ty}, ptr %validator
{accept_code}  br i1 {accepted}, label %accepted, label %rejected
accepted:
{finish}
rejected:
  ret i32 65
}}
"#,
        accept_code = check.body
    )
    .unwrap();
    let mut update = Function::new(graph, fields, None, FileFoldCode::default());
    let next_state = update.expression(validation.update);
    module.push_str(&update.constants);
    let mut step = update.body;
    if let Some(reject) = validation.reject_when {
        let mut check = Function::new(graph, fields, None, FileFoldCode::default());
        let rejected = check.expression(reject);
        module.push_str(&check.constants);
        writeln!(module,
            "define internal i1 @mizume.validation.reject.{id}({ty} %param_{state}) {{\nentry:\n{}  ret i1 {rejected}\n}}",
            check.body).unwrap();
        writeln!(step,
            "  %validator_rejected = call i1 @mizume.validation.reject.{id}({ty} {next_state})\n  br i1 %validator_rejected, label %invalid_output, label %validated_byte\nvalidated_byte:").unwrap();
    }
    ValidationCode {
        entry: format!("{address}  %validation_seed = load {ty}, ptr %validator\n"),
        state: format!(
            "  %param_{state} = phi {ty} [ %validation_seed, %entry ], [ {next_state}, %advance ]\n"
        ),
        step,
        done: format!("  store {ty} %param_{state}, ptr %validator\n"),
    }
}

fn emit_copy_windows(module: &mut String, id: Id, identity: IdentityRun) {
    let (admission, fast_branch) = if let Some(octet) = identity.exceptional_byte {
        let vector = vec![format!("i8 {octet}"); 16].join(", ");
        writeln!(
            module,
            r#"
define internal i1 @mizume.fold.identical.{id}(<16 x i8> %vector) {{
entry:
  %exceptional = icmp eq <16 x i8> %vector, <{vector}>
  %exception_bits = bitcast <16 x i1> %exceptional to i16
  %no_exceptions = icmp eq i16 %exception_bits, 0
  ret i1 %no_exceptions
}}
"#
        )
        .unwrap();
        (
            format!(
                r#"  %sample_available = icmp uge i64 %length, 256
  br i1 %sample_available, label %sample, label %only_scalar
sample:
  %probe_offset = phi i64 [ 0, %entry ], [ %next_probe, %sample_more ]
  %bad_windows = phi i8 [ 0, %entry ], [ %total_bad, %sample_more ]
  %address = getelementptr i8, ptr %input, i64 %probe_offset
  %probe = load <16 x i8>, ptr %address, align 1
  %copies = call i1 @mizume.fold.identical.{id}(<16 x i8> %probe)
  %bad = select i1 %copies, i8 0, i8 1
  %total_bad = add i8 %bad_windows, %bad
  %too_many = icmp ugt i8 %total_bad, 4
  br i1 %too_many, label %only_scalar, label %sample_more
sample_more:
  %next_probe = add i64 %probe_offset, 16
  %sample_complete = icmp eq i64 %next_probe, 256
  br i1 %sample_complete, label %start, label %sample
only_scalar:
  %only = call i32 @mizume.fold.scalar.{id}(ptr %state, ptr %input, i64 %length, ptr %output, ptr %written)
  ret i32 %only
"#
            ),
            format!(
                "  %same = call i1 @mizume.fold.identical.{id}(<16 x i8> %vector)\n  br i1 %same, label %copy, label %scalar\n"
            ),
        )
    } else {
        ("  br label %start\n".into(), "  br label %copy\n".into())
    };
    writeln!(module, r#"
define internal i32 @mizume.fold.{id}(ptr %state, ptr %input, i64 %length, ptr %output, ptr %written) {{
entry:
  %piece_count = alloca i64
{admission}start:
  br label %loop
loop:
  %offset = phi i64 [ 0, %start ], [ %next_offset, %advance ]
  %count = phi i64 [ 0, %start ], [ %next_count, %advance ]
  %available = sub i64 %length, %offset
  %complete = icmp eq i64 %available, 0
  br i1 %complete, label %done, label %window
window:
  %source = getelementptr i8, ptr %input, i64 %offset
  %destination = getelementptr i8, ptr %output, i64 %count
  %current = load i1, ptr %state
  %right_state = icmp eq i1 %current, {mode}
  %at_least_vector = icmp uge i64 %available, 16
  %eligible = and i1 %right_state, %at_least_vector
  br i1 %eligible, label %check, label %scalar
check:
  %vector = load <16 x i8>, ptr %source, align 1
{fast_branch}copy:
  store <16 x i8> %vector, ptr %destination, align 1
  br label %advance
scalar:
  %long = icmp uge i64 %available, 64
  %take = select i1 %long, i64 64, i64 %available
  %status = call i32 @mizume.fold.scalar.{id}(ptr %state, ptr %source, i64 %take, ptr %destination, ptr %piece_count)
  %valid = icmp eq i32 %status, 0
  br i1 %valid, label %copied_scalar, label %failed
copied_scalar:
  %generated = load i64, ptr %piece_count
  br label %advance
advance:
  %consumed = phi i64 [ 16, %copy ], [ %take, %copied_scalar ]
  %written_now = phi i64 [ 16, %copy ], [ %generated, %copied_scalar ]
  %next_offset = add i64 %offset, %consumed
  %next_count = add i64 %count, %written_now
  br label %loop
done:
  store i64 %count, ptr %written
  ret i32 0
failed:
  ret i32 %status
}}
"#, mode=identity.state).unwrap();
}

fn emit_block_output_plan(
    mut ending: Function<'_>,
    id: Id,
    state: Id,
    accept: &str,
    output: &FileTransform,
    encoded_width: u32,
    module: &mut String,
) {
    let prefix_window = output
        .prefix_patch
        .iter()
        .map(|field| field.end())
        .max()
        .unwrap_or(0);
    let patches_suffix = !output.suffix_patch.is_empty();
    let finalize = if prefix_window != 0 || patches_suffix || !output.on_end.is_empty() {
        let ty = llvm_type(fold_state_type(ending.graph, state));
        emit_word_patches(&mut ending, "prefix", &output.prefix_patch);
        emit_word_patches(&mut ending, "suffix", &output.suffix_patch);
        emit_bytes(&mut ending, &output.on_end);
        module.push_str(&ending.constants);
        writeln!(module, r#"define internal i32 @mizume.block.finalize.{id}(ptr %state_address, ptr %prefix, i64 %prefix_length, ptr %suffix, i64 %suffix_length, ptr %output, ptr %count) {{
entry:
  %param_{state} = load {ty}, ptr %state_address
{}  ret i32 0
invalid_output:
  ret i32 65
}}"#, ending.body).unwrap();
        format!("@mizume.block.finalize.{id}")
    } else {
        "null".to_owned()
    };
    writeln!(
        module,
        "@mizume.block.output.{id} = private constant {{ ptr, ptr, i32, i32, i32, i32, i32 }} {{ ptr {accept}, ptr {finalize}, i32 {prefix_window}, i32 {}, i32 {}, i32 {}, i32 {encoded_width} }}",
        u8::from(patches_suffix), output.on_end.len(), u8::from(output.rejected_state.is_some()),
    )
    .unwrap();
}

fn emit_word_patches(ending: &mut Function<'_>, edge: &str, words: &[FileWordPatch]) {
    for (index, field) in words.iter().enumerate() {
        let label = format!("{edge}_{index}");
        if let Some(when) = field.when {
            let condition = ending.expression(when);
            writeln!(ending.body, "  br i1 {condition}, label %patch_{label}, label %next_patch_{label}\npatch_{label}:").unwrap();
        }
        let value = ending.expression(field.value);
        let width = field.format.width() * 8;
        let exclusive_limit = 1u64 << width;
        writeln!(
            ending.body,
            r#"  %word_room_{label} = icmp uge i64 %{edge}_length, {}
  %word_fits_{label} = icmp ult i64 {value}, {exclusive_limit}
  %patch_valid_{label} = and i1 %word_room_{label}, %word_fits_{label}
  br i1 %patch_valid_{label}, label %store_word_{label}, label %invalid_output
store_word_{label}:
  %raw_word_{label} = trunc i64 {value} to i{width}"#,
            field.end()
        )
        .unwrap();
        super::words::UnalignedWord {
            bits: width,
            big_endian: field.format.is_big_endian(),
        }
        .store(
            &mut ending.body,
            &format!("word_{label}"),
            &format!("%{edge}"),
            field.offset,
            &format!("%raw_word_{label}"),
        );
        if field.when.is_some() {
            writeln!(
                ending.body,
                "  br label %next_patch_{label}\nnext_patch_{label}:"
            )
            .unwrap();
        }
    }
}

fn emit_bytes(function: &mut Function<'_>, emissions: &[FileEmission]) {
    for (index, emission) in emissions.iter().enumerate() {
        if let Some(condition) = emission.when {
            let condition = function.expression(condition);
            writeln!(
                function.body,
                "  br i1 {condition}, label %emit_{index}, label %next_emit_{index}\nemit_{index}:"
            )
            .unwrap();
        }
        let value = function.expression(emission.value);
        writeln!(
            function.body,
            r#"  %valid_{index} = icmp ult i32 {value}, 256
  br i1 %valid_{index}, label %write_{index}, label %invalid_output
write_{index}:
  %count_{index} = load i64, ptr %count
  %target_{index} = getelementptr i8, ptr %output, i64 %count_{index}
  %byte_{index} = trunc i32 {value} to i8
  store i8 %byte_{index}, ptr %target_{index}
  %increment_{index} = add i64 %count_{index}, 1
  store i64 %increment_{index}, ptr %count"#
        )
        .unwrap();
        if emission.when.is_some() {
            writeln!(
                function.body,
                "  br label %next_emit_{index}\nnext_emit_{index}:"
            )
            .unwrap();
        }
    }
}

pub(super) fn emit_fold_schedules(
    fields: &BTreeMap<Id, FieldLayout>,
    lookups: Option<&fold_lookup::Plan>,
    plan: &fold_parallel::Plan,
    module: &mut String,
) {
    let mut uses_linear_join = false;
    let mut uses_copy_join = false;
    for (&id, fold) in &plan.folds {
        let (words, columns) = match &fold.update {
            fold_parallel::Update::Independent(reducers) => {
                emit_independent_fold(id, fold.ty, fields, lookups, reducers, module)
            }
            fold_parallel::Update::Coupled { function, fields } => (
                emit_coupled_fold(id, fold.ty, *function, *fields, module),
                Vec::new(),
            ),
            fold_parallel::Update::Copy(layout) => {
                uses_copy_join = true;
                (copy::emit(id, fold.ty, layout, module), Vec::new())
            }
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
    if uses_copy_join {
        module.push_str("declare void @mizume_fold_copy_summary(ptr, ptr, i64, ptr)\n");
        module.push_str("declare i1 @llvm.vector.reduce.or.v16i1(<16 x i1>)\n");
        module.push_str("declare i1 @llvm.vector.reduce.and.v16i1(<16 x i1>)\n");
        module.push_str("declare i8 @llvm.vector.reduce.add.v16i8(<16 x i8>)\n");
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

pub(super) fn fold_state_type(graph: &Graph, state: Id) -> Type {
    let Node::Parameter { ty, .. } = graph.nodes[&state] else {
        unreachable!("fold bindings are parameters");
    };
    ty
}
