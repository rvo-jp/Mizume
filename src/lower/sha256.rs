use crate::native::sha256::{Plan, Target};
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
    let available = match plan.target {
        Target::MacArm64 => "  %valid = and i1 %full, %raw",
        Target::LinuxExecutable => {
            r#"  %features = load i64, ptr @mizume.arm64.hwcap
  %available = and i64 %features, 64
  %has_sha2 = icmp ne i64 %available, 0
  %raw_block = and i1 %full, %raw
  %valid = and i1 %has_sha2, %raw_block"#
        }
        Target::LinuxLibrary => {
            module.push_str(LIBRARY_CAPABILITY);
            r#"  %raw_block = and i1 %full, %raw
  br i1 %raw_block, label %check_capability, label %portable
check_capability:
  %valid = call i1 @mizume.arm64.has_sha2()"#
        }
    };
    writeln!(
        module,
        r#"define internal {state} @mizume.fn.{function}({state} %state, {{ ptr, i64 }} %block, i32 %padding) {{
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
    if plan.target != Target::MacArm64 {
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

// The process's Linux arm64 SHA2 flag is stable. During the first call,
// simultaneous callers may ask libc independently and publish the same value.
const LIBRARY_CAPABILITY: &str = r#"@mizume.arm64.sha2 = internal global i32 0, align 4
declare i64 @getauxval(i64)
define internal i1 @mizume.arm64.has_sha2() {
entry:
  %known = load atomic i32, ptr @mizume.arm64.sha2 monotonic, align 4
  %unknown = icmp eq i32 %known, 0
  br i1 %unknown, label %lookup, label %ready
lookup:
  %caps = call i64 @getauxval(i64 16)
  %bit = and i64 %caps, 64
  %allowed = icmp ne i64 %bit, 0
  %choice = select i1 %allowed, i32 2, i32 1
  store atomic i32 %choice, ptr @mizume.arm64.sha2 monotonic, align 4
  ret i1 %allowed
ready:
  %available = icmp eq i32 %known, 2
  ret i1 %available
}
"#;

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
