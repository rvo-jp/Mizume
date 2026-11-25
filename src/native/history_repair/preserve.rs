use super::{MAX_APPROVED_EXAMPLES, snapshot_repair};
use crate::{
    check::validate,
    diagnostic::{Diagnostic, DistinguishingExample, DistinguishingInputs, Execution},
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Literal, Node},
    native::returns,
};
use std::collections::BTreeMap;

pub(super) fn examples(
    current: &Graph,
    reference: &Graph,
    diagnostics: &[Diagnostic],
    statement: &str,
) -> Outcome<Vec<Node>> {
    let mut groups = BTreeMap::<Option<Id>, Vec<&DistinguishingExample>>::new();
    for diagnostic in diagnostics {
        let Some(example) = diagnostic.distinguishing_example.as_deref() else {
            return Err(unavailable(
                diagnostic.node,
                "no distinguishing input was found",
            ));
        };
        groups
            .entry(diagnostic.repair_group)
            .or_default()
            .push(example);
    }
    if groups.is_empty() || groups.len() > MAX_APPROVED_EXAMPLES {
        return Err(unavailable(
            None,
            "the reference policy supports one to four separate choices",
        ));
    }
    groups
        .into_values()
        .map(|alternatives| {
            let [first, second] = alternatives.as_slice() else {
                return Err(unavailable(
                    None,
                    "the reference policy needs two observed alternatives per choice",
                ));
            };
            let function = first.function;
            if first.observed == second.observed
                || first.input_source != second.input_source
                || function != second.function
                || first.substitute != second.substitute
            {
                return Err(unavailable(
                    function,
                    "the candidate results are not from the same input and function",
                ));
            }
            let Some((inputs, past)) = inputs(current, reference, first) else {
                return Err(unavailable(
                    function,
                    "the distinguishing input is unavailable in the chosen snapshots",
                ));
            };
            let observed = if let Some(expected) = past {
                // The reference was already verified before this routine was called.
                expected
            } else {
                let validation = snapshot_repair::retained_return_example(
                    statement.into(),
                    vec![function],
                    inputs.clone(),
                    first.observed,
                    first.substitute,
                );
                let mut proof = reference.clone();
                if insert_node(&mut proof, validation)
                    .and_then(|_| validate(&proof))
                    .is_err()
                {
                    return Err(unavailable(
                        function,
                        "the historical function cannot accept the distinguishing example",
                    ));
                }
                let groups = [function];
                let example = (
                    function,
                    groups.as_slice(),
                    inputs.as_slice(),
                    first.observed,
                );
                let result = returns::run_group(reference, first.substitute, &[example])
                    .ok()
                    .and_then(|checks| checks.into_iter().next())
                    .and_then(|check| {
                        if matches!(check.result.execution, Execution::Exited { code: 0 }) {
                            check.result.actual
                        } else {
                            None
                        }
                    });
                result.ok_or_else(|| {
                    unavailable(
                        function,
                        "the historical function did not return a comparable result",
                    )
                })?
            };
            if observed != first.observed && observed != second.observed {
                return Err(unavailable(
                    function,
                    "neither candidate preserves the observed result of the reference",
                ));
            }
            Ok(snapshot_repair::retained_return_example(
                statement.into(),
                vec![function],
                inputs,
                observed,
                first.substitute,
            ))
        })
        .collect()
}

fn inputs(
    current: &Graph,
    reference: &Graph,
    example: &DistinguishingExample,
) -> Option<(Vec<Input>, Option<Literal>)> {
    match &example.input_source {
        DistinguishingInputs::Inline { inputs } => Some((inputs.clone(), None)),
        DistinguishingInputs::Reference {
            reference_requirement,
            reference_expected,
            ..
        } => {
            let Node::Requirement {
                inputs,
                targets,
                expected_result: Some(expected),
                substitute,
                ..
            } = reference.nodes.get(reference_requirement)?
            else {
                return None;
            };
            (targets.as_slice() == [example.function]
                && *expected == *reference_expected
                && *substitute == example.substitute)
                .then(|| (inputs.clone(), Some(*expected)))
        }
        DistinguishingInputs::Derived {
            revision,
            from_requirement,
            with_argument,
        } => {
            let Node::Requirement {
                inputs,
                targets,
                substitute,
                retained: true,
                ..
            } = current.nodes.get(from_requirement)?
            else {
                return None;
            };
            if *revision != current.revision
                || targets.as_slice() != [example.function]
                || *substitute != example.substitute
            {
                return None;
            }
            let mut inputs = inputs.clone();
            snapshot_repair::replace_example_argument(&mut inputs, *with_argument)?;
            Some((inputs, None))
        }
    }
}

fn unavailable(node: impl Into<Option<Id>>, message: &str) -> crate::kernel::Failure {
    failure("reference_repair_unavailable", node, message)
}
