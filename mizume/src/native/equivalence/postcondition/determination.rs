//! Compare two evaluations of the same function with selected inputs shared.
use super::{ComparedRun, Postcondition, unsupported};
use crate::{
    check::field_projection,
    model::{ApprovedPostcondition, DeterminedResult, Graph, Id, Node, ReturnValue},
    native::equivalence::{
        replay_examples,
        shape::{Boundary, ValueShape},
        smt::{self, AFTER, BEFORE, EstablishedDetermination},
        solver::{self, Purpose, Strategy},
    },
};
use std::collections::{BTreeMap, BTreeSet};

type Check = (Postcondition, Vec<Id>);

/// Results and premises belong to one validated candidate. A selected caller
/// may need proof of a dependency outside the selected reporting scope.
pub(crate) struct DeterminationVerifier<'a> {
    graph: &'a Graph,
    checks: BTreeMap<Id, Check>,
    established: BTreeMap<Id, Vec<EstablishedDetermination<'a>>>,
    by_function: Option<BTreeMap<Id, Vec<Id>>>,
}

impl<'a> DeterminationVerifier<'a> {
    pub(crate) fn new(graph: &'a Graph) -> Self {
        Self {
            graph,
            checks: BTreeMap::new(),
            established: BTreeMap::new(),
            by_function: None,
        }
    }

    pub(crate) fn verify(&mut self, requirement: Id) -> Check {
        if let Some(previous) = self.checks.get(&requirement) {
            return previous.clone();
        }
        let (function, condition) =
            determination(self.graph, requirement).expect("selected determination");
        let mut result =
            verify_result_determination(self.graph, function, condition, &self.established);
        if matches!(
            result.0,
            Postcondition::Unsupported {
                reason: "translation_limit",
                ..
            } | Postcondition::Inconclusive {
                reason: "solver_timeout" | "solver_unknown"
            }
        ) {
            let mut added_premise = false;
            for dependency in self.prerequisites(function) {
                if !self.checks.contains_key(&dependency) {
                    let (callee, condition) =
                        determination(self.graph, dependency).expect("indexed determination");
                    let result = verify_result_determination(
                        self.graph,
                        callee,
                        condition,
                        &self.established,
                    );
                    added_premise |= self.record(dependency, callee, condition, result);
                }
            }
            if added_premise {
                result =
                    verify_result_determination(self.graph, function, condition, &self.established);
            }
        }
        self.record(requirement, function, condition, result.clone());
        result
    }

    fn record(
        &mut self,
        requirement: Id,
        function: Id,
        condition: &'a DeterminedResult,
        check: Check,
    ) -> bool {
        let verified = matches!(check.0, Postcondition::Satisfied);
        if verified {
            self.established
                .entry(function)
                .or_default()
                .push(EstablishedDetermination {
                    requirement,
                    condition,
                });
        }
        self.checks.insert(requirement, check);
        verified
    }

    fn prerequisites(&mut self, function: Id) -> Vec<Id> {
        let by_function = self.by_function.get_or_insert_with(|| {
            let mut indexed = BTreeMap::<Id, Vec<Id>>::new();
            for &id in self.graph.nodes.keys() {
                if let Some((target, _)) = determination(self.graph, id) {
                    indexed.entry(target).or_default().push(id);
                }
            }
            indexed
        });
        let mut checked = BTreeSet::new();
        let mut pending = vec![(function, false)];
        let mut prerequisites = Vec::new();
        while let Some((id, visited)) = pending.pop() {
            if visited {
                if let Some(requirements) = by_function.get(&id) {
                    prerequisites.extend(requirements.iter().copied());
                }
            } else if checked.insert(id) {
                if id != function && by_function.contains_key(&id) {
                    pending.push((id, true));
                }
                self.graph.nodes[&id].executable_dependencies(|child| pending.push((child, false)));
            }
        }
        prerequisites
    }
}

fn determination(graph: &Graph, requirement: Id) -> Option<(Id, &DeterminedResult)> {
    let Node::Requirement {
        retained: true,
        targets,
        postcondition: Some(condition),
        ..
    } = graph.nodes.get(&requirement)?
    else {
        return None;
    };
    let ([function], ApprovedPostcondition::Determined(condition)) =
        (targets.as_slice(), condition.as_ref())
    else {
        return None;
    };
    Some((*function, condition))
}

fn verify_result_determination(
    graph: &Graph,
    function: Id,
    condition: &DeterminedResult,
    checked: &BTreeMap<Id, Vec<EstablishedDetermination<'_>>>,
) -> Check {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a validated determination targets one public function");
    };
    let varied: Vec<_> = params
        .iter()
        .enumerate()
        .filter_map(|(slot, id)| (!condition.determined_by.contains(id)).then_some(slot))
        .collect();
    let mut signature = match Boundary::for_function(graph, function) {
        Ok(signature) => signature,
        Err(issue) => return (unsupported("candidate", issue), Vec::new()),
    };
    let observed = condition.field.map(|field| {
        let (record, ty) =
            field_projection(graph, function, field).expect("validated scalar projection");
        signature.returns = ValueShape::Scalar(ty);
        (record, field)
    });
    let exact = BTreeMap::new();
    let prepare = |premises, concrete_callee| {
        smt::determination_query(
            graph,
            function,
            &signature,
            &varied,
            condition.field,
            premises,
            concrete_callee,
        )
    };
    let outputs = [(BEFORE, &signature.returns), (AFTER, &signature.returns)];
    let solve = |prepared: smt::DeterminationQuery, outputs: &[(&str, &ValueShape)]| {
        solver::solve(
            prepared.formula,
            &prepared.inputs,
            outputs,
            Strategy::Equality,
            Purpose::Verification,
        )
    };
    let mut abstracted = BTreeSet::new();
    let exact_query = match prepare(checked, None) {
        Ok(prepared) if prepared.premises.is_empty() => Ok(prepared),
        Ok(mut prepared) => {
            let used = std::mem::take(&mut prepared.premises);
            abstracted = std::mem::take(&mut prepared.abstracted);
            if matches!(solve(prepared, &[]), Ok(None)) {
                return (Postcondition::Satisfied, used.into_iter().collect());
            }
            prepare(&exact, None)
        }
        Err(_) if !checked.is_empty() => prepare(&exact, None),
        Err(issue) => Err(issue),
    };
    let prepared = match exact_query {
        Ok(prepared) => prepared,
        Err(issue) => {
            if issue.reason == "translation_limit"
                && abstracted.len() > 1
                && let Some(callee) = cheapest_expansion(graph, &abstracted)
                && let Ok(mut mixed) = prepare(checked, Some(callee))
            {
                let used = std::mem::take(&mut mixed.premises);
                if matches!(solve(mixed, &[]), Ok(None)) {
                    return (Postcondition::Satisfied, used.into_iter().collect());
                }
            }
            return (unsupported("candidate", issue), Vec::new());
        }
    };
    let result = match solve(prepared, &outputs) {
        Ok(None) => Postcondition::Satisfied,
        Ok(Some(mut model)) => {
            let alternate = model.inputs.split_off(params.len());
            let mut second = model.inputs.clone();
            for (slot, value) in varied.into_iter().zip(alternate) {
                second[slot] = value;
            }
            let [left, right]: [ReturnValue; 2] =
                model.outputs.try_into().expect("two requested outputs");
            let expected = |result: &ReturnValue| {
                if let Some((crate::model::Type::Record(record), field)) = observed {
                    ReturnValue::Record {
                        record,
                        fields: [(field, result.clone())].into(),
                    }
                } else {
                    result.clone()
                }
            };
            let target = [function];
            let examples = [
                (
                    function,
                    target.as_slice(),
                    model.inputs.as_slice(),
                    &expected(&left),
                ),
                (
                    function,
                    target.as_slice(),
                    second.as_slice(),
                    &expected(&right),
                ),
            ];
            if left != right && replay_examples(graph, &examples) {
                Postcondition::Violated {
                    inputs: model.inputs,
                    result: left,
                    comparison: Some(Box::new(ComparedRun {
                        inputs: second,
                        result: right,
                    })),
                }
            } else {
                Postcondition::Inconclusive {
                    reason: "native_witness_not_confirmed",
                }
            }
        }
        Err(reason) => Postcondition::Inconclusive { reason },
    };
    (result, Vec::new())
}

/// Try one smaller concrete body when expansion of the whole computation
/// exceeded the budget. The other proved boundaries still end traversal.
fn cheapest_expansion(graph: &Graph, abstracted: &BTreeSet<Id>) -> Option<Id> {
    let mut smallest = None;
    let mut limit = usize::MAX;
    for &function in abstracted {
        let mut pending = vec![function];
        let mut visited = BTreeSet::new();
        while let Some(id) = pending.pop() {
            if visited.insert(id) {
                if visited.len() >= limit {
                    break;
                }
                if id == function || !abstracted.contains(&id) {
                    graph.nodes[&id].executable_dependencies(|id| pending.push(id));
                }
            }
        }
        if visited.len() < limit {
            limit = visited.len();
            smallest = Some(function);
        }
    }
    smallest
}
