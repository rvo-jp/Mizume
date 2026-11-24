//! Trial single expression changes against the current contracts. The reference file is read once.
use super::{Execution, verify};
use crate::{
    check::{CheckMode, analyze},
    kernel::{Outcome, failure},
    model::{Graph, Id, Node, Role, Substitution},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

const MAX_TRIALS: usize = 8;

#[derive(Serialize)]
pub(crate) struct Repair {
    reference_revision: u32,
    node: Id,
    candidates: usize,
    native_trials: usize,
}

// A validated graph has unique containment. Calls add a separate transitive edge.
// Substitution changes the body being run, including calls inside the replacement.
fn reachable(graph: &Graph, root: Id, substitute: Option<Substitution>) -> BTreeMap<Id, Id> {
    let mut owners = BTreeMap::new();
    let mut pending = vec![(root, root)];
    while let Some((id, owner)) = pending.pop() {
        let Entry::Vacant(slot) = owners.entry(id) else {
            continue;
        };
        slot.insert(owner);
        let node = &graph.nodes[&id];
        node.children(|child, _| pending.push((child, owner)));
        if let Node::Call { function, .. } = node {
            let target = substitute
                .filter(|s| s.function == *function)
                .map_or(*function, |s| s.replacement);
            pending.push((target, target));
        }
    }
    owners
}

fn children(node: &Node) -> Vec<Id> {
    let mut ids = Vec::new();
    node.children(|id, _| ids.push(id));
    ids
}

fn validate(graph: &Graph) -> Outcome<()> {
    let diagnostics = analyze(graph, CheckMode::Validate).diagnostics;
    if diagnostics.is_empty() {
        Ok(())
    } else {
        Err(diagnostics)
    }
}

pub(crate) fn repair(graph: &mut Graph, reference: &Graph) -> Outcome<(Repair, Vec<Id>)> {
    if reference.revision >= graph.revision || reference.next_id > graph.next_id {
        return Err(failure(
            "invalid_repair_reference",
            None,
            "supply an earlier snapshot of this project",
        ));
    }
    validate(graph)?;
    validate(reference)?;
    let current = verify(graph)?;
    let mut roots = BTreeMap::new();
    for check in current.function_checks.iter().filter(|c| !c.passed) {
        let id = check.requirement;
        let historical = reference.nodes.get(&id) == graph.nodes.get(&id);
        *roots
            .entry((check.result.function, check.result.substitute))
            .or_default() |= historical;
    }
    if roots.is_empty() {
        return Err(failure(
            "no_failing_function_example",
            None,
            "expected a failing saved function example",
        ));
    }
    if !roots.values().any(|historical| *historical) {
        return Err(failure(
            "no_matching_regression_example",
            None,
            "at least one failing example must be unchanged from the passing reference",
        ));
    }
    verify(reference)?.passed_requirements()?;

    let mut candidates: BTreeSet<_> = graph
        .nodes
        .iter()
        .filter_map(|(&id, node)| {
            let old = reference.nodes.get(&id)?;
            (node.role() == Role::Expression
                && !matches!(node, Node::Hole { .. })
                && old != node
                && std::mem::discriminant(old) == std::mem::discriminant(node)
                && children(old) == children(node))
            .then_some(id)
        })
        .collect();
    for ((root, substitute), historical) in roots {
        if candidates.is_empty() {
            break;
        }
        let now = reachable(graph, root, substitute);
        let old = historical.then(|| reachable(reference, root, substitute));
        candidates.retain(|id| {
            now.get(id).is_some_and(|owner| {
                old.as_ref()
                    .is_none_or(|prior| prior.get(id) == Some(owner))
            })
        });
    }
    if candidates.len() > MAX_TRIALS {
        return Err(failure(
            "repair_search_limit",
            None,
            format!(
                "{} eligible expressions exceed the limit of {MAX_TRIALS}",
                candidates.len()
            ),
        ));
    }

    let mut trial = graph.clone();
    let mut solutions = Vec::new();
    let mut native_trials = 0;
    for &id in &candidates {
        trial.nodes.insert(id, reference.nodes[&id].clone());
        if validate(&trial).is_ok() {
            native_trials += 1;
            let report = verify(&trial)?;
            if let Ok(passed) = report.passed_requirements() {
                solutions.push((id, passed));
            } else if report
                .function_checks
                .iter()
                .any(|c| !matches!(c.result.execution, Execution::Exited { .. }))
                || report
                    .runs
                    .iter()
                    .any(|r| !matches!(r.execution, Execution::Exited { .. }))
                || report
                    .execution
                    .is_some_and(|e| !matches!(e, Execution::Exited { .. }))
            {
                return Err(failure(
                    "inconclusive_repair_trial",
                    id,
                    "candidate verification did not exit normally",
                ));
            }
        }
        trial.nodes.insert(id, graph.nodes[&id].clone());
    }
    if solutions.len() > 1 {
        return Err(solutions
            .into_iter()
            .flat_map(|(id, _)| {
                failure(
                    "ambiguous_snapshot_repair",
                    id,
                    "restoring this expression passes the saved checks",
                )
            })
            .collect());
    }
    let Some((id, passed)) = solutions.pop() else {
        return Err(failure(
            "no_snapshot_repair",
            None,
            format!(
                "no single restoration among {} eligible expressions passed",
                candidates.len()
            ),
        ));
    };
    graph.nodes.insert(id, reference.nodes[&id].clone());
    Ok((
        Repair {
            reference_revision: reference.revision,
            node: id,
            candidates: candidates.len(),
            native_trials,
        },
        passed,
    ))
}
