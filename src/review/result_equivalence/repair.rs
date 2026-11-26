//! Recover a previously approved field association, preserving the current value expressions.
use super::{Selection, baseline, check};
use crate::{
    check::validate,
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    native::equivalence::{Equivalence, byte_update},
};
use serde::Serialize;
use serde_json::json;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

#[derive(Serialize)]
pub(crate) struct Repair {
    requirement: Id,
    reference_commit: String,
    repaired_functions: usize,
    repaired_records: usize,
}

pub(crate) fn restore_fields(
    path: &Path,
    graph: &mut Graph,
    requirement: Id,
    reference_commit: &str,
) -> Outcome<Repair> {
    validate(graph)?;
    let Some(
        contract @ Node::Requirement {
            preserve_result_from: Some(_),
            retained: true,
            ..
        },
    ) = graph.nodes.get(&requirement)
    else {
        return Err(failure(
            "expected_result_equivalence",
            requirement,
            "select a retained result equivalence requirement",
        ));
    };
    let reference = baseline(path, reference_commit, graph).map_err(|reason| {
        failure(
            "invalid_result_repair_reference",
            requirement,
            format!("select an exact, approved Git commit: {reason}"),
        )
    })?;
    if graph.tracked_ids.is_none()
        || reference.historical().tracked_ids.is_none()
        || reference.graph.nodes.get(&requirement) != Some(contract)
    {
        return Err(failure(
            "invalid_result_repair_reference",
            requirement,
            "select a tracked snapshot from the same lineage with the same retained condition",
        ));
    }

    let failures: Vec<_> = check(path, graph, Selection::Requirement(requirement), None)
        .into_iter()
        .filter(|check| !matches!(check.result, Equivalence::Equivalent))
        .collect();
    if failures.is_empty() {
        return Err(failure(
            "no_result_regression",
            requirement,
            "the selected result condition already passes",
        ));
    }

    if let Some(blocked) = failures
        .iter()
        .find(|failure| !matches!(failure.result, Equivalence::Different { .. }))
    {
        return Err(vec![
            blocked
                .diagnostic()
                .expect("unresolved proof has a diagnostic"),
        ]);
    }

    let mut replacements = BTreeMap::new();
    for failure in &failures {
        let function = failure
            .function
            .expect("confirmed difference has a function");
        let mut alternatives = candidates(graph, &reference.graph, function).into_iter();
        match (alternatives.next(), alternatives.next()) {
            (Some((id, node)), None) => {
                replacements.insert(id, node);
            }
            (Some((first, _)), Some((second, _))) => {
                return Err(unresolved(failure, &[first, second]));
            }
            // Another protected function may be its callee. Full verification of the
            // proposed revision decides whether the local restorations cover every failure.
            (None, _) => {}
        }
    }
    if replacements.is_empty() {
        return Err(unresolved(&failures[0], &[]));
    }
    let receipt = Repair {
        requirement,
        reference_commit: reference_commit.to_ascii_lowercase(),
        repaired_functions: failures.len(),
        repaired_records: replacements.len(),
    };

    let mut trial = graph.clone();
    trial.nodes.extend(replacements);
    validate(&trial)?;
    *graph = trial;
    Ok(receipt)
}

fn unresolved(failure: &super::Check, candidates: &[Id]) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new(
        "no_unique_result_repair",
        failure.function,
        "the failing function needs one confirmed prior record association at the same call",
    );
    diagnostic.result_equivalence = Some(Box::new(json!({
        "check":failure, "candidate_records":candidates
    })));
    vec![diagnostic]
}

/// Follow stable call positions in both snapshots. Ordinary calls can restore a
/// direct record argument, and byte updates can restore their direct result.
fn candidates(graph: &Graph, reference: &Graph, function: Id) -> BTreeMap<Id, Node> {
    let previous: BTreeSet<_> = local_calls(reference, function).into_iter().collect();
    let mut repairs = BTreeMap::new();
    for call in local_calls(graph, function) {
        if !previous.contains(&call) {
            continue;
        }
        let Node::Call { function, args } = &graph.nodes[&call] else {
            unreachable!("local calls are call nodes");
        };
        let Node::Call {
            function: old_function,
            args: old_args,
        } = &reference.nodes[&call]
        else {
            unreachable!("previous calls are call nodes");
        };
        if function != old_function {
            continue;
        }
        for (&id, &old) in args.iter().zip(old_args) {
            if id == old
                && let Some(repaired) = association(&graph.nodes[&id], &reference.nodes[&id])
            {
                repairs.insert(id, repaired);
            }
        }
    }
    if let Some((id, repaired)) = byte_update_result(graph, reference, function) {
        repairs.insert(id, repaired);
    }
    repairs
}

fn byte_update_result(graph: &Graph, reference: &Graph, function: Id) -> Option<(Id, Node)> {
    let current = byte_update(graph, function)?;
    let previous = byte_update(reference, function)?;
    if current.call != previous.call || current.step != previous.step {
        return None;
    }
    let Node::Function { result, .. } = graph.nodes.get(&current.step)? else {
        return None;
    };
    let Node::Function {
        result: approved, ..
    } = reference.nodes.get(&previous.step)?
    else {
        return None;
    };
    if result != approved {
        return None;
    }
    association(graph.nodes.get(result)?, reference.nodes.get(approved)?)
        .map(|repaired| (*result, repaired))
}

fn local_calls(graph: &Graph, function: Id) -> Vec<Id> {
    let mut calls = Vec::new();
    let mut pending = vec![function];
    while let Some(id) = pending.pop() {
        let Some(node) = graph.nodes.get(&id) else {
            continue;
        };
        if matches!(node, Node::Call { .. }) {
            calls.push(id);
        }
        node.children(|child, _| pending.push(child));
    }
    calls
}

fn association(current: &Node, previous: &Node) -> Option<Node> {
    let (
        Node::RecordValue { record, fields },
        Node::RecordValue {
            record: old_record,
            fields: old_fields,
        },
    ) = (current, previous)
    else {
        return None;
    };
    if record != old_record || fields.len() != old_fields.len() {
        return None;
    }
    let old: BTreeMap<_, _> = old_fields
        .iter()
        .map(|field| (field.value, field.field))
        .collect();
    let mut repaired = fields.clone();
    for field in &mut repaired {
        field.field = *old.get(&field.value)?;
    }
    (repaired != *fields).then_some(Node::RecordValue {
        record: *record,
        fields: repaired,
    })
}
