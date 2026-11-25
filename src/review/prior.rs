//! Re-run the historical inputs and expectations against the current candidate.
use crate::{
    check::{same_example_signature, signature_matches},
    model::{Graph, Id, Input, Literal, Membership, Node, Substitution},
    native::{self, FunctionExample},
};
use serde_json::{Value, json};
use std::collections::BTreeMap;

pub(super) fn run(
    candidate: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    examples: Vec<(Id, &Node)>,
) -> Vec<Value> {
    let mut groups = BTreeMap::<Option<Substitution>, Vec<FunctionExample<'_>>>::new();
    let mut rows = BTreeMap::new();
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
            rows.insert(
                id,
                unavailable(id, *function, *expected, "incompatible_example"),
            );
        }
    }
    for (substitute, group) in groups {
        // A hole in one target must not prevent observations for the other targets.
        match native::run_function_examples(candidate, substitute, &group) {
            Ok(results) => rows.extend(results.into_iter().map(observation)),
            Err(diagnostics)
                if group.len() > 1
                    && diagnostics.iter().any(|d| {
                        matches!(d.code, "unfilled_hole" | "unsupported_library_effect")
                    }) =>
            {
                for example in group {
                    let (id, row) = run_one(candidate, substitute, example);
                    rows.insert(id, row);
                }
            }
            Err(diagnostics) => {
                for (id, targets, _, expected) in group {
                    rows.insert(
                        id,
                        unavailable(id, targets[0], expected, diagnostics[0].code),
                    );
                }
            }
        }
    }
    rows.into_values().collect()
}

fn run_one(
    candidate: &Graph,
    substitute: Option<Substitution>,
    example: FunctionExample<'_>,
) -> (Id, Value) {
    let (id, targets, _, expected) = example;
    match native::run_function_examples(candidate, substitute, &[example]) {
        Ok(mut results) => observation(results.pop().expect("one observation per example")),
        Err(diagnostics) => (
            id,
            unavailable(id, targets[0], expected, diagnostics[0].code),
        ),
    }
}

fn observation(check: native::FunctionCheck) -> (Id, Value) {
    let status = if check.passed {
        "passed"
    } else if check.result.actual.is_some() {
        "failed"
    } else {
        "inconclusive"
    };
    (
        check.requirement,
        json!({"id":check.requirement,"status":status,"observation":check.result}),
    )
}

fn unavailable(id: Id, function: Id, expected: Literal, reason: &'static str) -> Value {
    json!({"id":id,"status":"not_run","function":function,"expected":expected,"reason":reason})
}
