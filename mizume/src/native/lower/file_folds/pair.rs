//! Borrow one line from each bounded input and run the pure step on that pair.
mod order;
mod outcome;

use super::{Captures, fold_state_type};
use crate::{
    model::{
        Graph, Id, LineCapture, LinePart, Node, PairedLineInput, PairedLineOrder,
        PairedLineOutcome, PairedLineProjection, Type,
    },
    native::lower::{
        FieldLayout, FileFoldCode, Function, LINE_DATA_ERROR, LINE_REJECTED, llvm_type,
    },
};
use order::OrderContext;
use std::{borrow::Cow, collections::BTreeMap, fmt::Write};

// The private runner uses bits 0–3 for advancement and output.
const STOP: i32 = 16;

// Only the callback can access the borrowed fields. The C runner receives a
// pointer to this storage and keeps any loaned row alive through that callback.
struct PairContext<'a> {
    storage: String,
    captures: Captures,
    slots: Vec<ProjectionSlot<'a>>,
    order: Option<OrderContext<'a>>,
}

struct ProjectionSlot<'a> {
    index: usize,
    input: &'a PairedLineInput,
    projection: &'a PairedLineProjection,
    ty: Cow<'static, str>,
}

impl<'a> PairContext<'a> {
    fn new(
        graph: &Graph,
        state: &str,
        left: &'a PairedLineInput,
        right: &'a PairedLineInput,
        order: Option<&'a PairedLineOrder>,
        captures: &[LineCapture],
        outcome: Option<&PairedLineOutcome>,
    ) -> Self {
        let captures = Captures::new(graph, captures);
        let slots: Vec<_> = [left, right]
            .into_iter()
            .filter_map(|input| Some((input, input.projection.as_ref()?)))
            .enumerate()
            .map(|(offset, (input, projection))| ProjectionSlot {
                index: captures.next_field() + offset,
                ty: llvm_type(fold_state_type(graph, projection.binding)),
                input,
                projection,
            })
            .collect();
        let order = order.map(|order| {
            let track_issue = outcome.is_some_and(|outcome| outcome.key_error.is_some());
            OrderContext::new(
                graph,
                order,
                captures.next_field() + slots.len(),
                track_issue,
            )
        });
        let fields: Vec<_> = slots
            .iter()
            .map(|slot| format!("{{ i1, {}, {} }}", slot.ty, slot.ty))
            .chain(order.iter().map(OrderContext::layout))
            .collect();
        let storage = captures.storage(state, fields.iter().map(String::as_str));
        Self {
            storage,
            captures,
            slots,
            order,
        }
    }

    fn initialize(&self, code: &mut Function<'_>, fold: Id) {
        let storage = &self.storage;
        self.captures.store(code, storage, fold);
        let view = llvm_type(Type::ByteView);
        for slot in &self.slots {
            let binding = slot.projection.binding;
            let index = slot.index;
            let ty = &slot.ty;
            writeln!(code.body, r#"  %empty_pair_{binding} = call {ty} @mizume.pair.absent.{binding}({view} zeroinitializer)
  %valid_pair_{binding} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {index}, i32 0
  %current_pair_{binding} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {index}, i32 1
  %absent_pair_{binding} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {index}, i32 2
  store i1 false, ptr %valid_pair_{binding}
  store {ty} %empty_pair_{binding}, ptr %current_pair_{binding}
  store {ty} %empty_pair_{binding}, ptr %absent_pair_{binding}"#).unwrap();
        }
        if let Some(order) = &self.order {
            order.initialize(code, storage, fold);
        }
    }

    fn bind(
        &self,
        graph: &Graph,
        fields: &BTreeMap<Id, FieldLayout>,
        state: Id,
        state_type: &str,
        view: &str,
        module: &mut String,
        body: &mut String,
        parameters: (&mut String, &mut String),
    ) {
        let (signature, arguments) = parameters;
        let storage = &self.storage;
        for slot in &self.slots {
            let projection = slot.projection;
            let input = slot.input;
            let prior_present = input
                .previous
                .as_ref()
                .expect("projection has history")
                .present;
            let binding = projection.binding;
            let index = slot.index;
            let ty = &slot.ty;
            let row = input.binding;
            let present = input.present;
            let terminated = input
                .terminated
                .map_or_else(String::new, |id| format!(", i1 %param_{id}"));
            let mut prepare = Function::new(graph, fields, None, FileFoldCode::default());
            let prepared = prepare.expression(projection.value);
            let mut absent = Function::new(graph, fields, None, FileFoldCode::default());
            let empty = absent.expression(projection.absent);
            module.push_str(&prepare.constants);
            module.push_str(&absent.constants);
            writeln!(module, r#"
define internal {ty} @mizume.pair.prepare.{binding}({state_type} %param_{state}, {view} %param_{row}, i1 %param_{present}{terminated}) {{
entry:
{}{allocation}  ret {ty} {prepared}
}}
define internal {ty} @mizume.pair.absent.{binding}({view} %param_{row}) {{
entry:
{}{empty_body}  ret {ty} {empty}
}}
"#, prepare.allocas, absent.allocas, allocation=prepare.body, empty_body=absent.body).unwrap();
            writeln!(body, r#"  %valid_slot_{binding} = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 0
  %current_slot_{binding} = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 1
  %absent_slot_{binding} = getelementptr inbounds {storage}, ptr %state, i32 0, i32 {index}, i32 2
  %was_valid_{binding} = load i1, ptr %valid_slot_{binding}
  %old_projection_{binding} = load {ty}, ptr %current_slot_{binding}
  %absent_projection_{binding} = load {ty}, ptr %absent_slot_{binding}
  %was_missing_{binding} = xor i1 %was_valid_{binding}, true
  %changed_row_{binding} = or i1 %was_missing_{binding}, %param_{prior_present}
  %need_projection_{binding} = and i1 %param_{present}, %changed_row_{binding}
  br i1 %need_projection_{binding}, label %prepare_{binding}, label %keep_{binding}
prepare_{binding}:
  %new_projection_{binding} = call {ty} @mizume.pair.prepare.{binding}({state_type} %previous, {view} %param_{row}, i1 %param_{present}{terminated})
  br label %projected_{binding}
keep_{binding}:
  %kept_projection_{binding} = select i1 %param_{present}, {ty} %old_projection_{binding}, {ty} %absent_projection_{binding}
  br label %projected_{binding}
projected_{binding}:
  %param_{binding} = phi {ty} [ %new_projection_{binding}, %prepare_{binding} ], [ %kept_projection_{binding}, %keep_{binding} ]
  store {ty} %param_{binding}, ptr %current_slot_{binding}
  store i1 %param_{present}, ptr %valid_slot_{binding}"#).unwrap();
            if let Some(previous) = projection.previous {
                writeln!(body, "  %param_{previous} = select i1 %param_{prior_present}, {ty} %old_projection_{binding}, {ty} %absent_projection_{binding}").unwrap();
            }
            for binding in [Some(binding), projection.previous].into_iter().flatten() {
                write!(signature, ", {ty} %param_{binding}").unwrap();
                write!(arguments, ", {ty} %param_{binding}").unwrap();
            }
        }
    }
}

pub(in crate::native::lower) fn emit_value(code: &mut Function<'_>, id: Id, node: &Node) {
    let Node::FoldLinePair {
        left,
        right,
        order,
        captures,
        initial,
        state,
        max_buffer_bytes,
        max_line_bytes,
        status,
        outcome,
        output,
        ..
    } = node
    else {
        unreachable!("only paired line folds have paired values");
    };
    let history = u8::from(left.previous.is_some()) | (u8::from(right.previous.is_some()) << 1);
    let ensure_lf = u8::from(output.as_ref().is_some_and(|output| output.ensure_lf));
    let left_path = code.expression(left.path);
    let right_path = code.expression(right.path);
    let initial = code.expression(*initial);
    let state_type = llvm_type(fold_state_type(code.graph, *state));
    let capacity = code
        .file_fold
        .buffer_cap
        .map_or(*max_buffer_bytes, |host| host.min(*max_buffer_bytes));
    let may_fail = status.is_some() || outcome.is_some();
    let exits = u8::from(!may_fail);
    // These values select the line_pair_sink in the file runtime.
    let sink = output
        .as_ref()
        .map_or(0, |output| if output.candidate { 2 } else { 1 });
    let context = PairContext::new(
        code.graph,
        &state_type,
        left,
        right,
        order.as_ref(),
        captures,
        outcome.as_ref(),
    );
    writeln!(
        code.allocas,
        "  %fold_state_{id} = alloca {}",
        context.storage
    )
    .unwrap();
    let (left_source, left_budget) =
        code.input_path(&format!("left_file_{id}"), &left_path, left.stdin_max_bytes);
    let (right_source, right_budget) = code.input_path(
        &format!("right_file_{id}"),
        &right_path,
        right.stdin_max_bytes,
    );
    let (destination, output_limit) = if let Some(output) = output {
        (
            output.path.map_or_else(
                || "null".to_owned(),
                |path| code.output_path(id, path, output.stdout_on_dash),
            ),
            output.max_bytes,
        )
    } else {
        ("null".to_owned(), 0)
    };
    context.initialize(code, id);
    writeln!(code.body,
        "  store {state_type} {initial}, ptr %fold_state_{id}\n  %file_status_{id} = call i32 @mizume_file_line_pair(ptr {left_source}, ptr {left_budget}, ptr {right_source}, ptr {right_budget}, ptr %fold_state_{id}, ptr @mizume.line_pair.step.{id}, i32 {capacity}, i32 {max_line_bytes}, i32 {exits}, ptr {destination}, i64 {output_limit}, i32 {history}, i32 {ensure_lf}, i32 {sink})"
    ).unwrap();
    let rejected = output.as_ref().and_then(|output| output.rejected_state);
    if let Some(outcome) = outcome {
        let public_status = code.observe_fold_result(id, &state_type, rejected);
        let issue = context
            .order
            .as_ref()
            .and_then(|order| order.issue_value(code, &context.storage, id));
        outcome::emit(code, id, outcome, &public_status, issue);
    } else {
        code.read_fold_result(id, &state_type, &initial, *status, rejected);
    }
    code.save_published_output(
        id,
        may_fail,
        output.as_ref().and_then(|output| output.stdout_used),
        None,
    );
}

pub(in crate::native::lower) fn emit(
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
        order,
        captures,
        outcome,
        output,
        until,
        ..
    } = node
    else {
        unreachable!("only paired line folds have paired callbacks");
    };
    let state_type = llvm_type(fold_state_type(graph, *state));
    let view_type = llvm_type(Type::ByteView);
    let mut signature = format!("{state_type} %param_{state}");
    let mut arguments = String::new();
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
            bind_rows.push_str(&super::lines::load_previous(
                label, index, previous, &view_type,
            ));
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

    let context = PairContext::new(
        graph,
        &state_type,
        left,
        right,
        order.as_ref(),
        captures,
        outcome.as_ref(),
    );
    context.bind(
        graph,
        fields,
        *state,
        &state_type,
        &view_type,
        module,
        &mut bind_rows,
        (&mut signature, &mut arguments),
    );

    context
        .captures
        .load(&context.storage, "%state", &mut bind_rows);
    let captured_parameters = context.captures.parameters();
    arguments.push_str(&captured_parameters);
    signature.push_str(&captured_parameters);
    if let Some(order) = &context.order {
        order.emit_key_reader(graph, fields, id, module);
        order.bind_selection(&context.storage, id, [left, right], &mut bind_rows);
        let selection_parameters = order.parameters();
        signature.push_str(&selection_parameters);
        arguments.push_str(&selection_parameters);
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
            LINE_DATA_ERROR
        };
        writeln!(advancing.body,
            "  br i1 {reject}, label %reject, label %advance_rows\nreject:\n  ret i32 {rejection}\nadvance_rows:").unwrap();
    }
    if let Some(until) = until {
        let stop = advancing.expression(*until);
        writeln!(advancing.body,
            "  br i1 {stop}, label %stopped, label %advance_inputs\nstopped:\n  store i32 {STOP}, ptr %decision_address\n  ret i32 0\nadvance_inputs:").unwrap();
    }
    if let Some(output) = output
        && let Some(render) = &output.render
    {
        let mut parts = Cow::Borrowed(render.parts.as_slice());
        if output.ensure_lf {
            parts.to_mut().push(LinePart::Literal {
                bytes: vec![b'\n'],
                when: None,
            });
        }
        let mut renderer = Function::new(graph, fields, None, FileFoldCode::default());
        let when = renderer.expression(render.when);
        super::lines::emit_parts(&mut renderer, id, Some(&when), &parts, 0);
        module.push_str(&renderer.constants);
        writeln!(
            module,
            "define internal i32 @mizume.line_pair.render.{id}({signature}, ptr %output) {{\nentry:\n{}{}\n}}",
            renderer.allocas,
            renderer.body
        ).unwrap();
        writeln!(
            advancing.body,
            "  %render_status = call i32 @mizume.line_pair.render.{id}({state_type} %param_{state}{arguments}, ptr %output)\n  %rendered = icmp eq i32 %render_status, 0\n  br i1 %rendered, label %render_done, label %render_failed\nrender_failed:\n  ret i32 %render_status\nrender_done:"
        ).unwrap();
    }

    let decisions = if let Some(order) = &context.order {
        order.selected().map(|binding| format!("%param_{binding}"))
    } else {
        [left, right].map(|input| {
            input.advance.map_or_else(
                || "true".to_owned(),
                |advance| advancing.expression(advance),
            )
        })
    };
    let mut keep = ["false".to_owned(), "false".to_owned()];
    if let Some(output) = output {
        for (index, (selected, expression)) in keep
            .iter_mut()
            .zip([output.keep_left, output.keep_right])
            .enumerate()
        {
            if let Some(expression) = expression {
                let value = advancing.expression(expression);
                *selected = if context.order.is_some() {
                    let kept = format!("%keep_selected_{index}");
                    writeln!(
                        advancing.body,
                        "  {kept} = and i1 {value}, {}",
                        decisions[index]
                    )
                    .unwrap();
                    kept
                } else {
                    value
                };
            }
        }
    }
    module.push_str(&advancing.constants);
    let [left_advance, right_advance] = decisions;
    let [keep_left, keep_right] = keep;
    writeln!(module,
        r#"
define internal i32 @mizume.line_pair.step.{id}(ptr %state, ptr %left, i64 %left_length, i32 %left_flags, ptr %right, i64 %right_length, i32 %right_flags, ptr %history, i32 %left_advanced, i32 %right_advanced, ptr %output, ptr %decision_address) {{
entry:
  %previous = load {state_type}, ptr %state
{bind_rows}  %param_{state} = call {state_type} @mizume.line_pair.update.{id}({state_type} %previous{arguments})
  store {state_type} %param_{state}, ptr %state
{}  %left_advance = zext i1 {left_advance} to i32
  %right_advance = select i1 {right_advance}, i32 2, i32 0
  %advance = or i32 %left_advance, %right_advance
  %keep_left = select i1 {keep_left}, i32 4, i32 0
  %keep_right = select i1 {keep_right}, i32 8, i32 0
  %keep = or i32 %keep_left, %keep_right
  %decision = or i32 %advance, %keep
  store i32 %decision, ptr %decision_address
  ret i32 0
}}"#,
        advancing.body,
    ).unwrap();
}
