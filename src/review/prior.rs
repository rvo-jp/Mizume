//! Re-run the historical inputs and expectations against the current candidate.
use crate::{
    check::{
        entry_types, example_target_matches, executable_inputs_match, return_value_compatible,
        same_example_signature,
    },
    diagnostic::{Execution, FunctionResult},
    kernel::Outcome,
    library,
    model::{
        CArgument, CSignatureRef, Graph, Id, Input, Literal, Membership, Node, ReturnValue,
        Substitution,
    },
    native::{
        self, ExecutableExample, ExecutableObservation, FunctionCheck, FunctionExample,
        VerifiedArtifact,
    },
};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
};

struct HistoricalExample<'a> {
    id: Id,
    targets: &'a [Id],
    inputs: &'a [Input],
    expected: Cow<'a, ReturnValue>,
}

impl HistoricalExample<'_> {
    fn example(&self) -> FunctionExample<'_> {
        (self.id, self.targets, self.inputs, &self.expected)
    }
}

struct Counterpart<'a> {
    graph: &'a Graph,
    rows: &'a [Row],
    same_slice: BTreeMap<(Id, Option<Substitution>), bool>,
}

impl Counterpart<'_> {
    fn share(
        &mut self,
        graph: &Graph,
        example: &HistoricalExample<'_>,
        substitute: Option<Substitution>,
    ) -> Option<Row> {
        let index = self
            .rows
            .binary_search_by_key(&example.id, |row| row.id)
            .ok()?;
        let row = &self.rows[index];
        let Evidence::Observation { observation } = &row.result.evidence else {
            return None;
        };
        let function = example.targets[0];
        if !matches!(
            row.source,
            ObservationSource::PureFunction | ObservationSource::Recorded
        ) || observation.function != function
            || observation.expected != *example.expected
            || observation.substitute != substitute
        {
            return None;
        }
        self.same_slice
            .entry((function, substitute))
            .or_insert_with(|| {
                library::same_function_slice(self.graph, graph, function, substitute)
            })
            .then(|| Row {
                source: ObservationSource::Shared,
                ..row.clone()
            })
    }
}

fn rebind_c_result<'a>(
    previous: CSignatureRef<'_>,
    current: CSignatureRef<'_>,
    expected: &'a ReturnValue,
) -> Cow<'a, ReturnValue> {
    let (Some(before), Some(after), ReturnValue::Record { fields, .. }) =
        (previous.result(), current.result(), expected)
    else {
        return Cow::Borrowed(expected);
    };
    if before == after {
        return Cow::Borrowed(expected);
    }
    // A C client observes the scalar return and physical length slots. Rebind
    // the old expectations by slot even if the candidate reassigns field IDs.
    let mut translated = BTreeMap::new();
    if let Some(&value) = fields.get(&before.returned) {
        translated.insert(after.returned, value);
    }
    for length in &before.lengths {
        if let Some(&value) = fields.get(&length.field) {
            let field = after
                .length_field(length.parameter)
                .expect("compatible C declarations have the same counted parameters");
            translated.insert(field, value);
        }
    }
    Cow::Owned(ReturnValue::Record {
        record: after.record,
        fields: translated,
    })
}

#[derive(Clone, Serialize)]
pub(super) struct Row {
    pub(super) id: Id,
    #[serde(flatten)]
    result: Observation,
    #[serde(skip)]
    source: ObservationSource,
}

impl Row {
    pub(super) fn completed(&self) -> bool {
        matches!(self.result.status, Status::Passed | Status::Failed)
    }

    pub(super) fn shared(&self) -> bool {
        self.source == ObservationSource::Shared
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ObservationSource {
    Independent,
    PureFunction,
    Recorded,
    RecordedIndependent,
    Shared,
}

#[derive(Clone, Serialize)]
struct Observation {
    status: Status,
    #[serde(flatten)]
    evidence: Evidence,
}

#[derive(Serialize)]
pub(super) struct ComparedRow {
    #[serde(flatten)]
    candidate: Row,
    #[serde(skip_serializing_if = "Option::is_none")]
    baseline: Option<Observation>,
    #[serde(skip_serializing_if = "Option::is_none")]
    comparison: Option<Comparison>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    baseline_shared: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    baseline_recorded: bool,
}

impl ComparedRow {
    pub(super) fn report(&self, graph: &Graph) -> Value {
        let mut row = json!(self);
        if let Some(differences) = self.c_output_differences(graph) {
            row["c_output_differences"] = differences;
        }
        row
    }

    fn c_output_differences(&self, graph: &Graph) -> Option<Value> {
        let Observation {
            status: Status::Failed,
            evidence: Evidence::Observation { observation },
        } = &self.candidate.result
        else {
            return None;
        };
        let export = observation.c_export?;
        let (_, _, signature) = library::c_export(graph.nodes.get(&export)?)?;
        let binding = signature.result()?;
        let (
            ReturnValue::Record {
                fields: expected, ..
            },
            Some(ReturnValue::Record { fields: actual, .. }),
        ) = (&observation.expected, &observation.actual)
        else {
            return None;
        };
        let difference = |field: Id| {
            let expected = expected.get(&field)?;
            let actual = actual.get(&field)?;
            (expected != actual).then(|| json!({"field":field,"expected":expected,"actual":actual}))
        };
        let lengths: Vec<_> = signature
            .public_arguments()
            .iter()
            .enumerate()
            .filter_map(|(argument, layout)| {
                let CArgument::Length { parameter, .. } = layout else {
                    return None;
                };
                let mut item = difference(binding.length_field(*parameter)?)?;
                item["argument"] = json!(argument);
                item["parameter"] = json!(parameter);
                Some(item)
            })
            .take(4)
            .collect();
        let returned = difference(binding.returned);
        if lengths.is_empty() && returned.is_none() {
            return None;
        }
        let mut differences = json!({"lengths":lengths});
        if let Some(returned) = returned {
            differences["returned"] = returned;
        }
        Some(differences)
    }

    fn candidate_observation(&self) -> Option<&FunctionResult> {
        match &self.candidate.result.evidence {
            Evidence::Observation { observation } => Some(observation),
            _ => None,
        }
    }
}

pub(super) fn c_output_slot_edits(
    rows: &[ComparedRow],
    base: &Graph,
    candidate: &Graph,
) -> Option<Vec<Value>> {
    let mut repairs = BTreeMap::new();
    for row in rows {
        match row.comparison {
            Some(Comparison::PassesInBoth) => continue,
            Some(Comparison::Regression) => {}
            _ => return None,
        }
        let export = row.candidate_observation()?.c_export?;
        if let Entry::Vacant(entry) = repairs.entry(export) {
            entry.insert(restore_length_slots(base, candidate, export)?);
            if repairs.len() > 4 {
                return None;
            }
        }
    }
    if repairs.is_empty() {
        return None;
    }
    for row in rows {
        let Some(observed) = row.candidate_observation() else {
            continue;
        };
        let Some(export) = observed.c_export.filter(|id| repairs.contains_key(id)) else {
            continue;
        };
        // The actual record uses the candidate's field IDs. The aligned old example
        // uses those same IDs, without rebinding them to the candidate's C slots.
        let Node::Requirement {
            targets,
            expected_result: Some(expected),
            ..
        } = base.nodes.get(&row.candidate.id)?
        else {
            return None;
        };
        if targets != &[export]
            || observed.actual.as_ref() != Some(expected)
            || !matches!(observed.execution, Execution::Exited { code: 0 })
            || observed
                .outputs
                .iter()
                .any(|check| check.first_difference.is_some())
        {
            return None;
        }
    }
    Some(
        repairs
            .into_iter()
            .map(|(id, node)| json!({"op":"replace","id":id,"node":node}))
            .collect(),
    )
}

fn restore_length_slots(base: &Graph, candidate: &Graph, export: Id) -> Option<Node> {
    let before = base.nodes.get(&export)?;
    let Node::CExport {
        result: Some(old), ..
    } = before
    else {
        return None;
    };
    let after = candidate.nodes.get(&export)?;
    let mut restored = after.clone();
    let Node::CExport {
        result: Some(new), ..
    } = &mut restored
    else {
        return None;
    };
    let fields = |binding: &crate::model::CBufferResult| {
        binding
            .lengths
            .iter()
            .map(|slot| slot.field)
            .collect::<BTreeSet<_>>()
    };
    let old_fields = fields(old);
    if old_fields != fields(new)
        || old.lengths == new.lengths
        || std::iter::once(old.record)
            .chain(std::iter::once(old.returned))
            .chain(old_fields)
            .any(|id| base.nodes.get(&id) != candidate.nodes.get(&id))
    {
        return None;
    }
    new.lengths.clone_from(&old.lengths);
    (restored == *before).then_some(restored)
}

pub(super) fn recorded(id: Id, node: &Node, graph: &Graph, share_pure: bool) -> Row {
    let Node::Requirement {
        targets,
        inputs,
        expected_result: Some(expected),
        ..
    } = node
    else {
        unreachable!("approved evidence selected a validated function example");
    };
    let target = targets[0];
    let (function, c_export, source) = match &graph.nodes[&target] {
        Node::CExport { function, .. } => (
            *function,
            Some(target),
            ObservationSource::RecordedIndependent,
        ),
        _ if share_pure => (target, None, ObservationSource::Recorded),
        _ => (target, None, ObservationSource::RecordedIndependent),
    };
    Row {
        id,
        source,
        result: Observation {
            status: Status::Passed,
            evidence: Evidence::Observation {
                observation: FunctionResult {
                    substitute: None,
                    function,
                    c_export,
                    expected: expected.clone(),
                    actual: Some(expected.clone()),
                    execution: Execution::Exited { code: 0 },
                    outputs: native::verified_output_checks(inputs),
                },
            },
        },
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Passed,
    Failed,
    Inconclusive,
    NotRun,
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
enum Comparison {
    Regression,
    CandidateUnchecked,
    BaselineUnchecked,
    FailsInBoth,
    Resolved,
    PassesInBoth,
}

impl Comparison {
    fn between(baseline: Status, candidate: Status) -> Self {
        match (baseline, candidate) {
            (_, Status::Inconclusive | Status::NotRun) => Self::CandidateUnchecked,
            (Status::Inconclusive | Status::NotRun, _) => Self::BaselineUnchecked,
            (Status::Passed, Status::Failed) => Self::Regression,
            (Status::Failed, Status::Failed) => Self::FailsInBoth,
            (Status::Failed, Status::Passed) => Self::Resolved,
            (Status::Passed, Status::Passed) => Self::PassesInBoth,
        }
    }
}

#[derive(Clone, Serialize)]
#[serde(untagged)]
enum Evidence {
    Observation {
        observation: FunctionResult,
    },
    Executable {
        executable: ExecutableObservation,
    },
    Unavailable {
        function: Id,
        expected: ReturnValue,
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

#[derive(Default, Serialize)]
pub(super) struct ComparisonCounts {
    pub(super) regression: usize,
    pub(super) candidate_unchecked: usize,
    pub(super) baseline_unchecked: usize,
    pub(super) fails_in_both: usize,
    resolved: usize,
    passes_in_both: usize,
}

pub(super) fn run(
    candidate: &Graph,
    baseline: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    examples: &[(Id, &Node)],
    verified: Option<&VerifiedArtifact>,
    counterpart: Option<(&Graph, &[Row])>,
) -> Vec<Row> {
    let mut groups = BTreeMap::<Option<Substitution>, Vec<HistoricalExample<'_>>>::new();
    let mut rows = Vec::with_capacity(examples.len());
    let mut executable = BTreeMap::<Option<Id>, Vec<ExecutableExample<'_>>>::new();
    let mut counterpart = counterpart.map(|(graph, rows)| Counterpart {
        graph,
        rows,
        same_slice: BTreeMap::new(),
    });
    let dylib = match verified {
        Some(VerifiedArtifact::Library(library)) => Some(library),
        _ => None,
    };
    let has_c_examples = examples.iter().any(|(_, node)| {
        matches!(node, Node::Requirement { targets, .. } if targets.iter().any(|id| matches!(baseline.nodes[id], Node::CExport { .. })))
    });
    let current_exports = has_c_examples.then(|| {
        library::exports(candidate)
            .map(|(id, name, _, signature)| (name, (id, signature)))
            .collect::<BTreeMap<_, _>>()
    });
    let mut executable_types = BTreeMap::new();
    for &(id, node) in examples {
        let Node::Requirement {
            expected_result,
            exit_code,
            files,
            targets,
            inputs,
            substitute,
            ..
        } = node
        else {
            unreachable!("the review selected retained native examples");
        };
        if let Some(expected) = exit_code {
            let profile = baseline.executable_profile(targets);
            let old_entry = baseline
                .executable_entry(profile)
                .expect("a retained executable example has an entry");
            let types = executable_types.entry(profile).or_insert_with(|| {
                let current = candidate.executable_entry(profile)?;
                let same_boundary = if let Some(profile) = profile {
                    same_named_output(baseline, candidate, profile)
                } else {
                    current == old_entry
                };
                same_boundary
                    .then(|| entry_types(candidate, current))
                    .flatten()
            });
            if types
                .as_ref()
                .is_some_and(|types| executable_inputs_match(types, inputs, *expected))
            {
                executable.entry(profile).or_default().push((
                    id,
                    inputs,
                    *expected,
                    files.as_deref(),
                ));
            } else {
                rows.push(unavailable(
                    id,
                    profile.unwrap_or(old_entry),
                    Literal::Integer(i32::from(*expected)).into(),
                    "incompatible_executable_entry",
                ));
            }
            continue;
        }
        let expected = expected_result
            .as_ref()
            .expect("the review selected a native example");
        let [old_target] = targets.as_slice() else {
            unreachable!("the historical snapshot was validated");
        };
        let (target, expected) =
            if let Some((symbol, _, previous)) = library::c_export(&baseline.nodes[old_target]) {
                let exports = current_exports
                    .as_ref()
                    .expect("historical C examples select the symbol table");
                let Some((target, signature)) = exports.get(symbol) else {
                    rows.push(unavailable(
                        id,
                        *old_target,
                        expected.clone(),
                        "missing_c_boundary",
                    ));
                    continue;
                };
                if signature.returns() != previous.returns()
                    || !signature.abi_parameters().eq(previous.abi_parameters())
                    || !signature.same_public_layout(previous)
                {
                    rows.push(unavailable(
                        id,
                        *old_target,
                        expected.clone(),
                        "incompatible_c_boundary",
                    ));
                    continue;
                }
                (target, rebind_c_result(previous, *signature, expected))
            } else {
                if !matches!(candidate.nodes.get(old_target), Some(Node::Function { .. })) {
                    rows.push(unavailable(
                        id,
                        *old_target,
                        expected.clone(),
                        "incompatible_example",
                    ));
                    continue;
                }
                (old_target, Cow::Borrowed(expected))
            };
        let same_public_signature =
            example_target_matches(candidate, memberships, *target, expected.ty(), inputs);
        let same_substitution = substitute.is_none_or(|alias| {
            memberships.get(&alias.function).is_some_and(|m| m.exported)
                && same_example_signature(candidate, alias.function, alias.replacement)
        });
        if same_public_signature
            && same_substitution
            && return_value_compatible(candidate, &expected)
        {
            let historical = HistoricalExample {
                id,
                targets: std::slice::from_ref(target),
                inputs,
                expected,
            };
            if let Some(checked) =
                dylib.and_then(|dylib| dylib.matching_example(candidate, historical.example()))
            {
                rows.push(observation(checked));
            } else if let Some(shared) = counterpart
                .as_mut()
                .and_then(|proof| proof.share(candidate, &historical, *substitute))
            {
                rows.push(shared);
            } else {
                groups.entry(*substitute).or_default().push(historical);
            }
        } else {
            rows.push(unavailable(
                id,
                *target,
                expected.into_owned(),
                "incompatible_example",
            ));
        }
    }
    let library = dylib.map(|verified| &verified.library);
    for (substitute, historical) in groups {
        let group: Vec<_> = historical.iter().map(HistoricalExample::example).collect();
        let result = native::run_function_examples(candidate, substitute, &group, library);
        let contains_unbuildable_target = result.as_ref().err().is_some_and(|diagnostics| {
            diagnostics.iter().any(|diagnostic| {
                matches!(
                    diagnostic.code,
                    "unfilled_hole"
                        | "unsupported_library_effect"
                        | "external_link_required"
                        | "invalid_native_archive"
                        | "missing_native_symbol"
                        | "ambiguous_native_symbol"
                        | "native_runtime_symbol_conflict"
                ) || diagnostic.code.starts_with("native_archive")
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
                let result =
                    native::run_function_examples(candidate, substitute, &examples, library);
                append_rows(&mut rows, &examples, result);
            }
        } else {
            append_rows(&mut rows, &group, result);
        }
    }
    for (profile, examples) in executable {
        let old_entry = profile
            .or(baseline.entry)
            .expect("the example has an executable target");
        let binary = match verified {
            Some(VerifiedArtifact::Executable(binary)) if profile.is_none() => Some(binary),
            _ => None,
        };
        match native::run_executable_examples(candidate, profile, &examples, binary) {
            Ok(results) => rows.extend(results.into_iter().map(executable_observation)),
            Err(diagnostics) => rows.extend(examples.iter().map(|&(id, _, expected, _)| {
                unavailable(
                    id,
                    old_entry,
                    Literal::Integer(i32::from(expected)).into(),
                    diagnostics[0].code,
                )
            })),
        }
    }
    rows.sort_by_key(|row| row.id);
    rows
}

fn same_named_output(baseline: &Graph, candidate: &Graph, profile: Id) -> bool {
    let (
        Node::Executable {
            name: before,
            function: old,
            publish_on_success: old_output,
        },
        Node::Executable {
            name: after,
            function: new,
            publish_on_success: new_output,
        },
    ) = (&baseline.nodes[&profile], &candidate.nodes[&profile])
    else {
        return false;
    };
    let position = |graph: &Graph, function, parameter| {
        let Node::Function { params, .. } = &graph.nodes[&function] else {
            return None;
        };
        params.iter().position(|id| *id == parameter)
    };
    before == after
        && old_output.is_none_or(|parameter| {
            position(baseline, *old, parameter).is_some_and(|old_position| {
                new_output.and_then(|output| position(candidate, *new, output))
                    == Some(old_position)
            })
        })
}

fn append_rows(
    rows: &mut Vec<Row>,
    examples: &[FunctionExample<'_>],
    checked: Outcome<Vec<FunctionCheck>>,
) {
    match checked {
        Ok(results) => rows.extend(results.into_iter().map(observation)),
        Err(diagnostics) => rows.extend(examples.iter().map(|&(id, targets, _, expected)| {
            unavailable(id, targets[0], expected.clone(), diagnostics[0].code)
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
    let source = if check.reusable_observation() {
        ObservationSource::PureFunction
    } else {
        ObservationSource::Independent
    };
    Row {
        id: check.requirement,
        source,
        result: Observation {
            status,
            evidence: Evidence::Observation {
                observation: check.result,
            },
        },
    }
}

fn executable_observation(observed: ExecutableObservation) -> Row {
    let status = if observed.passed {
        Status::Passed
    } else if matches!(observed.execution, Execution::Exited { .. }) {
        Status::Failed
    } else {
        Status::Inconclusive
    };
    Row {
        id: observed.requirement,
        source: ObservationSource::Independent,
        result: Observation {
            status,
            evidence: Evidence::Executable {
                executable: observed,
            },
        },
    }
}

fn unavailable(id: Id, function: Id, expected: ReturnValue, reason: &'static str) -> Row {
    Row {
        id,
        source: ObservationSource::Independent,
        result: Observation {
            status: Status::NotRun,
            evidence: Evidence::Unavailable {
                function,
                expected,
                reason,
            },
        },
    }
}

pub(super) fn compare(candidate: Vec<Row>, baseline: Option<Vec<Row>>) -> Vec<ComparedRow> {
    let mut baseline = baseline.map(Vec::into_iter);
    candidate
        .into_iter()
        .map(|candidate| {
            let baseline_shared = baseline.is_some() && candidate.shared();
            let mut baseline_recorded = false;
            let baseline = baseline.as_mut().map(|rows| {
                let row = rows.next().expect("both versions use the same examples");
                assert_eq!(row.id, candidate.id);
                baseline_recorded = matches!(
                    row.source,
                    ObservationSource::Recorded | ObservationSource::RecordedIndependent
                );
                row.result
            });
            let comparison = baseline
                .as_ref()
                .map(|row| Comparison::between(row.status, candidate.result.status));
            ComparedRow {
                candidate,
                baseline,
                comparison,
                baseline_shared,
                baseline_recorded,
            }
        })
        .collect()
}

pub(super) fn summarize(
    rows: Vec<ComparedRow>,
    compare_baseline: bool,
) -> (Counts, Option<ComparisonCounts>, Vec<ComparedRow>) {
    let mut counts = Counts {
        total: rows.len(),
        ..Counts::default()
    };
    let mut comparisons = compare_baseline.then(ComparisonCounts::default);
    let mut examples = Vec::new();
    for row in rows {
        let counter = match row.candidate.result.status {
            Status::Passed => &mut counts.passed,
            Status::Failed => &mut counts.failed,
            Status::Inconclusive => &mut counts.inconclusive,
            Status::NotRun => &mut counts.not_run,
        };
        *counter += 1;
        if let (Some(comparison), Some(counts)) = (row.comparison, comparisons.as_mut()) {
            let counter = match comparison {
                Comparison::Regression => &mut counts.regression,
                Comparison::CandidateUnchecked => &mut counts.candidate_unchecked,
                Comparison::BaselineUnchecked => &mut counts.baseline_unchecked,
                Comparison::FailsInBoth => &mut counts.fails_in_both,
                Comparison::Resolved => &mut counts.resolved,
                Comparison::PassesInBoth => &mut counts.passes_in_both,
            };
            *counter += 1;
        }
        let include = row.comparison.map_or(
            row.candidate.result.status != Status::Passed && examples.len() < 4,
            |comparison| comparison != Comparison::PassesInBoth,
        );
        if include {
            let key = (row.comparison, row.candidate.id);
            let at = examples.partition_point(|sample: &ComparedRow| {
                (sample.comparison, sample.candidate.id) <= key
            });
            if at < 4 {
                if examples.len() == 4 {
                    examples.pop();
                }
                examples.insert(at, row);
            }
        }
    }
    (counts, comparisons, examples)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restoring_slots_must_preserve_examples_that_already_pass() {
        let expected: ReturnValue = serde_json::from_value(json!({
            "record":1,"fields":{"2":0,"3":{"size":3},"4":{"size":7}},
        }))
        .unwrap();
        let swapped: ReturnValue = serde_json::from_value(json!({
            "record":1,"fields":{"2":0,"3":{"size":7},"4":{"size":3}},
        }))
        .unwrap();
        let requirement = json!({"kind":"requirement","statement":"Keep physical slots","targets":[5],
            "retained":true,"expected_result":expected});
        let exported = json!({"kind":"c_export","symbol":"decode","function":6,
            "signature":{"params":["const_bytes","mutable_bytes"],"returns":"i32"},
            "result":{"record":1,"returned":2,"lengths":[{"parameter":0,"field":3},{"parameter":1,"field":4}]}});
        let base: Graph =
            serde_json::from_value(json!({"format":1,"revision":1,"next_id":9,"nodes":{
                "1":{"kind":"record_type","name":"Counts","fields":[2,3,4]},
                "2":{"kind":"record_field","name":"status","ty":"i32"},
                "3":{"kind":"record_field","name":"consumed","ty":"size"},
                "4":{"kind":"record_field","name":"written","ty":"size"},
                "5":exported,"7":requirement,"8":requirement,
            }}))
            .unwrap();
        let mut candidate = base.clone();
        let Node::CExport {
            result: Some(binding),
            ..
        } = candidate.nodes.get_mut(&Id(5)).unwrap()
        else {
            panic!("expected a counted C declaration");
        };
        binding.lengths[0].field = Id(4);
        binding.lengths[1].field = Id(3);
        let row = |id, comparison, actual| ComparedRow {
            candidate: Row {
                id: Id(id),
                source: ObservationSource::Independent,
                result: Observation {
                    status: if comparison == Comparison::Regression {
                        Status::Failed
                    } else {
                        Status::Passed
                    },
                    evidence: Evidence::Observation {
                        observation: FunctionResult {
                            substitute: None,
                            function: Id(6),
                            c_export: Some(Id(5)),
                            expected: swapped.clone(),
                            actual: Some(actual),
                            execution: Execution::Exited { code: 0 },
                            outputs: Vec::new(),
                        },
                    },
                },
            },
            comparison: Some(comparison),
            baseline: None,
            baseline_shared: false,
            baseline_recorded: true,
        };
        let mut rows = vec![row(7, Comparison::Regression, expected)];
        assert_eq!(
            c_output_slot_edits(&rows, &base, &candidate).unwrap().len(),
            1
        );
        rows.push(row(8, Comparison::PassesInBoth, swapped.clone()));
        assert!(c_output_slot_edits(&rows, &base, &candidate).is_none());
    }
}
