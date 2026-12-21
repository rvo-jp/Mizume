//! Emit a verified byte-history scan for the suffix of a copy summary.
use crate::native::affine_fold::schedule::{CopySchedule, LocalScan, Mask};
use std::{
    collections::BTreeMap,
    fmt::{self, Write},
};

const WIDTH: usize = 16;

fn splat(ty: &str, value: i32) -> String {
    let items = vec![format!("{ty} {value}"); WIDTH].join(", ");
    format!("<{items}>")
}

struct Vector<'a> {
    module: &'a mut String,
    serial: usize,
    tests: BTreeMap<(usize, Mask), String>,
}

impl Vector<'_> {
    fn assign(&mut self, statement: fmt::Arguments<'_>) -> String {
        let label = format!("%test{}", self.serial);
        self.serial += 1;
        writeln!(self.module, "  {label} = {statement}").unwrap();
        label
    }

    fn join(&mut self, op: &str, left: &str, right: &str) -> String {
        self.assign(format_args!("{op} <{WIDTH} x i1> {left}, {right}"))
    }

    fn octets(&mut self, distance: usize, mask: Mask) -> String {
        if let Some(cached) = self.tests.get(&(distance, mask)) {
            return cached.clone();
        }
        let vector = format!("%bytes{distance}");
        let mut ranges = mask.ranges().into_iter();
        let union = ranges.next().map_or_else(
            || "zeroinitializer".to_owned(),
            |(start, end)| {
                let first = self.range(&vector, start, end);
                ranges.fold(first, |union, (start, end)| {
                    let inside = self.range(&vector, start, end);
                    self.join("or", &union, &inside)
                })
            },
        );
        self.tests.insert((distance, mask), union.clone());
        union
    }

    fn range(&mut self, vector: &str, start: u8, end: u8) -> String {
        let cmp = |this: &mut Self, comparison, byte: u8| {
            let value = splat("i8", i32::from(byte as i8));
            this.assign(format_args!(
                "icmp {comparison} <{WIDTH} x i8> {vector}, {value}"
            ))
        };
        match (start, end) {
            (0, u8::MAX) => splat("i1", 1),
            (low, high) if low == high => cmp(self, "eq", low),
            (0, high) => cmp(self, "ule", high),
            (low, u8::MAX) => cmp(self, "uge", low),
            (low, high) => {
                let lower = cmp(self, "uge", low);
                let upper = cmp(self, "ule", high);
                self.join("and", &lower, &upper)
            }
        }
    }
}

fn bulk_range(layout: &CopySchedule, plan: &LocalScan) -> Option<(u8, u8, usize)> {
    (0..layout.class_count)
        .filter(|&class| layout.transitions[class].mode == 0)
        .filter_map(|class| {
            let member = |value: u8| usize::from(value) == class;
            let low = layout.classes.iter().position(|&value| member(value))?;
            let high = layout.classes.iter().rposition(|&value| member(value))?;
            if plan.continuations.contains(low as u8) {
                return None;
            }
            layout.classes[low..=high]
                .iter()
                .all(|&value| member(value))
                .then_some((low as u8, high as u8, class))
        })
        .max_by_key(|&(low, high, _)| high - low)
}

fn emit_bulk(
    (low, high, class): (u8, u8, usize),
    layout: &CopySchedule,
    plan: &LocalScan,
    module: &mut String,
) {
    let low_scalar = low as i8;
    let high_scalar = high as i8;
    let low_vector = splat("i8", i32::from(low_scalar));
    let high_vector = splat("i8", i32::from(high_scalar));
    writeln!(module,
        "  %first = load i8, ptr %here\n           %first_low = icmp uge i8 %first, {low_scalar}\n           %first_high = icmp ule i8 %first, {high_scalar}\n           %first_matches = and i1 %first_low, %first_high\n           br i1 %first_matches, label %test_bulk, label %full\n         test_bulk:\n           %prior_at = getelementptr i8, ptr %here, i64 -1\n           %prior = load i8, ptr %prior_at\n           %prior_low = icmp uge i8 %prior, {low_scalar}\n           %prior_high = icmp ule i8 %prior, {high_scalar}\n           %prior_matches = and i1 %prior_low, %prior_high\n           %bulk_low = icmp uge <{WIDTH} x i8> %bytes0, {low_vector}\n           %bulk_high = icmp ule <{WIDTH} x i8> %bytes0, {high_vector}\n           %bulk_masks = and <{WIDTH} x i1> %bulk_low, %bulk_high\n           %bulk_matches = call i1 @llvm.vector.reduce.and.v16i1(<{WIDTH} x i1> %bulk_masks)\n           %bulk_use = and i1 %prior_matches, %bulk_matches\n           br i1 %bulk_use, label %bulk, label %full\n         bulk:\n           %bulk_next = add i64 %index, {WIDTH}"
    ).unwrap();
    for counter in &plan.counters {
        let word = counter.word;
        let advance = layout.transitions[class].words[word].1 * WIDTH as u32;
        writeln!(
            module,
            "  %bulk_count{word} = add i32 %count{word}, {advance}"
        )
        .unwrap();
    }
    module.push_str("  br label %scan\nfull:\n");
}

pub(super) fn emit(name: &str, layout: &CopySchedule, plan: &LocalScan, module: &mut String) {
    let bulk = bulk_range(layout, plan);
    let bulk_next = bulk.map_or("", |_| ", [%bulk_next, %bulk]");
    let classes = layout.class_count;
    let classes_data = layout
        .classes
        .iter()
        .map(|&class| format!("i8 {class}"))
        .collect::<Vec<_>>()
        .join(", ");
    let history = plan
        .histories
        .iter()
        .map(|&mode| format!("i16 {mode}"))
        .collect::<Vec<_>>()
        .join(", ");
    let history_len = plan.histories.len();
    let leaders = (0..=u8::MAX)
        .map(|byte| format!("i8 {}", u8::from(plan.starts.contains(byte))))
        .collect::<Vec<_>>()
        .join(", ");
    writeln!(module, "{name}.history_classes = private constant [256 x i8] [{classes_data}]\n                      {name}.histories = private constant [{history_len} x i16] [{history}]\n                      {name}.leaders = private constant [256 x i8] [{leaders}]").unwrap();

    if plan.overlapping_octets && !plan.captures.is_empty() {
        let flags = (0..=u8::MAX)
            .map(|byte| {
                let distances = plan
                    .needs
                    .iter()
                    .enumerate()
                    .fold(0u8, |bits, (index, mask)| {
                        bits | (u8::from(mask.contains(byte)) << index)
                    });
                format!("i8 {distances}")
            })
            .collect::<Vec<_>>()
            .join(", ");
        writeln!(
            module,
            "{name}.needs = private constant [256 x i8] [{flags}]"
        )
        .unwrap();
    }

    writeln!(module, "define internal void {name}.tail(ptr %summary, ptr %data, i64 %length) {{\n                      entry:\n  %mode = load i32, ptr %summary\n  %stopped = icmp eq i32 %mode, {}\n                        %offset_at = getelementptr i32, ptr %summary, i32 {}\n                        br i1 %stopped, label %dead, label %scan\n                      dead:\n  %delta = trunc i64 %length to i32\n  store i32 %delta, ptr %offset_at\n  ret void\n                      scan:\n  %index = phi i64 [0, %entry], [%next, %advance]{bulk_next}",
        plan.dead, plan.offset * 2 + 2).unwrap();
    for counter in &plan.counters {
        let word = counter.word;
        let bulk_count = bulk.map_or_else(String::new, |_| format!(", [%bulk_count{word}, %bulk]"));
        writeln!(
            module,
            "  %count{word} = phi i32 [0, %entry], [%updated{word}, %advance]{bulk_count}"
        )
        .unwrap();
    }
    writeln!(module, "  %remaining = sub i64 %length, %index\n                        %enough = icmp uge i64 %remaining, {WIDTH}\n                        %here = getelementptr i8, ptr %data, i64 %index\n                        br i1 %enough, label %check, label %save\ncheck:").unwrap();
    module.push_str("  %bytes0 = load <16 x i8>, ptr %here, align 1\n");
    if let Some(range) = bulk {
        emit_bulk(range, layout, plan, module);
    }
    for distance in 1..=plan.needs.len() {
        writeln!(module, "  %at{distance} = getelementptr i8, ptr %here, i64 -{distance}\n                          %bytes{distance} = load <{WIDTH} x i8>, ptr %at{distance}, align 1").unwrap();
    }

    let mut vector = Vector {
        module,
        serial: 0,
        tests: BTreeMap::new(),
    };
    let starts = vector.octets(0, plan.starts);
    let continues = vector.octets(0, plan.continuations);
    let mut needs = "zeroinitializer".to_owned();
    for (distance, &mask) in plan.needs.iter().enumerate() {
        let recent = vector.octets(distance + 1, mask);
        needs = vector.join("or", &needs, &recent);
    }
    let mut valid = vector.assign(format_args!(
        "select <{WIDTH} x i1> {needs}, <{WIDTH} x i1> {continues}, <{WIDTH} x i1> {starts}"
    ));
    for restriction in &plan.restrictions {
        let required = vector.octets(restriction.distance, restriction.starts);
        let allowed = vector.octets(0, restriction.allowed);
        let irrelevant = vector.assign(format_args!(
            "icmp eq <{WIDTH} x i1> {required}, zeroinitializer"
        ));
        let okay = vector.join("or", &irrelevant, &allowed);
        valid = vector.join("and", &valid, &okay);
    }

    // Test membership in the check block, which dominates the accepted
    // vector's additions. Reuse those masks when several fields count it.
    let root = plan.overlapping_octets.then(|| {
        vector.assign(format_args!(
            "icmp eq <{WIDTH} x i1> {needs}, zeroinitializer"
        ))
    });
    let mut weights = Vec::new();
    for counter in &plan.counters {
        weights.push(
            counter
                .weights
                .iter()
                .map(|weight| {
                    let mut mask = vector.octets(weight.distance, weight.starts);
                    if let Some(root) = &root
                        && weight.distance == 0
                    {
                        mask = vector.join("and", &mask, root);
                    }
                    (mask, splat("i8", i32::from(weight.value)))
                })
                .collect::<Vec<_>>(),
        );
    }
    writeln!(vector.module,
        "  %ok = call i1 @llvm.vector.reduce.and.v16i1(<{WIDTH} x i1> {valid})\n         br i1 %ok, label %advance, label %save\nadvance:").unwrap();
    for (counter, weights) in plan.counters.iter().zip(weights) {
        let word = counter.word;
        let mut counts = "zeroinitializer".to_owned();
        for (mask, weight) in weights {
            let emitted = vector.assign(format_args!(
                "select <{WIDTH} x i1> {mask}, <{WIDTH} x i8> {weight}, <{WIDTH} x i8> zeroinitializer"
            ));
            counts = vector.assign(format_args!("add <{WIDTH} x i8> {counts}, {emitted}"));
        }
        writeln!(vector.module,
            "  %vector_count{word} = call i8 @llvm.vector.reduce.add.v16i8(<{WIDTH} x i8> {counts})\n               %count32_{word} = zext i8 %vector_count{word} to i32\n               %updated{word} = add i32 %count{word}, %count32_{word}").unwrap();
    }
    let module = vector.module;
    writeln!(module, "  %next = add i64 %index, {WIDTH}\n  br label %scan\n                       save:\n  %copied = icmp ne i64 %index, 0\n                         br i1 %copied, label %vector_prefix, label %residual\n                       vector_prefix:").unwrap();
    let mut index = "0".to_owned();
    for distance in 1..=plan.needs.len() {
        writeln!(module,
            "  %past_at{distance} = getelementptr i8, ptr %here, i64 -{distance}\n               %past{distance} = load i8, ptr %past_at{distance}\n               %octet{distance} = zext i8 %past{distance} to i32\n               %class_at{distance} = getelementptr i8, ptr {name}.history_classes, i32 %octet{distance}\n               %class{distance} = load i8, ptr %class_at{distance}\n               %digit{distance} = zext i8 %class{distance} to i32\n               %layout{distance} = mul i32 {index}, {classes}\n               %history{distance} = add i32 %layout{distance}, %digit{distance}").unwrap();
        index = format!("%history{distance}");
    }
    writeln!(module,
        "  %mode_at = getelementptr i16, ptr {name}.histories, i32 {index}\n           %next_mode = load i16, ptr %mode_at\n           %mode32 = zext i16 %next_mode to i32\n           store i32 %mode32, ptr %summary\n           %copied32 = trunc i64 %index to i32\n           store i32 %copied32, ptr %offset_at").unwrap();
    for counter in &plan.counters {
        let word = counter.word;
        writeln!(module,
            "  %count_at{word} = getelementptr i32, ptr %summary, i32 {}\n               store i32 %count{word}, ptr %count_at{word}", word * 2 + 2).unwrap();
    }
    if !plan.captures.is_empty() {
        emit_captures(name, plan, module);
    }
    writeln!(module, "  br label %residual\nresidual:\n                       call void {name}.scan(ptr %summary, ptr %here, i64 %remaining)\n                       ret void\n}}").unwrap();
}

fn emit_captures(name: &str, plan: &LocalScan, module: &mut String) {
    let horizon = plan.needs.len();
    if plan.overlapping_octets {
        // The summary begins after at least 32 scalar bytes.
        for distance in 2..=horizon * 2 + 1 {
            writeln!(module,
                "  %capture_past{distance} = getelementptr i8, ptr %here, i64 -{distance}\n  %capture_byte{distance} = load i8, ptr %capture_past{distance}\n  %capture_index{distance} = zext i8 %capture_byte{distance} to i32\n  %prior_need_at{distance} = getelementptr i8, ptr {name}.needs, i32 %capture_index{distance}\n  %prior_need{distance} = load i8, ptr %prior_need_at{distance}").unwrap();
        }
    }
    let mut last = "0".to_owned();
    for distance in (1..=horizon + 1).rev() {
        writeln!(module,
            "  %lead_at{distance} = getelementptr i8, ptr %here, i64 -{distance}\n  %lead{distance} = load i8, ptr %lead_at{distance}\n  %lead_octet{distance} = zext i8 %lead{distance} to i32\n  %lead_valid_at{distance} = getelementptr i8, ptr {name}.leaders, i32 %lead_octet{distance}\n  %lead_valid{distance} = load i8, ptr %lead_valid_at{distance}\n  %lead_mark{distance} = icmp ne i8 %lead_valid{distance}, 0").unwrap();
        let mark = if plan.overlapping_octets {
            let mut needs = "0".to_owned();
            for index in 0..horizon {
                let source = distance + index + 1;
                let bit = 1u8 << index;
                writeln!(
                    module,
                    "  %d{distance}_flag{index} = and i8 %prior_need{source}, {bit}"
                )
                .unwrap();
                writeln!(
                    module,
                    "  %d{distance}_reaches{index} = or i8 {needs}, %d{distance}_flag{index}"
                )
                .unwrap();
                needs = format!("%d{distance}_reaches{index}");
            }
            writeln!(module,
                "  %d{distance}_root = icmp eq i8 {needs}, 0\n  %d{distance}_leader = and i1 %lead_mark{distance}, %d{distance}_root").unwrap();
            format!("%d{distance}_leader")
        } else {
            format!("%lead_mark{distance}")
        };
        writeln!(module,
            "  %lead_offset{distance} = sub i32 %copied32, {distance}\n  %last{distance} = select i1 {mark}, i32 %lead_offset{distance}, i32 {last}").unwrap();
        last = format!("%last{distance}");
    }
    for &word in &plan.captures {
        writeln!(module,
            "  %capture_src{word} = getelementptr i32, ptr %summary, i32 {}\n  %capture_off{word} = getelementptr i32, ptr %summary, i32 {}\n  store i32 {}, ptr %capture_src{word}\n  store i32 {last}, ptr %capture_off{word}", word * 2 + 1, word * 2 + 2, plan.offset).unwrap();
    }
}
