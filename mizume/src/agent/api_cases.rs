//! Compare saved examples and observe native results at the same typed inputs.
use crate::{
    check::fixtures::{example_target_matches, saved_result_compatible},
    effects::{Effect, EffectIndex},
    kernel::{Kernel, Outcome, failure},
    model::{FileEffect, Graph, Id, Input, Literal, Node, RequirementSelection, ReturnValue},
    native,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const MIN_CASES: usize = 2;
const MAX_CASES: usize = 8;
pub(super) const EXAMPLE_QUERY_DESCRIPTION: &str = "Compare direct saved examples at exact typed inputs, including output buffer initial bytes. Use from_requirement to reuse a saved input and its expected result. With all_of, give distinct inputs of the same signature. Substitution and path examples are excluded.";

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum ExampleCase {
    Values {
        inputs: Vec<Literal>,
        expected_result: Literal,
    },
    Reference {
        from_requirement: Id,
        expected_result: Option<ReturnValue>,
    },
}

impl ExampleCase {
    fn resolve(self, graph: &Graph) -> Outcome<ResolvedCase> {
        match self {
            Self::Values {
                inputs,
                expected_result,
            } => Ok(ResolvedCase {
                inputs: inputs
                    .into_iter()
                    .map(|value| Input::from(ReturnValue::Scalar(value)))
                    .collect(),
                expected: ReturnValue::Scalar(expected_result),
            }),
            Self::Reference {
                from_requirement,
                expected_result,
            } => match graph.nodes.get(&from_requirement) {
                Some(Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(expected),
                    substitute: None,
                    ..
                }) if targets.len() == 1
                    && inputs.iter().all(|input| !matches!(input, Input::Path(_))) =>
                {
                    let result = expected_result.unwrap_or_else(|| expected.clone());
                    if result.ty() != expected.ty() || !saved_result_compatible(graph, &result) {
                        return Err(failure(
                            "invalid_case_result",
                            from_requirement,
                            "the requested result needs the saved example's result type and valid fields",
                        ));
                    }
                    Ok(ResolvedCase {
                        inputs: inputs.clone(),
                        expected: result,
                    })
                }
                _ => Err(failure(
                    "invalid_case_source",
                    from_requirement,
                    "select a direct saved return example without path inputs",
                )),
            },
        }
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum ExampleQuery {
    Single(ExampleCase),
    All {
        #[schemars(length(min = MIN_CASES, max = MAX_CASES))]
        all_of: Vec<ExampleCase>,
    },
}

struct ResolvedCase {
    inputs: Vec<Input>,
    expected: ReturnValue,
}

impl ResolvedCase {
    fn compare(&self, graph: &Graph, inputs: &[Input], result: &ReturnValue) -> Option<bool> {
        if !same_arguments(graph, &self.inputs, inputs) {
            return None;
        }
        compare_observations(
            std::iter::once(compare_returns(&self.expected, result))
                .chain(compare_outputs(&self.inputs, inputs)),
        )
    }
}

impl ExampleQuery {
    fn resolve(self, graph: &Graph) -> Outcome<Vec<ResolvedCase>> {
        let cases = match self {
            Self::Single(case) => return Ok(vec![case.resolve(graph)?]),
            Self::All { all_of } if (MIN_CASES..=MAX_CASES).contains(&all_of.len()) => all_of,
            Self::All { .. } => {
                return Err(failure(
                    "invalid_case_count",
                    None,
                    format!("give {MIN_CASES} to {MAX_CASES} cases in all_of"),
                ));
            }
        };
        let cases: Vec<_> = cases
            .into_iter()
            .map(|case| case.resolve(graph))
            .collect::<Outcome<_>>()?;
        let first = &cases[0];
        for (index, case) in cases.iter().enumerate().skip(1) {
            if case.expected.ty() != first.expected.ty()
                || case
                    .inputs
                    .iter()
                    .map(Input::ty)
                    .ne(first.inputs.iter().map(Input::ty))
            {
                return Err(failure(
                    "inconsistent_case_types",
                    None,
                    format!("case {index} needs the same input and result types as case 0"),
                ));
            }
            if let Some(duplicate) = cases[..index]
                .iter()
                .position(|other| same_arguments(graph, &case.inputs, &other.inputs))
            {
                return Err(failure(
                    "duplicate_case_inputs",
                    None,
                    format!(
                        "cases {duplicate} and {index} have the same input; require their results in one saved example"
                    ),
                ));
            }
        }
        Ok(cases)
    }
}

#[derive(Serialize)]
#[serde(untagged)]
pub(super) enum MatchingExamples {
    Single { id: Id },
    All { ids: Vec<Id> },
}

impl MatchingExamples {
    pub(super) fn ids(&self) -> &[Id] {
        match self {
            Self::Single { id } => std::slice::from_ref(id),
            Self::All { ids } => ids,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case", tag = "status")]
enum ExampleVerdict {
    Matches {
        #[serde(flatten)]
        examples: MatchingExamples,
    },
    Differs {
        id: Id,
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Conflicting {
        matching: Id,
        different: Id,
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Unrecorded {
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Incompatible,
}

#[derive(Clone, Default)]
struct ExampleEvidence {
    matching: Option<Id>,
    different: Option<Id>,
}

impl ExampleEvidence {
    fn record(&mut self, id: Id, matches: bool) {
        let first = if matches {
            &mut self.matching
        } else {
            &mut self.different
        };
        first.get_or_insert(id);
    }
}

fn verdict(evidence: Vec<ExampleEvidence>) -> ExampleVerdict {
    let multiple = evidence.len() > 1;
    let mut matches = Vec::with_capacity(evidence.len());
    let mut different = None;
    let mut unrecorded = None;
    for (index, observation) in evidence.into_iter().enumerate() {
        let case_index = multiple.then_some(index);
        match (observation.matching, observation.different) {
            (Some(matching), Some(different)) => {
                return ExampleVerdict::Conflicting {
                    matching,
                    different,
                    case_index,
                };
            }
            (Some(id), None) => matches.push(id),
            (None, Some(id)) => {
                different.get_or_insert(ExampleVerdict::Differs { id, case_index });
            }
            (None, None) => {
                unrecorded.get_or_insert(ExampleVerdict::Unrecorded { case_index });
            }
        }
    }
    if let Some(blocking) = different.or(unrecorded) {
        return blocking;
    }
    let examples = if multiple {
        MatchingExamples::All { ids: matches }
    } else {
        MatchingExamples::Single { id: matches[0] }
    };
    ExampleVerdict::Matches { examples }
}

fn same_arguments(graph: &Graph, requested: &[Input], recorded: &[Input]) -> bool {
    requested.len() == recorded.len()
        && requested
            .iter()
            .zip(recorded)
            .all(|(input, observed)| match (input, observed) {
                (Input::Output { output }, Input::Output { output: other }) => {
                    output.initial == other.initial
                }
                _ => input.same_value(observed, graph),
            })
}

// Missing observations cannot confirm a case, but a known difference can disprove it.
fn compare_observations(checks: impl IntoIterator<Item = Option<bool>>) -> Option<bool> {
    let mut complete = true;
    for check in checks {
        match check {
            Some(true) => {}
            Some(false) => return Some(false),
            None => complete = false,
        }
    }
    complete.then_some(true)
}

fn compare_returns(expected: &ReturnValue, recorded: &ReturnValue) -> Option<bool> {
    match (expected, recorded) {
        (
            ReturnValue::Record { record, fields },
            ReturnValue::Record {
                record: other,
                fields: observed,
            },
        ) if record == other => compare_observations(fields.iter().map(|(id, value)| {
            observed
                .get(id)
                .and_then(|found| compare_returns(value, found))
        })),
        (ReturnValue::Sum(expected), ReturnValue::Sum(recorded))
            if expected.sum == recorded.sum && expected.variant == recorded.variant =>
        {
            match (expected.payload.as_deref(), recorded.payload.as_deref()) {
                (Some(expected), Some(recorded)) => compare_returns(expected, recorded),
                _ => Some(expected.payload == recorded.payload),
            }
        }
        _ => Some(expected == recorded),
    }
}

fn compare_outputs(requested: &[Input], recorded: &[Input]) -> impl Iterator<Item = Option<bool>> {
    requested
        .iter()
        .zip(recorded)
        .filter_map(|(input, observed)| match (input, observed) {
            (Input::Output { output }, Input::Output { output: other }) => output
                .expected
                .as_ref()
                .map(|expected| other.expected.as_ref().map(|found| found == expected)),
            _ => None,
        })
}

pub(super) struct Comparisons(BTreeMap<Id, ExampleVerdict>);

pub(super) fn compare_cases(
    graph: &Graph,
    entries: impl IntoIterator<Item = Id>,
    case: ExampleQuery,
) -> Outcome<Comparisons> {
    let cases = case.resolve(graph)?;
    let first = &cases[0];
    let memberships = graph.function_memberships();
    let mut verdicts = BTreeMap::new();
    let mut eligible = BTreeMap::new();
    for id in entries {
        if example_target_matches(graph, &memberships, id, first.expected.ty(), &first.inputs) {
            eligible.insert(id, vec![ExampleEvidence::default(); cases.len()]);
        } else {
            verdicts.insert(id, ExampleVerdict::Incompatible);
        }
    }

    let targets = eligible.keys().copied().collect();
    for (id, node) in
        graph.requirements_declared_for(&targets, RequirementSelection::DirectReturnExamples)
    {
        let Node::Requirement {
            targets,
            inputs: recorded,
            expected_result: Some(result),
            ..
        } = node
        else {
            continue;
        };
        if let [target] = targets.as_slice()
            && let Some(evidence) = eligible.get_mut(target)
        {
            for (case, observed) in cases.iter().zip(evidence) {
                if let Some(matches) = case.compare(graph, recorded, result) {
                    observed.record(id, matches);
                }
            }
        }
    }
    verdicts.extend(
        eligible
            .into_iter()
            .map(|(id, evidence)| (id, verdict(evidence))),
    );
    Ok(Comparisons(verdicts))
}

fn at_case(mut receipt: Value, case_index: Option<usize>) -> Value {
    if let Some(index) = case_index {
        receipt["case_index"] = json!(index);
    }
    receipt
}

impl Comparisons {
    pub(super) fn receipt(&self, id: Id) -> Value {
        json!(self.0[&id])
    }

    pub(super) fn coverage(&self) -> Value {
        let mut coverage = CaseCoverage::default();
        for verdict in self.0.values() {
            let count = match verdict {
                ExampleVerdict::Matches { .. } => &mut coverage.matches,
                ExampleVerdict::Differs { .. } => &mut coverage.differs,
                ExampleVerdict::Conflicting { .. } => &mut coverage.conflicting,
                ExampleVerdict::Unrecorded { .. } => &mut coverage.unrecorded,
                ExampleVerdict::Incompatible => &mut coverage.incompatible,
            };
            *count += 1;
        }
        json!(coverage)
    }

    pub(super) fn select(&self) -> Result<(Id, &MatchingExamples), Value> {
        let verdicts = &self.0;
        for (id, verdict) in verdicts {
            if let ExampleVerdict::Conflicting {
                matching,
                different,
                case_index,
            } = verdict
            {
                return Err(at_case(
                    json!({"status":"conflicting","export":id,"matching":matching,"different":different}),
                    *case_index,
                ));
            }
        }
        for (id, verdict) in verdicts {
            if let ExampleVerdict::Unrecorded { case_index } = verdict {
                return Err(at_case(
                    json!({"status":"unrecorded","export":id}),
                    *case_index,
                ));
            }
        }
        let mut matching = verdicts.iter().filter_map(|(&id, verdict)| match verdict {
            ExampleVerdict::Matches { examples } => Some((id, examples)),
            _ => None,
        });
        match (matching.next(), matching.next()) {
            (None, _) => Err(json!({"status":"no_match"})),
            (Some((first, _)), Some((second, _))) => {
                Err(json!({"status":"ambiguous","exports":[first,second]}))
            }
            (Some(entry), None) => Ok(entry),
        }
    }
}

#[derive(Default, Serialize)]
struct CaseCoverage {
    matches: usize,
    differs: usize,
    conflicting: usize,
    unrecorded: usize,
    incompatible: usize,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct NativeCase {
    target: Id,
    revision: Option<u32>,
    #[schemars(description = EXAMPLE_QUERY_DESCRIPTION)]
    case: ExampleQuery,
}

pub(super) fn observe_case(kernel: &Kernel, args: NativeCase) -> Outcome<Value> {
    let graph = kernel.committed();
    kernel.require_revision(args.revision.unwrap_or(graph.revision))?;
    let cases = args.case.resolve(graph)?;
    let first = &cases[0];
    let target = args.target;
    if !example_target_matches(
        graph,
        &graph.function_memberships(),
        target,
        first.expected.ty(),
        &first.inputs,
    ) {
        return Err(failure(
            "incompatible_api_case",
            target,
            "choose a public API with matching input and result types",
        ));
    }
    let function = match graph.nodes[&target] {
        Node::CExport { function, .. } => function,
        _ => target,
    };
    let effects = EffectIndex::of(graph, false);
    if effects.has_any(
        function,
        &[
            Effect::File(FileEffect::Read),
            Effect::File(FileEffect::Write),
            Effect::ExternalCall,
            Effect::Pending,
        ],
    ) {
        let effects = effects.report(function);
        return Ok(
            json!({"revision":graph.revision,"target":target,"status":"blocked_effects","effects":effects}),
        );
    }
    let requests: Vec<_> = cases
        .iter()
        .map(|case| native::FunctionExample::probe(target, &case.inputs, &case.expected))
        .collect();
    let Some(observations) = native::probe_return_examples(graph, &requests)? else {
        return Ok(json!({"revision":graph.revision,"target":target,"status":"inconclusive"}));
    };
    if observations.len() != cases.len() {
        return Err(failure(
            "invalid_native_result",
            target,
            "expected one observation per requested case",
        ));
    }
    let observed: Vec<_> = observations.into_iter().enumerate().map(|(index, observation)| {
        let mut row = json!({"case_index":index,"status":if observation.passed {"matches"} else {"differs"}});
        if !observation.passed {
            if let Some(actual) = observation.result.actual.and_then(|result| result.scalar())
                && Some(actual) != cases[index].expected.scalar()
            {
                row["actual_result"] = json!(actual);
            }
            if let Some(output) = observation.result.outputs.iter().find(|output| output.first_difference.is_some()) {
                row["output_difference"] = json!(output);
            }
        }
        row
    }).collect();
    Ok(json!({"revision":graph.revision,"target":target,"status":"checked","cases":observed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saved_record_outcomes_only_compare_requested_fields() {
        let result = |fields: &[(u32, i32)]| ReturnValue::Record {
            record: Id(1),
            fields: fields
                .iter()
                .map(|&(id, value)| (Id(id), Literal::Integer(value).into()))
                .collect(),
        };
        let partial = result(&[(2, 6)]);
        let complete = result(&[(2, 6), (3, 7)]);
        let different = result(&[(2, 8)]);
        assert_eq!(compare_returns(&partial, &complete), Some(true));
        assert_eq!(compare_returns(&complete, &partial), None);
        assert_eq!(compare_returns(&complete, &different), Some(false));
        assert_eq!(compare_returns(&complete, &result(&[(3, 8)])), Some(false));
    }
}
