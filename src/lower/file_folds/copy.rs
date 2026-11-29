//! Emit a specialized ordered scan and the operation that applies its summary.
use super::{CopySchedule, Id, Type, llvm_type};
use crate::native::affine_fold::schedule::CopyAction;
use std::{collections::BTreeMap, fmt::Write};

pub(super) fn emit(id: Id, state: Type, layout: &CopySchedule, module: &mut String) -> usize {
    let prefix = format!("@mizume.fold.copy.{id}");
    let modes = layout.modes;
    let words = layout.words.len();
    let width = 1 + words * 2;
    emit_scan(&prefix, layout, module);
    writeln!(module,
        "{prefix}.layout = private constant {{ i32, i32, ptr }} {{ i32 {modes}, i32 {words}, ptr {prefix}.scan }}"
    ).unwrap();
    for (field, _, values) in &layout.controls {
        let values = values
            .iter()
            .map(|&value| format!("i32 {}", value as i32))
            .collect::<Vec<_>>();
        writeln!(
            module,
            "{prefix}.control{field} = private constant [{modes} x i32] [{}]",
            values.join(", ")
        )
        .unwrap();
    }
    writeln!(module,
        "define internal void @mizume.fold.summary.{id}(ptr %summary, ptr %data, i64 %length) {{\nentry:\n  call void @mizume_fold_copy_summary(ptr %summary, ptr %data, i64 %length, ptr {prefix}.layout)\n  ret void\n}}"
    ).unwrap();

    let ty = llvm_type(state);
    writeln!(module, "define internal void @mizume.fold.merge.{id}(ptr %state, ptr %summary, i64 %length, ptr %powers) {{\nentry:\n  %original = load {ty}, ptr %state\n  %words = alloca [{} x i32]", words + 1).unwrap();
    for (field, _, _) in &layout.controls {
        writeln!(
            module,
            "  %control{field} = extractvalue {ty} %original, {field}"
        )
        .unwrap();
    }
    // A serial or parallel prefix beginning with the literal seed can only
    // reach a control state in this table.
    let mut mode = "0".to_owned();
    for index in 1..modes {
        let mut matched = "true".to_owned();
        for (field, field_ty, values) in &layout.controls {
            let name = format!("%case{index}_{field}");
            writeln!(module,
                "  {name}_same = icmp eq {} %control{field}, {}\n  {name} = and i1 {matched}, {name}_same",
                llvm_type(*field_ty), values[index] as i32
            ).unwrap();
            matched = name;
        }
        let next = format!("%mode{index}");
        writeln!(
            module,
            "  {next} = select i1 {matched}, i64 {index}, i64 {mode}"
        )
        .unwrap();
        mode = next;
    }
    writeln!(module,
        "  %start = mul i64 {mode}, {width}\n  %selected = getelementptr i32, ptr %summary, i64 %start\n  %next_mode = load i32, ptr %selected"
    ).unwrap();
    for (word, field) in layout.words.iter().enumerate() {
        writeln!(module,
            "  %old{field} = extractvalue {ty} %original, {field}\n  %word{word} = getelementptr i32, ptr %words, i64 {word}\n  store i32 %old{field}, ptr %word{word}"
        ).unwrap();
    }
    writeln!(
        module,
        "  %zero = getelementptr i32, ptr %words, i64 {words}\n  store i32 0, ptr %zero"
    )
    .unwrap();

    let mut record = "%original".to_owned();
    for (word, field) in layout.words.iter().enumerate() {
        let start = 1 + word * 2;
        writeln!(module,
            "  %source_slot{field} = getelementptr i32, ptr %selected, i64 {start}\n  %delta_slot{field} = getelementptr i32, ptr %selected, i64 {}\n  %source{field} = load i32, ptr %source_slot{field}\n  %delta{field} = load i32, ptr %delta_slot{field}\n  %word_index{field} = getelementptr i32, ptr %words, i32 %source{field}\n  %input{field} = load i32, ptr %word_index{field}\n  %new{field} = add i32 %input{field}, %delta{field}\n  %merged{field} = insertvalue {ty} {record}, i32 %new{field}, {field}",
            start + 1
        ).unwrap();
        record = format!("%merged{field}");
    }
    for (field, field_ty, _) in &layout.controls {
        writeln!(module,
            "  %control_slot{field} = getelementptr i32, ptr {prefix}.control{field}, i32 %next_mode\n  %next_value{field} = load i32, ptr %control_slot{field}"
        ).unwrap();
        let value = if *field_ty == Type::Bool {
            writeln!(
                module,
                "  %next_flag{field} = trunc i32 %next_value{field} to i1"
            )
            .unwrap();
            format!("%next_flag{field}")
        } else {
            format!("%next_value{field}")
        };
        writeln!(
            module,
            "  %merged{field} = insertvalue {ty} {record}, {} {value}, {field}",
            llvm_type(*field_ty)
        )
        .unwrap();
        record = format!("%merged{field}");
    }
    writeln!(module, "  store {ty} {record}, ptr %state\n  ret void\n}}").unwrap();
    modes * width
}

const RUN_WIDTH: usize = 16;
const BLOCK_WIDTH: u32 = 4;

#[derive(Clone, Default)]
struct Actions {
    numbers: BTreeMap<CopyAction, usize>,
    ordered: Vec<CopyAction>,
}

impl Actions {
    fn push(&mut self, action: &CopyAction) -> usize {
        *self.numbers.entry(action.clone()).or_insert_with(|| {
            let index = self.ordered.len();
            self.ordered.push(action.clone());
            index
        })
    }
}

fn emit_scan(name: &str, layout: &CopySchedule, module: &mut String) {
    let words = layout.words.len();
    let transitions = &layout.transitions;
    let mut actions = Actions::default();
    let single = transitions
        .iter()
        .map(|action| actions.push(action))
        .collect::<Vec<_>>();
    let cells = (0..layout.modes)
        .flat_map(|mode| {
            let single = &single;
            layout
                .classes
                .iter()
                .map(move |&class| single[mode * layout.class_count + usize::from(class)])
        })
        .collect::<Vec<_>>();
    emit_keys(name, "single", &cells, module);

    let mut counts = vec![0; layout.class_count];
    for &class in &layout.classes {
        counts[usize::from(class)] += 1;
    }
    let (common, &count) = counts
        .iter()
        .enumerate()
        .max_by_key(|&(_, count)| count)
        .unwrap();
    let repeat = 256 - count <= 6;
    if repeat {
        let uniform = (0..layout.modes)
            .map(|start| {
                let at = |mode| &transitions[mode * layout.class_count + common];
                let mut action = at(start).clone();
                for _ in 1..RUN_WIDTH {
                    action = action.then(at(action.mode));
                }
                actions.push(&action)
            })
            .collect::<Vec<_>>();
        emit_keys(name, "uniform", &uniform, module);
    }

    let block = block_keys(layout, transitions, &mut actions);
    if let Some(keys) = &block {
        let classes = layout
            .classes
            .iter()
            .map(|class| format!("i8 {class}"))
            .collect::<Vec<_>>();
        writeln!(
            module,
            "{name}.class = private constant [256 x i8] [{}]",
            classes.join(", ")
        )
        .unwrap();
        emit_keys(name, "block", keys, module);
    }

    writeln!(
        module,
        "define internal void {name}.scan(ptr %summary, ptr %data, i64 %size) {{\nentry:"
    )
    .unwrap();
    let slots = 1 + words * 2;
    for slot in 0..slots {
        writeln!(module, "  %slot{slot} = getelementptr i32, ptr %summary, i64 {slot}\n  %initial{slot} = load i32, ptr %slot{slot}").unwrap();
    }
    module.push_str(
        "  br label %loop\nloop:\n  %index = phi i64 [ 0, %entry ], [ %advance, %join ]\n",
    );
    for slot in 0..slots {
        writeln!(
            module,
            "  %current{slot} = phi i32 [ %initial{slot}, %entry ], [ %next{slot}, %join ]"
        )
        .unwrap();
    }
    module.push_str("  %more = icmp ult i64 %index, %size\n  br i1 %more, label %check, label %exit\ncheck:\n  %input = getelementptr i8, ptr %data, i64 %index\n");
    let groups = block.is_some();
    let next = if groups { "check_group" } else { "one" };
    if repeat || groups {
        module.push_str("  %remaining = sub i64 %size, %index\n");
    }
    if repeat {
        writeln!(module, "  %enough = icmp uge i64 %remaining, {RUN_WIDTH}\n  br i1 %enough, label %run, label %{next}\nrun:").unwrap();
        let special = layout
            .classes
            .iter()
            .enumerate()
            .filter_map(|(byte, &class)| (usize::from(class) != common).then_some(byte as u8));
        emit_run_test(special, next, module);
        writeln!(module, "large:\n  %long_at = getelementptr i16, ptr {name}.uniform, i32 %current0\n  %long_key = load i16, ptr %long_at\n  br label %select").unwrap();
    } else {
        writeln!(module, "  br label %{next}").unwrap();
    }
    if groups {
        emit_block_test(name, layout.class_count, module);
    }
    writeln!(module, "one:\n  %octet = load i8, ptr %input\n  %octet32 = zext i8 %octet to i32\n  %row = shl i32 %current0, 8\n  %offset = or i32 %row, %octet32\n  %single_at = getelementptr i16, ptr {name}.single, i32 %offset\n  %single_key = load i16, ptr %single_at\n  br label %select\nselect:").unwrap();
    let (key, consumed) = if repeat || groups {
        let mut keys = "[ %single_key, %one ]".to_owned();
        let mut sizes = "[ 1, %one ]".to_owned();
        if repeat {
            keys.push_str(", [ %long_key, %large ]");
            write!(sizes, ", [ {RUN_WIDTH}, %large ]").unwrap();
        }
        if groups {
            keys.push_str(", [ %group_key, %group ]");
            write!(sizes, ", [ {BLOCK_WIDTH}, %group ]").unwrap();
        }
        writeln!(
            module,
            "  %key = phi i16 {keys}\n  %consumed = phi i64 {sizes}"
        )
        .unwrap();
        ("%key", "%consumed")
    } else {
        ("%single_key", "1")
    };
    writeln!(module, "  switch i16 {key}, label %invalid [").unwrap();
    for index in 0..actions.ordered.len() {
        writeln!(module, "    i16 {index}, label %action{index}").unwrap();
    }
    module.push_str("  ]\ninvalid:\n  unreachable\n");
    let incoming = emit_actions(&actions.ordered, slots, module);
    module.push_str("join:\n");
    for (slot, values) in incoming.iter().enumerate() {
        writeln!(module, "  %next{slot} = phi i32 {}", values.join(", ")).unwrap();
    }
    writeln!(
        module,
        "  %advance = add i64 %index, {consumed}\n  br label %loop\nexit:"
    )
    .unwrap();
    for slot in 0..slots {
        writeln!(module, "  store i32 %current{slot}, ptr %slot{slot}").unwrap();
    }
    module.push_str("  ret void\n}\n");
}

fn emit_keys(name: &str, suffix: &str, keys: &[usize], module: &mut String) {
    let values = keys
        .iter()
        .map(|key| format!("i16 {key}"))
        .collect::<Vec<_>>();
    writeln!(
        module,
        "{name}.{suffix} = private constant [{} x i16] [{}]",
        keys.len(),
        values.join(", ")
    )
    .unwrap();
}

/// Limit both the data table and the generated action branches.
fn block_keys(
    layout: &CopySchedule,
    transitions: &[CopyAction],
    actions: &mut Actions,
) -> Option<Vec<usize>> {
    let classes = layout.class_count;
    let blocks = classes.pow(BLOCK_WIDTH);
    if classes < 2 || layout.modes * blocks > 8192 {
        return None;
    }
    let mut trial = actions.clone();
    let mut keys = Vec::new();
    let place = classes.pow(BLOCK_WIDTH - 1);
    for start in 0..layout.modes {
        for block in 0..blocks {
            let mut action = transitions[start * classes + block / place].clone();
            let mut divisor = place;
            for _ in 1..BLOCK_WIDTH {
                divisor /= classes;
                let next = &transitions[action.mode * classes + (block / divisor) % classes];
                action = action.then(next);
            }
            keys.push(trial.push(&action));
            if trial.ordered.len() > 192 {
                return None;
            }
        }
    }
    *actions = trial;
    Some(keys)
}

fn emit_block_test(name: &str, classes: usize, module: &mut String) {
    writeln!(module, "check_group:\n  %four = icmp uge i64 %remaining, {BLOCK_WIDTH}\n  br i1 %four, label %group, label %one\ngroup:").unwrap();
    let mut index = "%current0".to_owned();
    for byte in 0..BLOCK_WIDTH {
        writeln!(module,
            "  %group_byte_at{byte} = getelementptr i8, ptr %input, i64 {byte}\n  %group_byte{byte} = load i8, ptr %group_byte_at{byte}\n  %group_octet{byte} = zext i8 %group_byte{byte} to i32\n  %group_class_at{byte} = getelementptr i8, ptr {name}.class, i32 %group_octet{byte}\n  %group_class{byte} = load i8, ptr %group_class_at{byte}\n  %group_digit{byte} = zext i8 %group_class{byte} to i32\n  %group_base{byte} = mul i32 {index}, {classes}\n  %group_index{byte} = add i32 %group_base{byte}, %group_digit{byte}"
        ).unwrap();
        index = format!("%group_index{byte}");
    }
    writeln!(module, "  %group_key_at = getelementptr i16, ptr {name}.block, i32 {index}\n  %group_key = load i16, ptr %group_key_at\n  br label %select").unwrap();
}

fn emit_run_test(special: impl Iterator<Item = u8>, next: &str, module: &mut String) {
    let mut combined = None::<String>;
    for (index, byte) in special.enumerate() {
        if index == 0 {
            writeln!(
                module,
                "  %bytes = load <{RUN_WIDTH} x i8>, ptr %input, align 1"
            )
            .unwrap();
        }
        let constant = vec![format!("i8 {}", byte as i8); RUN_WIDTH].join(", ");
        writeln!(
            module,
            "  %mark{index} = icmp eq <{RUN_WIDTH} x i8> %bytes, <{constant}>"
        )
        .unwrap();
        let mask = if let Some(previous) = combined {
            writeln!(
                module,
                "  %mask{index} = or <{RUN_WIDTH} x i1> {previous}, %mark{index}"
            )
            .unwrap();
            format!("%mask{index}")
        } else {
            format!("%mark{index}")
        };
        combined = Some(mask);
    }
    if let Some(mask) = combined {
        writeln!(module, "  %non_uniform = call i1 @llvm.vector.reduce.or.v{RUN_WIDTH}i1(<{RUN_WIDTH} x i1> {mask})\n  br i1 %non_uniform, label %{next}, label %large").unwrap();
    } else {
        module.push_str("  br label %large\n");
    }
}

fn emit_actions(actions: &[CopyAction], slots: usize, module: &mut String) -> Vec<Vec<String>> {
    let mut incoming = vec![Vec::new(); slots];
    for (index, action) in actions.iter().enumerate() {
        writeln!(module, "action{index}:").unwrap();
        incoming[0].push(format!("[ {}, %action{index} ]", action.mode));
        for (word, &(source, offset)) in action.words.iter().enumerate() {
            let (new_source, new_offset) = if source == action.words.len() {
                (source.to_string(), (offset as i32).to_string())
            } else {
                let source_slot = 1 + 2 * source;
                let delta = if offset == 0 {
                    format!("%current{}", source_slot + 1)
                } else {
                    let name = format!("%delta{index}_{word}");
                    writeln!(
                        module,
                        "  {name} = add i32 %current{}, {}",
                        source_slot + 1,
                        offset as i32
                    )
                    .unwrap();
                    name
                };
                (format!("%current{source_slot}"), delta)
            };
            incoming[1 + word * 2].push(format!("[ {new_source}, %action{index} ]"));
            incoming[2 + word * 2].push(format!("[ {new_offset}, %action{index} ]"));
        }
        module.push_str("  br label %join\n");
    }
    incoming
}
