//! Reconcile retained call constraints against one private candidate.
use super::{parameter_flow, scope};
use crate::{
    check::{parameter_flow::RelayBindings, validate_transition},
    kernel::{Failure, Outcome},
    model::{Graph, Id},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Default, Serialize)]
pub(crate) struct CallRepairs {
    #[serde(skip_serializing_if = "Option::is_none")]
    call_scope_replay: Option<scope::ScopeReplay>,
    #[serde(skip_serializing_if = "Option::is_none")]
    parameter_flow_replay: Option<parameter_flow::Repair>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    parameter_flow_replays: Vec<parameter_flow::Repair>,
}

pub(crate) fn enforce(graph: &mut Graph, base: &Graph) -> Outcome<CallRepairs> {
    let Err(diagnostics) = validate_transition(base, graph) else {
        return Ok(CallRepairs::default());
    };
    let (candidate, repairs) = reconcile(
        graph,
        base,
        diagnostics,
        |restriction, policy, wrapper| {
            base.nodes.get(&restriction) == graph.nodes.get(&restriction)
                && base.nodes.get(&policy) == graph.nodes.get(&policy)
                && scope::verified_forwarding(base, policy, wrapper)
        },
        |requirements, has_holes| {
            parameter_flow::known_from_base(graph, base, requirements, has_holes)
        },
    )?;
    *graph = candidate;
    Ok(repairs)
}

pub(super) fn reconcile(
    graph: &Graph,
    transition_from: &Graph,
    mut diagnostics: Failure,
    approved_forwarding: impl Fn(Id, Id, Id) -> bool,
    approved_relays: impl FnOnce(BTreeSet<Id>, bool) -> Outcome<BTreeMap<Id, RelayBindings>>,
) -> Outcome<(Graph, CallRepairs)> {
    let mut candidate = graph.clone();
    let mut receipt = CallRepairs::default();
    let mut scope_progress = scope::ScopeProgress::default();
    while diagnostics.iter().any(scope::is_violation) {
        if diagnostics
            .iter()
            .any(|issue| !scope::is_violation(issue) && issue.parameter_flow_requirement.is_none())
        {
            return Err(diagnostics);
        }
        let violations = diagnostics
            .into_iter()
            .filter(scope::is_violation)
            .collect();
        let plan = scope::plan_violations(&candidate, violations, &approved_forwarding)?;
        scope_progress.apply(plan, &mut candidate)?;
        // Retargeting changes which paths a parameter flow governs. Use the
        // rewritten call graph and recheck contracts before selecting carriers.
        diagnostics = validate_transition(transition_from, &candidate)
            .err()
            .unwrap_or_default();
    }
    receipt.call_scope_replay = scope_progress.finish();

    if !diagnostics.is_empty() {
        let Some(requirements) = parameter_flow::violated_requirements(&diagnostics) else {
            return Err(diagnostics);
        };
        let has_holes = parameter_flow::has_holes(&candidate);
        let replay = approved_relays(requirements, has_holes).and_then(|known| {
            parameter_flow::repair_flows(&candidate, transition_from, &known, has_holes)
        });
        let (updated, mut reports) = replay.map_err(|reason| {
            diagnostics.extend(reason);
            diagnostics
        })?;
        candidate = updated;
        if reports.len() == 1 {
            receipt.parameter_flow_replay = reports.pop();
        } else {
            receipt.parameter_flow_replays = reports;
        }
    }
    Ok((candidate, receipt))
}
