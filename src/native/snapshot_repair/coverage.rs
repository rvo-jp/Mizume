//! Prune single edits that could not have affected a failed return example.
use super::{Verification, returns, scalar_restoration};
use crate::{
    diagnostic::Execution,
    model::{BYTE_LIMIT, Graph, Id, Input, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

const MAX_CASES: usize = 8;

#[derive(Serialize)]
pub(super) struct Coverage {
    cases: usize,
    excluded: usize,
}

pub(super) fn prune(
    graph: &Graph,
    report: &Verification<'_>,
    candidates: &mut BTreeSet<Id>,
) -> Option<Coverage> {
    let before = candidates.len();
    if before > u64::BITS as usize
        || candidates
            .iter()
            .any(|id| !scalar_restoration(&graph.nodes[id]))
    {
        return None;
    }
    let probes: BTreeMap<_, _> = candidates
        .iter()
        .enumerate()
        .map(|(bit, id)| (*id, 1_u64 << bit))
        .collect();
    let mut groups = BTreeMap::new();
    let mut cases = 0;
    let mut available_bytes = BYTE_LIMIT;
    for check in report
        .function_checks
        .iter()
        .filter(|check| !check.passed)
        .take(MAX_CASES)
    {
        if !matches!(check.result.execution, Execution::Exited { code: 0 }) {
            return None;
        }
        let Node::Requirement {
            targets,
            inputs,
            expected_result: Some(expected),
            ..
        } = &graph.nodes[&check.requirement]
        else {
            return None;
        };
        let bytes = inputs.iter().fold(0usize, |total, input| match input {
            Input::Bytes(bytes) => total.saturating_add(bytes.len()),
            _ => total,
        });
        if bytes > available_bytes {
            continue;
        }
        available_bytes -= bytes;
        let group: &mut Vec<_> = groups.entry(check.result.substitute).or_default();
        group.push((
            (
                check.requirement,
                targets.as_slice(),
                inputs.as_slice(),
                *expected,
            ),
            check.result.actual?,
        ));
        cases += 1;
    }
    if cases == 0 {
        return None;
    }
    let mut reached = u64::MAX;
    for (substitute, group) in groups {
        let samples: Vec<_> = group.iter().map(|(example, _)| *example).collect();
        let observed = returns::run_with_coverage(graph, substitute, &samples, &probes).ok()?;
        if observed.len() != group.len() {
            return None;
        }
        for (check, ((id, _, _, _), original)) in observed.into_iter().zip(group) {
            if check.requirement != id || check.result.actual != Some(original) {
                return None;
            }
            reached &= check.coverage?;
        }
    }
    // A same-shape scalar edit cannot change a case that never evaluated it.
    // Keep the intersection for single edits. A pair can change reachability.
    candidates.retain(|id| probes[id] & reached != 0);
    let excluded = before - candidates.len();
    (excluded != 0).then_some(Coverage { cases, excluded })
}
