//! Allocate and check independently owned writable fixtures in the native test driver.
use crate::{
    diagnostic::{ByteDifference, OutputCheck},
    model::{Input, OutputFixture},
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    str::SplitWhitespace,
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

pub(super) const RUNTIME: &str = r#"
declare ptr @malloc(i64)
declare void @free(ptr)
declare void @_Exit(i32)
declare i32 @putchar(i32)
declare i32 @memcmp(ptr, ptr, i64)
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1 immarg)
define internal i64 @mizume.test.first_difference(ptr %actual, ptr %expected, i64 %len) {
entry:
  %comparison = call i32 @memcmp(ptr %actual, ptr %expected, i64 %len)
  %same = icmp eq i32 %comparison, 0
  br i1 %same, label %equal, label %loop
loop:
  %at = phi i64 [ 0, %entry ], [ %next, %advance ]
  %in_bounds = icmp ult i64 %at, %len
  br i1 %in_bounds, label %compare, label %equal
compare:
  %actual_ptr = getelementptr i8, ptr %actual, i64 %at
  %expected_ptr = getelementptr i8, ptr %expected, i64 %at
  %a = load i8, ptr %actual_ptr, align 1
  %b = load i8, ptr %expected_ptr, align 1
  %matches = icmp eq i8 %a, %b
  br i1 %matches, label %advance, label %different
advance:
  %next = add i64 %at, 1
  br label %loop
different:
  %scaled = shl i64 %at, 8
  %byte = zext i8 %a to i64
  %encoded = or i64 %scaled, %byte
  ret i64 %encoded
equal:
  ret i64 -1
}
"#;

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
