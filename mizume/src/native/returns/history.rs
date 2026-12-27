//! Run pairs of approved examples in one process to check public call history.
use super::{
    Cases, CheckRun, Example, StagedLibrary, compare_observation, execute_native, fs, output,
    output_failure, parse_result, run_failure, run_linked_batch,
};
use crate::{
    diagnostic::{Diagnostic, Execution, FunctionResult},
    kernel::{Outcome, failure},
    model::c_abi::c_export,
    model::{Graph, Id, Node},
};
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    process::Stdio,
};

pub(crate) const MAX_HISTORY_EXPORTS: usize = 8;
const MAX_HISTORY_PAIRS: usize = 128;

#[derive(Serialize)]
pub(crate) struct Receipt {
    pub(crate) export: Id,
    pub(crate) inputs: usize,
    pub(crate) pairs: usize,
}

pub(super) const PAIR_RUNNER: &str = r#"pair:
  %first_slot = getelementptr ptr, ptr %argv, i64 1
  %second_slot = getelementptr ptr, ptr %argv, i64 2
  %first_arg = load ptr, ptr %first_slot
  %second_arg = load ptr, ptr %second_slot
  %first_index = call i64 @strtol(ptr %first_arg, ptr null, i32 10)
  %second_index = call i64 @strtol(ptr %second_arg, ptr null, i32 10)
  %first = call i32 @mizume.test.case(i64 %first_index, ptr %report)
  %first_ok = icmp eq i32 %first, 0
  br i1 %first_ok, label %pair_second, label %pair_failed
pair_failed:
  ret i32 %first
pair_second:
  %second = call i32 @mizume.test.case(i64 %second_index, ptr %report)
  ret i32 %second
"#;

pub(crate) fn verify(
    graph: &Graph,
    approved: &Graph,
    exports: &[Id],
    library: &StagedLibrary,
) -> Outcome<Vec<Receipt>> {
    let mut examples: BTreeMap<Id, Vec<Example<'_>>> =
        exports.iter().map(|&export| (export, Vec::new())).collect();
    for (&id, node) in &approved.nodes {
        if let Node::Requirement {
            targets,
            retained: true,
            expected_result: Some(expected),
            substitute: None,
            inputs,
            ..
        } = node
            && let [export] = targets.as_slice()
            && let Some(selected) = examples.get_mut(export)
        {
            selected.push(Example {
                requirement: id,
                target: *export,
                inputs,
                expected,
            });
        }
    }
    let mut receipts = Vec::new();
    let mut pair_count = 0;
    for (&export, selected) in &examples {
        let same_boundary = approved
            .nodes
            .get(&export)
            .and_then(c_export)
            .zip(graph.nodes.get(&export).and_then(c_export))
            .is_some_and(|((old, _, before), (new, _, after))| {
                old == new
                    && before.returns() == after.returns()
                    && before.abi_parameters().eq(after.abi_parameters())
                    && before.result() == after.result()
                    && before.same_public_layout(after)
            });
        if !same_boundary {
            return Err(failure(
                "invalid_history_export",
                export,
                "select a C export with the approved public ABI",
            ));
        }
        let distinct: BTreeSet<_> = selected
            .iter()
            .map(|example| output::arguments(example.inputs))
            .collect();
        let inputs = distinct.len();
        if inputs < 2 {
            return Err(failure(
                "insufficient_history_examples",
                export,
                "approve at least two distinct retained examples against this C export",
            ));
        }
        let pairs = inputs.saturating_mul(inputs);
        pair_count = usize::saturating_add(pair_count, pairs);
        if pair_count > MAX_HISTORY_PAIRS {
            return Err(failure(
                "history_pair_limit",
                export,
                "the approved exports exceed 128 ordered example pairs",
            ));
        }
        receipts.push(Receipt {
            export,
            inputs,
            pairs,
        });
    }
    let selected: Vec<_> = examples.into_values().flatten().collect();
    run_linked_batch(
        graph,
        None,
        &selected,
        CheckRun::Full,
        None,
        Some(library),
        true,
    )?;
    Ok(receipts)
}

pub(super) fn run<'a>(
    graph: &Graph,
    binary: &Path,
    path: &Path,
    capture: &Path,
    cases: &Cases<'a>,
    examples: &[Example<'a>],
) -> Outcome<()> {
    let mut assertions = BTreeMap::<_, Vec<_>>::new();
    for &Example {
        requirement,
        target,
        inputs,
        expected,
    } in examples
    {
        assertions
            .entry((target, output::arguments(inputs)))
            .or_default()
            .push((requirement, inputs, expected));
    }
    let mut exports = BTreeMap::<Id, Vec<_>>::new();
    for (index, (key, case)) in cases.iter().enumerate() {
        exports
            .entry(key.0)
            .or_default()
            .push((index, case, &assertions[key]));
    }
    for (export, tests) in exports {
        let (_, function, _) =
            c_export(&graph.nodes[&export]).expect("history export was validated");
        for first in &tests {
            for second in &tests {
                let pair = [first.1.first_example, second.1.first_example];
                let isolated = tempfile::tempdir_in(path).map_err(output_failure)?;
                let execution = execute_native(
                    binary,
                    [first.0.to_string(), second.0.to_string()],
                    isolated.path(),
                    Stdio::null(),
                )
                .map_err(|error| run_failure(export, error))?;
                if execution != (Execution::Exited { code: 0 }) {
                    let mut issue =
                        history_failure(pair, export, "the ordered pair did not complete");
                    issue.function_result = Some(FunctionResult {
                        substitute: None,
                        function,
                        c_export: Some(export),
                        expected: second.2[0].2.clone(),
                        actual: None,
                        execution,
                        outputs: Vec::new(),
                    });
                    return Err(vec![issue]);
                }
                let result = fs::read_to_string(capture).map_err(output_failure)?;
                let mut lines = result.lines();
                let (Some(before), Some(after), None) = (lines.next(), lines.next(), lines.next())
                else {
                    return Err(vec![history_failure(
                        pair,
                        export,
                        "expected two native observations",
                    )]);
                };
                for ((_, case, assertions), line) in [(first, before), (second, after)] {
                    let observation = parse_result(graph, export, case, line, false)?;
                    for &(requirement, inputs, expected) in assertions.iter() {
                        let (actual, outputs) =
                            compare_observation(Some(&observation), inputs, expected);
                        if actual.as_ref() != Some(expected)
                            || outputs.iter().any(|out| out.first_difference.is_some())
                        {
                            let mut issue = history_failure(
                                pair,
                                requirement,
                                "the ordered call did not preserve its approved result",
                            );
                            issue.function_result = Some(FunctionResult {
                                substitute: None,
                                function,
                                c_export: Some(export),
                                expected: expected.clone(),
                                actual,
                                execution,
                                outputs,
                            });
                            return Err(vec![issue]);
                        }
                    }
                }
            }
        }
    }
    Ok(())
}

fn history_failure(pair: [Id; 2], node: Id, message: &str) -> Diagnostic {
    let mut issue = Diagnostic::new("native_history_failed", node, message);
    issue.history_pair = Some(pair);
    issue
}
