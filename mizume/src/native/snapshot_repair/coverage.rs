//! Prune single edits that could not have affected a failed return example.
use super::{Verification, returns, scalar_restoration};
use crate::{
    diagnostic::Execution,
    model::{BYTE_LIMIT, Graph, Id, Input, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

const MAX_CASES: usize = 8;
pub(super) const MAX_PROBES: usize = u64::BITS as usize;

#[derive(Serialize)]
pub(super) struct Coverage {
    cases: usize,
    excluded: usize,
}

pub(super) struct Trace {
    probes: BTreeMap<Id, u64>,
    observed: BTreeMap<Id, u64>,
}

impl Trace {
    pub(super) fn filter(
        &self,
        candidates: &mut BTreeSet<Id>,
        examples: &[returns::Check],
    ) -> usize {
        let Some(reached) = examples
            .iter()
            .filter_map(|check| self.observed.get(&check.requirement))
            .copied()
            .reduce(|left, right| left & right)
        else {
            return 0;
        };
        // A same-shape scalar edit cannot change a case that never evaluated it.
        // Keep the intersection for single edits. A pair can change reachability.
        let before = candidates.len();
        candidates.retain(|id| self.probes[id] & reached != 0);
        before - candidates.len()
    }

    pub(super) fn receipt(&self, excluded: usize) -> Option<Coverage> {
        (excluded != 0).then_some(Coverage {
            cases: self.observed.len(),
            excluded,
        })
    }
}

pub(super) fn prune(
    graph: &Graph,
    report: &Verification<'_>,
    candidates: &mut BTreeSet<Id>,
) -> Option<Coverage> {
    let trace = measure(graph, &report.function_checks, candidates)?;
    let excluded = trace.filter(candidates, &report.function_checks);
    trace.receipt(excluded)
}

pub(super) fn measure<'a>(
    graph: &Graph,
    examples: impl IntoIterator<Item = &'a returns::Check>,
    candidates: &BTreeSet<Id>,
) -> Option<Trace> {
    if candidates.len() > MAX_PROBES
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
    let mut available_bytes = BYTE_LIMIT;
    for check in examples
        .into_iter()
        .filter(|check| !check.passed)
        .take(MAX_CASES)
    {
        // Only exact return observations can establish trace equivalence. An
        // output report records only the first difference.
        if !matches!(check.result.execution, Execution::Exited { code: 0 })
            || !check.result.outputs.is_empty()
        {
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
        if let crate::model::ReturnValue::Record { record, fields } = expected
            && graph.record_fields(*record)?.len() != fields.len()
        {
            return None;
        }
        let bytes = inputs.iter().fold(0usize, |total, input| match input {
            Input::Bytes(bytes) => total.saturating_add(bytes.len()),
            Input::Output { output } => total.saturating_add(output.initial.len()),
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
                expected,
            ),
            check.result.actual.as_ref()?,
        ));
    }
    if groups.is_empty() {
        return None;
    }
    let mut observed_masks = BTreeMap::new();
    for (substitute, group) in groups {
        let samples: Vec<_> = group.iter().map(|(example, _)| *example).collect();
        let observed = returns::run_with_coverage(graph, substitute, &samples, &probes).ok()?;
        if observed.len() != group.len() {
            return None;
        }
        for (check, ((id, _, _, _), original)) in observed.into_iter().zip(group) {
            if check.requirement != id || check.result.actual.as_ref() != Some(original) {
                return None;
            }
            observed_masks.insert(id, check.coverage?);
        }
    }
    Some(Trace {
        probes,
        observed: observed_masks,
    })
}
