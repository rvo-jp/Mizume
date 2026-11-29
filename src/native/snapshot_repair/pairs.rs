//! Exhaust the small set of interacting scalar restorations if no single one passes.
use super::{
    CheckCandidate, Repair, Selection, inconclusive_trial, keep_proven_solutions,
    scalar_restoration, verify_candidate,
};
use crate::{
    check::CheckedGraph,
    diagnostic::Diagnostic,
    kernel::Outcome,
    model::{Graph, Id},
};
use std::collections::BTreeSet;

pub(super) fn select(
    trial: &mut Graph,
    original: &Graph,
    reference: &Graph,
    candidates: &BTreeSet<Id>,
    single_trials: usize,
    check_candidate: Option<&mut CheckCandidate<'_>>,
) -> Outcome<Option<(Repair, Vec<Id>)>> {
    if !(2..=4).contains(&candidates.len())
        || single_trials != candidates.len()
        || candidates
            .iter()
            .any(|id| !scalar_restoration(&original.nodes[id]))
    {
        return Ok(None);
    }
    let candidates: Vec<_> = candidates.iter().copied().collect();
    let mut solutions = Vec::new();
    let mut pair_trials = 0;
    for (at, &first) in candidates.iter().enumerate() {
        for &second in &candidates[at + 1..] {
            let pair = [first, second];
            for id in pair {
                trial.nodes.insert(id, reference.nodes[&id].clone());
            }
            if let Ok(checked) = CheckedGraph::new(trial) {
                pair_trials += 1;
                let Some(report) = verify_candidate(checked, None)? else {
                    return Err(inconclusive_trial(first));
                };
                if let Ok(passed) = report.passed_requirements() {
                    solutions.push((pair, passed));
                }
            }
            for id in pair {
                trial.nodes.insert(id, original.nodes[&id].clone());
            }
        }
    }
    if solutions.len() > 1
        && let Some(check) = check_candidate
    {
        keep_proven_solutions(trial, original, reference, &mut solutions, check)?;
    }
    match solutions.len() {
        0 => Ok(None),
        1 => {
            let (pair, passed) = solutions.pop().expect("there is one passing pair");
            Ok(Some((
                Repair {
                    reference_revision: reference.revision,
                    selection: Selection::Multiple {
                        nodes: pair.to_vec(),
                    },
                    candidates: candidates.len(),
                    native_trials: single_trials + pair_trials,
                    pair_trials: Some(pair_trials),
                    coverage: None,
                    retained_example: None,
                    retained_examples: Vec::new(),
                },
                passed,
            )))
        }
        _ => Err(solutions
            .into_iter()
            .map(|(pair, _)| {
                let mut diagnostic = Diagnostic::new(
                    "ambiguous_repair_pair",
                    pair[0],
                    "this pair of restored expressions passes the saved checks",
                );
                diagnostic.repair_pair = Some(pair);
                diagnostic
            })
            .collect()),
    }
}
