//! Re-run the historical inputs and expectations against the current candidate.
use crate::{
    check::{same_example_signature, signature_matches},
    diagnostic::FunctionResult,
    kernel::Outcome,
    model::{Graph, Id, Input, Literal, Membership, Node, Substitution},
    native::{self, FunctionCheck, FunctionExample},
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(super) struct Row {
    id: Id,
    status: Status,
    #[serde(flatten)]
    evidence: Evidence,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Passed,
    Failed,
    Inconclusive,
    NotRun,
}

#[derive(Serialize)]
#[serde(untagged)]
enum Evidence {
    Observation {
        observation: FunctionResult,
    },
    Unavailable {
        function: Id,
        expected: Literal,
        reason: &'static str,
    },
}

#[derive(Default, Serialize)]
pub(super) struct Counts {
    total: usize,
    passed: usize,
    failed: usize,
    inconclusive: usize,
    not_run: usize,
}

pub(super) fn run(
    candidate: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    examples: Vec<(Id, &Node)>,
) -> Vec<Row> {
    let mut groups = BTreeMap::<Option<Substitution>, Vec<FunctionExample<'_>>>::new();
    let mut rows = Vec::with_capacity(examples.len());
    for (id, node) in examples {
        let Node::Requirement {
            expected_result: Some(expected),
            targets,
            inputs,
            substitute,
            ..
        } = node
        else {
            unreachable!("the review selected retained function examples");
        };
        let [function] = targets.as_slice() else {
            unreachable!("the historical snapshot was validated");
        };
        let same_public_signature = memberships.get(function).is_some_and(|m| m.exported)
            && signature_matches(
                candidate,
                *function,
                expected.ty(),
                inputs.iter().map(Input::ty),
            );
        let same_substitution = substitute.is_none_or(|alias| {
            memberships.get(&alias.function).is_some_and(|m| m.exported)
                && same_example_signature(candidate, alias.function, alias.replacement)
        });
        if same_public_signature && same_substitution {
            groups
                .entry(*substitute)
                .or_default()
                .push((id, targets, inputs, *expected));
        } else {
            rows.push(unavailable(
                id,
                *function,
                *expected,
                "incompatible_example",
            ));
        }
    }
    for (substitute, group) in groups {
        let result = native::run_function_examples(candidate, substitute, &group);
        let contains_unbuildable_target = result.as_ref().err().is_some_and(|diagnostics| {
            diagnostics.iter().any(|diagnostic| {
                matches!(
                    diagnostic.code,
                    "unfilled_hole" | "unsupported_library_effect"
                )
            })
        });
        // One unbuildable function must not obscure evidence from other targets.
        // Keep multiple inputs to the same function in one native batch.
        if contains_unbuildable_target && group.iter().any(|example| example.1 != group[0].1) {
            let mut by_target = BTreeMap::<_, Vec<_>>::new();
            for example in group {
                by_target.entry(example.1[0]).or_default().push(example);
            }
            for examples in by_target.into_values() {
                let result = native::run_function_examples(candidate, substitute, &examples);
                append_rows(&mut rows, &examples, result);
            }
        } else {
            append_rows(&mut rows, &group, result);
        }
    }
    rows.sort_by_key(|row| row.id);
    rows
}

fn append_rows(
    rows: &mut Vec<Row>,
    examples: &[FunctionExample<'_>],
    checked: Outcome<Vec<FunctionCheck>>,
) {
    match checked {
        Ok(results) => rows.extend(results.into_iter().map(observation)),
        Err(diagnostics) => rows.extend(examples.iter().map(|&(id, targets, _, expected)| {
            unavailable(id, targets[0], expected, diagnostics[0].code)
        })),
    }
}

fn observation(check: FunctionCheck) -> Row {
    let status = if check.passed {
        Status::Passed
    } else if check.result.actual.is_some() {
        Status::Failed
    } else {
        Status::Inconclusive
    };
    Row {
        id: check.requirement,
        status,
        evidence: Evidence::Observation {
            observation: check.result,
        },
    }
}

fn unavailable(id: Id, function: Id, expected: Literal, reason: &'static str) -> Row {
    Row {
        id,
        status: Status::NotRun,
        evidence: Evidence::Unavailable {
            function,
            expected,
            reason,
        },
    }
}

pub(super) fn summarize(rows: Vec<Row>) -> (Counts, Vec<Row>) {
    let mut counts = Counts {
        total: rows.len(),
        ..Counts::default()
    };
    let mut examples = Vec::new();
    for row in rows {
        let counter = match row.status {
            Status::Passed => &mut counts.passed,
            Status::Failed => &mut counts.failed,
            Status::Inconclusive => &mut counts.inconclusive,
            Status::NotRun => &mut counts.not_run,
        };
        *counter += 1;
        if row.status != Status::Passed && examples.len() < 4 {
            examples.push(row);
        }
    }
    (counts, examples)
}
