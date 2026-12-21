//! Allocate and check independently owned writable fixtures in the native test driver.
use crate::{
    check::validate,
    diagnostic::{ByteDifference, OutputCheck},
    model::c_abi,
    model::{CAbiType, Input, Node, OutputFixture},
    native::lower,
    store::read_snapshot,
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    str::SplitWhitespace,
    sync::{Arc, LazyLock},
};

type Expectation<'a> = (usize, &'a [u8]);
pub(super) type Expectations<'a> = BTreeSet<Expectation<'a>>;
pub(super) type Checks<'a> = BTreeMap<Expectation<'a>, OutputCheck>;
pub(crate) type Captured = Vec<(usize, Arc<[u8]>)>;

pub(super) fn arguments(inputs: &[Input]) -> Cow<'_, [Input]> {
    if expected(inputs).next().is_none() {
        return Cow::Borrowed(inputs);
    }
    let mut arguments = inputs.to_vec();
    for input in &mut arguments {
        if let Input::Output { output } = input {
            output.expected = None;
        }
    }
    Cow::Owned(arguments)
}

pub(super) fn expected(inputs: &[Input]) -> impl Iterator<Item = Expectation<'_>> {
    fixtures(inputs).filter_map(|(argument, fixture)| {
        fixture.expected.as_deref().map(|bytes| (argument, bytes))
    })
}

const RUNTIME: &str = r#"
declare ptr @malloc(i64)
declare void @free(ptr)
declare void @_Exit(i32)
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1 immarg)
define internal i64 @mizume.test.first_difference(ptr %actual, ptr %expected, i64 %len) {
entry:
  %a_ptr = insertvalue { ptr, i64 } poison, ptr %actual, 0
  %b_ptr = insertvalue { ptr, i64 } poison, ptr %expected, 0
  %a_view = insertvalue { ptr, i64 } %a_ptr, i64 %len, 1
  %b_view = insertvalue { ptr, i64 } %b_ptr, i64 %len, 1
  %at = call i64 @mizume.test.fixture_difference({ ptr, i64 } %a_view, { ptr, i64 } %b_view)
  %same = icmp eq i64 %at, -1
  br i1 %same, label %equal, label %check_offset
check_offset:
  %valid = icmp ult i64 %at, %len
  br i1 %valid, label %different, label %invalid
different:
  %actual_ptr = getelementptr i8, ptr %actual, i64 %at
  %a = load i8, ptr %actual_ptr, align 1
  %scaled = shl i64 %at, 8
  %byte = zext i8 %a to i64
  %encoded = or i64 %scaled, %byte
  ret i64 %encoded
equal:
  ret i64 -1
invalid:
  call void @_Exit(i32 126)
  unreachable
}
"#;

pub(super) fn append_runtime(ir: &mut String, compares_views: bool) {
    static COMPARISON: LazyLock<String> = LazyLock::new(|| {
        let graph = read_snapshot(&include_bytes!("fixture_difference.spg.json")[..])
            .expect("read the bundled fixture comparison");
        validate(&graph).expect("validate the bundled fixture comparison");
        assert!(
            !graph.nodes.values().any(|node| matches!(
                node,
                Node::Call { .. }
                    | Node::UnsafeCCall { .. }
                    | Node::WithCResource { .. }
                    | Node::RecordType { .. }
            )),
            "the bundled comparator must be a closed function",
        );
        let (_, _, function, signature) = c_abi::exports(&graph)
            .find(|(_, symbol, ..)| *symbol == "first_fixture_difference")
            .expect("the bundled fixture comparator must export its entry");
        assert!(
            signature.params().eq([CAbiType::ConstU8Bytes; 2])
                && signature.returns() == CAbiType::Size
                && signature.result().is_none(),
            "the bundled comparator must accept two read-only byte views and return their first difference",
        );
        lower::fixture_comparison(&graph, function)
    });
    if !compares_views {
        lower::view_comparison_runtime(ir);
    }
    ir.push_str(&COMPARISON);
    ir.push_str(RUNTIME);
}

pub(super) fn capture_runtime(ir: &mut String) {
    ir.push_str(
        r#"
@mizume.test.hex = private constant [16 x i8] c"0123456789abcdef"
define internal void @mizume.test.capture_bytes(ptr %report, ptr %source, i64 %length) {
entry:
  call i32 @fputc(i32 32, ptr %report)
  call i32 @fputc(i32 120, ptr %report)
  br label %loop
loop:
  %index = phi i64 [ 0, %entry ], [ %next, %write ]
  %remaining = icmp ult i64 %index, %length
  br i1 %remaining, label %write, label %done
write:
  %address = getelementptr i8, ptr %source, i64 %index
  %byte = load i8, ptr %address, align 1
  %hi = lshr i8 %byte, 4
  %lo = and i8 %byte, 15
  %hi_address = getelementptr i8, ptr @mizume.test.hex, i8 %hi
  %lo_address = getelementptr i8, ptr @mizume.test.hex, i8 %lo
  %hi_ascii = load i8, ptr %hi_address, align 1
  %lo_ascii = load i8, ptr %lo_address, align 1
  %hi_int = zext i8 %hi_ascii to i32
  %lo_int = zext i8 %lo_ascii to i32
  call i32 @fputc(i32 %hi_int, ptr %report)
  call i32 @fputc(i32 %lo_int, ptr %report)
  %next = add i64 %index, 1
  br label %loop
done:
  ret void
}
"#,
    );
}

pub(super) fn capture_requests(inputs: &[Input]) -> impl Iterator<Item = (usize, usize)> {
    fixtures(inputs).map(|(argument, output)| (argument, output.initial.len()))
}

pub(super) const ALLOCATION_FAILURE: &str =
    "allocation_failed:\n  call void @_Exit(i32 125)\n  unreachable\n";

pub(super) fn setup(
    ir: &mut String,
    case: usize,
    argument: usize,
    fixture: &OutputFixture,
    buffers: &BTreeMap<&[u8], usize>,
) -> String {
    let length = fixture.initial.len();
    if length == 0 {
        return "{ ptr, i64 } zeroinitializer".to_owned();
    }
    let initial = buffers[fixture.initial.as_ref()];
    writeln!(ir, r#"  %out{case}_{argument} = call ptr @malloc(i64 {length})
  %null{case}_{argument} = icmp eq ptr %out{case}_{argument}, null
  br i1 %null{case}_{argument}, label %allocation_failed, label %allocated{case}_{argument}
allocated{case}_{argument}:
  call void @llvm.memcpy.p0.p0.i64(ptr %out{case}_{argument}, ptr @fixture.{initial}, i64 {length}, i1 false)
  %pair{case}_{argument} = insertvalue {{ ptr, i64 }} poison, ptr %out{case}_{argument}, 0
  %view{case}_{argument} = insertvalue {{ ptr, i64 }} %pair{case}_{argument}, i64 {length}, 1"#).unwrap();
    format!("{{ ptr, i64 }} %view{case}_{argument}")
}

pub(super) fn observe(
    ir: &mut String,
    case: usize,
    inputs: &[Input],
    expectations: &Expectations<'_>,
    buffers: &BTreeMap<&[u8], usize>,
    capture: bool,
) {
    for (check, &(argument, bytes)) in expectations.iter().enumerate() {
        let length = bytes.len();
        if length == 0 {
            ir.push_str(
                "  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr @fmt.output, i64 -1)\n",
            );
        } else {
            let expected = buffers[bytes];
            writeln!(ir, r#"  %diff{case}_{check} = call i64 @mizume.test.first_difference(ptr %out{case}_{argument}, ptr @fixture.{expected}, i64 {length})
  call i32 (ptr, ptr, ...) @fprintf(ptr %report, ptr @fmt.output, i64 %diff{case}_{check})"#).unwrap();
        }
    }
    for (argument, fixture) in fixtures(inputs) {
        let length = fixture.initial.len();
        if capture {
            if length == 0 {
                ir.push_str(
                    "  call void @mizume.test.capture_bytes(ptr %report, ptr null, i64 0)\n",
                );
            } else {
                writeln!(ir, "  call void @mizume.test.capture_bytes(ptr %report, ptr %out{case}_{argument}, i64 {length})").unwrap();
            }
        }
        if length != 0 {
            writeln!(ir, "  call void @free(ptr %out{case}_{argument})").unwrap();
        }
    }
}

pub(super) fn parse<'a>(
    expectations: &Expectations<'a>,
    fields: &mut SplitWhitespace<'_>,
) -> Option<Checks<'a>> {
    expectations
        .iter()
        .map(|&(argument, expected_bytes)| {
            let encoded = fields.next()?.parse::<u64>().ok()?;
            let first_difference = if encoded == u64::MAX {
                None
            } else {
                let index = usize::try_from(encoded >> 8).ok()?;
                let expected = *expected_bytes.get(index)?;
                let actual = encoded as u8;
                if actual == expected {
                    return None;
                }
                Some(ByteDifference {
                    index,
                    expected,
                    actual,
                })
            };
            Some((
                (argument, expected_bytes),
                OutputCheck {
                    argument,
                    bytes: expected_bytes.len(),
                    first_difference,
                },
            ))
        })
        .collect()
}

pub(super) fn parse_captured(
    captures: &[(usize, usize)],
    fields: &mut SplitWhitespace<'_>,
) -> Option<Captured> {
    captures
        .iter()
        .map(|&(argument, length)| {
            let text = fields.next()?.strip_prefix('x')?;
            if text.len() != length * 2 {
                return None;
            }
            let bytes = text
                .as_bytes()
                .chunks_exact(2)
                .map(|pair| {
                    let high = char::from(pair[0]).to_digit(16)? as u8;
                    let low = char::from(pair[1]).to_digit(16)? as u8;
                    Some(high << 4 | low)
                })
                .collect::<Option<Vec<_>>>()?;
            Some((argument, Arc::from(bytes)))
        })
        .collect()
}

fn fixtures(inputs: &[Input]) -> impl Iterator<Item = (usize, &OutputFixture)> {
    inputs
        .iter()
        .enumerate()
        .filter_map(|(index, input)| match input {
            Input::Output { output } => Some((index, output)),
            _ => None,
        })
}
