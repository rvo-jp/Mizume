//! Allocate and check independently owned writable fixtures in the native test driver.
use crate::{
    check::validate,
    diagnostic::{ByteDifference, OutputCheck},
    library, lower,
    model::{CAbiType, Input, Node, OutputFixture},
    store::read_snapshot,
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    str::SplitWhitespace,
    sync::LazyLock,
};

type Expectation<'a> = (usize, &'a [u8]);
pub(super) type Expectations<'a> = BTreeSet<Expectation<'a>>;
pub(super) type Checks<'a> = BTreeMap<Expectation<'a>, OutputCheck>;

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
declare i32 @putchar(i32)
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
        let (_, _, function, signature) = library::exports(&graph)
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
) {
    for (check, &(argument, bytes)) in expectations.iter().enumerate() {
        let length = bytes.len();
        if length == 0 {
            ir.push_str("  call i32 (ptr, ...) @printf(ptr @fmt.output, i64 -1)\n");
        } else {
            let expected = buffers[bytes];
            writeln!(ir, r#"  %diff{case}_{check} = call i64 @mizume.test.first_difference(ptr %out{case}_{argument}, ptr @fixture.{expected}, i64 {length})
  call i32 (ptr, ...) @printf(ptr @fmt.output, i64 %diff{case}_{check})"#).unwrap();
        }
    }
    for (argument, fixture) in fixtures(inputs) {
        if !fixture.initial.is_empty() {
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

fn fixtures(inputs: &[Input]) -> impl Iterator<Item = (usize, &OutputFixture)> {
    inputs
        .iter()
        .enumerate()
        .filter_map(|(index, input)| match input {
            Input::Output { output } => Some((index, output)),
            _ => None,
        })
}
