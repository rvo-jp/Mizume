use crate::native::sha256::{Dispatch, Plan};
use std::fmt::Write;

const WORDS: &str = "<4 x i32>";

pub(super) fn emit(plan: &Plan, module: &mut String) {
    module.push_str(concat!(
        "declare <4 x i32> @llvm.bswap.v4i32(<4 x i32>)\n",
        "declare <4 x i32> @llvm.aarch64.crypto.sha256h(<4 x i32>, <4 x i32>, <4 x i32>)\n",
        "declare <4 x i32> @llvm.aarch64.crypto.sha256h2(<4 x i32>, <4 x i32>, <4 x i32>)\n",
        "declare <4 x i32> @llvm.aarch64.crypto.sha256su0(<4 x i32>, <4 x i32>)\n",
        "declare <4 x i32> @llvm.aarch64.crypto.sha256su1(<4 x i32>, <4 x i32>, <4 x i32>)\n",
    ));
    let function = plan.function;
    let state = format!("%mizume.record.{}", plan.record);
    let name = if plan.dispatch == Dispatch::SharedLibrary {
        emit_resolver(module, &state, function);
        format!("mizume.sha256.checked.{function}")
    } else {
        format!("mizume.fn.{function}")
    };
    let available = if plan.dispatch == Dispatch::Executable {
        // GNU/Linux arm64 exposes the SHA2 instructions through HWCAP bit 6.
        r#"  %features = load i64, ptr @mizume.arm64.hwcap
  %available = and i64 %features, 64
  %has_sha2 = icmp ne i64 %available, 0
  %raw_block = and i1 %full, %raw
  %valid = and i1 %has_sha2, %raw_block"#
    } else {
        "  %valid = and i1 %full, %raw"
    };
    writeln!(
        module,
        r#"define internal {state} @{name}({state} %state, {{ ptr, i64 }} %block, i32 %padding) {{
entry:
  %length = extractvalue {{ ptr, i64 }} %block, 1
  %full = icmp eq i64 %length, 64
  %raw = icmp eq i32 %padding, 0
{available}
  br i1 %valid, label %compress, label %portable
portable:
  %reference = call {state} @mizume.sha256.portable.{function}({state} %state, {{ ptr, i64 }} %block, i32 %padding)
  ret {state} %reference
compress:
  %data = extractvalue {{ ptr, i64 }} %block, 0"#
    )
    .unwrap();
    if plan.dispatch != Dispatch::Direct {
        // Keep instructions out of the baseline functions after optimization.
        writeln!(
            module,
            r#"  %hardware = call {state} @mizume.sha256.hw.{function}({state} %state, ptr %data)
  ret {state} %hardware
}}
define internal {state} @mizume.sha256.hw.{function}({state} %state, ptr %data) noinline "target-features"="+sha2" {{
entry:"#
        )
        .unwrap();
    }

    let mut schedule: [String; 4] = std::array::from_fn(|index| format!("%message{index}"));
    for (index, word) in schedule.iter().enumerate() {
        let offset = index * 16;
        writeln!(
            module,
            r#"  %address{index} = getelementptr inbounds i8, ptr %data, i64 {offset}
  %bytes{index} = load {WORDS}, ptr %address{index}, align 1
  {word} = call {WORDS} @llvm.bswap.v4i32({WORDS} %bytes{index})"#
        )
        .unwrap();
    }

    let initial_front = seed_words(module, &state, "front", 0);
    let initial_back = seed_words(module, &state, "back", 4);
    let mut front = initial_front.clone();
    let mut back = initial_back.clone();
    // Each instruction covers four rounds. Schedule updates recycle the group
    // consumed in this step for rounds 16 positions later.
    for (group, constants) in plan.round_constants.chunks_exact(4).enumerate() {
        let slot = group % schedule.len();
        let [a, b, c, d] = constants else {
            unreachable!("four round constants")
        };
        writeln!(
            module,
            r#"  %round{group} = add {WORDS} {}, <i32 {a}, i32 {b}, i32 {c}, i32 {d}>
  %front{group} = call {WORDS} @llvm.aarch64.crypto.sha256h({WORDS} {front}, {WORDS} {back}, {WORDS} %round{group})
  %back{group} = call {WORDS} @llvm.aarch64.crypto.sha256h2({WORDS} {back}, {WORDS} {front}, {WORDS} %round{group})"#,
            schedule[slot]
        )
        .unwrap();
        front = format!("%front{group}");
        back = format!("%back{group}");
        if group < 12 {
            let [current, next, third, last] =
                std::array::from_fn(|offset| &schedule[(slot + offset) % schedule.len()]);
            let updated = format!("%scheduled{group}");
            writeln!(
                module,
                r#"  %part{group} = call {WORDS} @llvm.aarch64.crypto.sha256su0({WORDS} {current}, {WORDS} {next})
  {updated} = call {WORDS} @llvm.aarch64.crypto.sha256su1({WORDS} %part{group}, {WORDS} {third}, {WORDS} {last})"#
            )
            .unwrap();
            schedule[slot] = updated;
        }
    }

    writeln!(
        module,
        "  %final_front = add {WORDS} {front}, {initial_front}\n  %final_back = add {WORDS} {back}, {initial_back}"
    )
    .unwrap();
    let mut result = "%state".to_owned();
    // Keep the original byte count and phase in this aggregate. Only the eight
    // chaining words belong to the compression step.
    for (half, vector) in ["%final_front", "%final_back"].into_iter().enumerate() {
        for lane in 0..4 {
            let index = half * 4 + lane;
            writeln!(
                module,
                "  %result{index} = extractelement {WORDS} {vector}, i32 {lane}\n  %state{index} = insertvalue {state} {result}, i32 %result{index}, {index}"
            )
            .unwrap();
            result = format!("%state{index}");
        }
    }
    writeln!(module, "  ret {state} {result}\n}}\n").unwrap();
}

fn emit_resolver(module: &mut String, state: &str, function: crate::model::Id) {
    // The AArch64 GNU resolver receives AT_HWCAP in its first argument.
    // Return one of two local addresses without invoking the loader or libc.
    writeln!(
        module,
        r#"@mizume.fn.{function} = internal ifunc {state} ({state}, {{ ptr, i64 }}, i32), ptr @mizume.sha256.resolve.{function}

define internal ptr @mizume.sha256.resolve.{function}(i64 %features) {{
entry:
  %available = and i64 %features, 64
  %has_sha2 = icmp ne i64 %available, 0
  %selected = select i1 %has_sha2, ptr @mizume.sha256.checked.{function}, ptr @mizume.sha256.portable.{function}
  ret ptr %selected
}}
"#
    )
    .unwrap();
}

fn seed_words(module: &mut String, state: &str, name: &str, offset: usize) -> String {
    let mut words = "poison".to_owned();
    for lane in 0..4 {
        let index = offset + lane;
        writeln!(
            module,
            "  %seed{index} = extractvalue {state} %state, {index}\n  %seed_{name}{lane} = insertelement {WORDS} {words}, i32 %seed{index}, i32 {lane}"
        )
        .unwrap();
        words = format!("%seed_{name}{lane}");
    }
    words
}
