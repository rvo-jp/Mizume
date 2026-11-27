use super::{OVERVIEW_PARAMETER_BYTES, overview_parameters};
use crate::{
    check::example_target_matches,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Literal, Membership, Node, ReturnValue},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const MAX_REQUIREMENTS: usize = 4;
const STATEMENT_LIMIT: usize = 480;
const STATEMENT_BUDGET: usize = 4 * 1024;

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum ExampleCase {
    Values {
        inputs: Vec<Literal>,
        expected_result: Literal,
    },
    Reference {
        from_requirement: Id,
    },
}

impl ExampleCase {
    fn resolve(self, graph: &Graph) -> Outcome<(Vec<Input>, ReturnValue)> {
        match self {
            Self::Values {
                inputs,
                expected_result,
            } => Ok((
                inputs
                    .into_iter()
                    .map(|value| Input::from(ReturnValue::Scalar(value)))
                    .collect(),
                ReturnValue::Scalar(expected_result),
            )),
            Self::Reference { from_requirement } => match graph.nodes.get(&from_requirement) {
                Some(Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(expected),
                    substitute: None,
                    ..
                }) if targets.len() == 1
                    && inputs.iter().all(|input| !matches!(input, Input::Path(_))) =>
                {
                    Ok((inputs.clone(), expected.clone()))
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

#[derive(Serialize)]
#[serde(rename_all = "snake_case", tag = "status")]
pub(super) enum ExampleVerdict {
    Matches { id: Id },
    Differs { id: Id },
    Conflicting { matching: Id, different: Id },
    Unrecorded,
    Incompatible,
}

#[derive(Default)]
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

    fn verdict(self) -> ExampleVerdict {
        match (self.matching, self.different) {
            (Some(matching), Some(different)) => ExampleVerdict::Conflicting {
                matching,
                different,
            },
            (Some(id), None) => ExampleVerdict::Matches { id },
            (None, Some(id)) => ExampleVerdict::Differs { id },
            (None, None) => ExampleVerdict::Unrecorded,
        }
    }
}

fn same_arguments(requested: &[Input], recorded: &[Input]) -> bool {
    requested.len() == recorded.len()
        && requested
            .iter()
            .zip(recorded)
            .all(|(input, observed)| match (input, observed) {
                (Input::Output { output }, Input::Output { output: other }) => {
                    output.initial == other.initial
                }
                _ => input == observed,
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
        ) if record == other => compare_observations(
            fields
                .iter()
                .map(|(id, value)| observed.get(id).map(|found| found == value)),
        ),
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

pub(super) fn compare_cases(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    entries: impl IntoIterator<Item = Id>,
    case: ExampleCase,
) -> Outcome<BTreeMap<Id, ExampleVerdict>> {
    let (inputs, expected) = case.resolve(graph)?;
    let mut verdicts = BTreeMap::new();
    let mut eligible = BTreeMap::<Id, ExampleEvidence>::new();
    for id in entries {
        if example_target_matches(graph, memberships, id, expected.ty(), &inputs) {
            eligible.insert(id, ExampleEvidence::default());
        } else {
            verdicts.insert(id, ExampleVerdict::Incompatible);
        }
    }

    if !eligible.is_empty() {
        for (&id, node) in &graph.nodes {
            let Node::Requirement {
                targets,
                inputs: recorded,
                expected_result: Some(result),
                substitute: None,
                ..
            } = node
            else {
                continue;
            };
            if let [target] = targets.as_slice()
                && let Some(evidence) = eligible.get_mut(target)
                && same_arguments(&inputs, recorded)
                && let Some(matches) = compare_observations(
                    std::iter::once(compare_returns(&expected, result))
                        .chain(compare_outputs(&inputs, recorded)),
                )
            {
                evidence.record(id, matches);
            }
        }
    }
    verdicts.extend(
        eligible
            .into_iter()
            .map(|(id, evidence)| (id, evidence.verdict())),
    );
    Ok(verdicts)
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Evidence {
    Statement,
    SavedExample,
    SavedCondition,
}

struct Requirement<'a> {
    id: Id,
    statement: &'a str,
    retained: bool,
    evidence: Evidence,
    occurrences: usize,
}

impl Requirement<'_> {
    fn display_order(&self) -> (bool, bool, Id) {
        (
            self.evidence != Evidence::SavedCondition,
            !self.retained,
            self.id,
        )
    }
}

#[derive(Default)]
struct Requirements<'a> {
    groups: Vec<Requirement<'a>>,
    shared: Vec<Id>,
    omitted: bool,
}

impl<'a> Requirements<'a> {
    fn add_shared(&mut self, id: Id) {
        if self.shared.last() == Some(&id) {
            return;
        }
        if self.shared.len() < MAX_REQUIREMENTS {
            self.shared.push(id);
        } else {
            self.omitted = true;
        }
    }

    fn add(&mut self, requirement: Requirement<'a>) {
        if let Some(group) = self.groups.iter_mut().find(|group| {
            requirement.evidence == Evidence::SavedExample
                && group.evidence == Evidence::SavedExample
                && group.statement == requirement.statement
                && group.retained == requirement.retained
        }) {
            group.occurrences += 1;
        } else {
            self.groups.push(requirement);
            self.groups.sort_by_key(Requirement::display_order);
            if self.groups.len() > MAX_REQUIREMENTS {
                self.groups.pop();
                self.omitted = true;
            }
        }
    }
}

fn collect_requirements(
    graph: &Graph,
    entries: impl IntoIterator<Item = Id>,
) -> BTreeMap<Id, Requirements<'_>> {
    let mut selected: BTreeMap<_, Requirements<'_>> = entries
        .into_iter()
        .map(|id| (id, Requirements::default()))
        .collect();
    for (&id, node) in &graph.nodes {
        let Node::Requirement {
            expected_result,
            targets,
            statement,
            retained,
            postcondition,
            preserve_reference,
            preserve_result_from,
            delegation,
            allowed_file_effects,
            file_read_limits,
            forbid_calls,
            parameter_flow,
            ..
        } = node
        else {
            continue;
        };
        let [target] = targets.as_slice() else {
            for target in targets {
                if let Some(requirements) = selected.get_mut(target) {
                    requirements.add_shared(id);
                }
            }
            continue;
        };
        let Some(requirements) = selected.get_mut(target) else {
            continue;
        };
        let evidence = if postcondition.is_some()
            || *preserve_reference
            || preserve_result_from.is_some()
            || delegation.is_some()
            || allowed_file_effects.is_some()
            || file_read_limits.is_some()
            || forbid_calls.is_some()
            || parameter_flow.is_some()
        {
            Evidence::SavedCondition
        } else if expected_result.is_some() {
            Evidence::SavedExample
        } else {
            Evidence::Statement
        };
        requirements.add(Requirement {
            id,
            statement,
            retained: *retained,
            evidence,
            occurrences: 1,
        });
    }
    selected
}

pub(super) fn project(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    roots: Vec<(Id, Value)>,
    next: Option<Id>,
    c_api: bool,
    case: Option<ExampleCase>,
) -> Outcome<Value> {
    let entries = || roots.iter().map(|(id, _)| *id);
    let comparisons = case
        .map(|case| compare_cases(graph, memberships, entries(), case))
        .transpose()?;
    let key = if c_api { "exports" } else { "functions" };
    if roots.is_empty() {
        return Ok(json!({"revision":graph.revision,(key):[],"next_after":next}));
    }
    let selected = if comparisons.is_some() {
        BTreeMap::new()
    } else {
        collect_requirements(graph, entries())
    };

    let mut parameter_budget = OVERVIEW_PARAMETER_BYTES;
    let mut statement_budget = STATEMENT_BUDGET;
    let entries: Vec<_> = roots
        .into_iter()
        .map(|(id, mut summary)| {
            let object = summary.as_object_mut().expect("summary is an object");
            object.remove("kind");
            let function = match &graph.nodes[&id] {
                Node::Function { params, .. } => {
                    object.remove("exported");
                    if let Some((parameters, bytes)) =
                        overview_parameters(graph, params, parameter_budget)
                    {
                        object.remove("parameter_count");
                        object.insert("parameters".into(), json!(parameters));
                        parameter_budget -= bytes;
                    }
                    id
                }
                Node::CExport { function, .. } => *function,
                _ => unreachable!("API views include only functions and C exports"),
            };
            let module = memberships[&function].module;
            let Node::Module { name, .. } = &graph.nodes[&module] else {
                unreachable!("a function membership refers to a module");
            };
            object.insert("module".into(), json!({"id":module,"name":name}));
            if let Some(comparisons) = &comparisons {
                object.insert("saved_example".into(), json!(comparisons[&id]));
                return summary;
            }
            let requirements = &selected[&id];
            if !requirements.shared.is_empty() {
                object.insert("shared_requirements".into(), json!(requirements.shared));
            }
            if requirements.omitted {
                object.insert("requirements_omitted".into(), json!(true));
            }
            let rows: Vec<_> = requirements
                .groups
                .iter()
                .map(|group| {
                    let mut row = json!({
                        "id": group.id, "retained": group.retained,
                        "evidence": group.evidence, "occurrences": group.occurrences,
                    });
                    if group.statement.len() <= STATEMENT_LIMIT {
                        let encoded = json!(group.statement);
                        let bytes = encoded.to_string().len();
                        if bytes <= statement_budget {
                            row["statement"] = encoded;
                            statement_budget -= bytes;
                            return row;
                        }
                    }
                    row["statement_omitted"] = json!(true);
                    row
                })
                .collect();
            object.insert("requirements".into(), json!(rows));
            summary
        })
        .collect();
    Ok(json!({"revision":graph.revision,(key):entries,"next_after":next}))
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
                .map(|&(id, value)| (Id(id), Literal::Integer(value)))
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
