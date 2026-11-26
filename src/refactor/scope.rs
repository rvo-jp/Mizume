//! Repair stale calls using a retained forwarding contract and its current implementation.
use super::delegation;
use crate::{
    call_policy::ScopeIndex,
    check::{delegation_wrapper, forwarding, validate},
    kernel::{Outcome, failure},
    model::{Delegation, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(crate) struct ScopeRepair {
    requirement: Id,
    updated_calls: usize,
    forwarding_requirements: BTreeSet<Id>,
}

pub(crate) fn enforce(graph: &mut Graph, base: &Graph, requirement: Id) -> Outcome<ScopeRepair> {
    let mut candidate = graph.clone();
    let Some(Node::Requirement {
        retained: true,
        forbid_calls,
        targets,
        ..
    }) = candidate.nodes.get_mut(&requirement)
    else {
        return Err(scope_required(requirement));
    };
    let Some(scope) = forbid_calls.take() else {
        return Err(scope_required(requirement));
    };
    let targets = targets.clone();
    // A private copy permits the stale calls while checking every other constraint and type.
    validate(&candidate)?;
    let Node::Requirement { forbid_calls, .. } = candidate.nodes.get_mut(&requirement).unwrap()
    else {
        unreachable!()
    };
    *forbid_calls = Some(scope.clone());
    let memberships = candidate.function_memberships();
    let index =
        ScopeIndex::for_requirements(&candidate, std::iter::once(&candidate.nodes[&requirement]))
            .expect("a validated requirement has targets");
    let repairs: Vec<_> = index
        .scoped_sites(&memberships, &targets, &scope)
        .filter(|site| !site.excepted)
        .collect();
    let needed: BTreeSet<_> = repairs.iter().map(|site| site.target).collect();
    let contracts = forwarding_contracts(base, &candidate, &needed);
    let mut forwarding_requirements = BTreeSet::new();
    for site in &repairs {
        let Some(&(policy, spec)) = contracts.get(&site.target) else {
            return Err(failure(
                "no_equivalent_scope_repair",
                site.call,
                format!(
                    "function {} needs a retained, implemented forwarding contract from the committed revision",
                    site.target
                ),
            ));
        };
        let Node::Call { args, .. } = &candidate.nodes[&site.call] else {
            unreachable!()
        };
        let args = args.clone();
        let replacement = delegation::forward_arguments(&mut candidate, args, spec)?;
        candidate.nodes.insert(site.call, replacement);
        forwarding_requirements.insert(policy);
    }
    validate(&candidate)?;
    *graph = candidate;
    Ok(ScopeRepair {
        requirement,
        updated_calls: repairs.len(),
        forwarding_requirements,
    })
}

fn scope_required(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_retained_call_scope",
        requirement,
        "select a retained requirement restricting direct calls",
    )
}

fn forwarding_contracts<'a>(
    base: &'a Graph,
    current: &Graph,
    targets: &BTreeSet<Id>,
) -> BTreeMap<Id, (Id, &'a Delegation)> {
    let mut rules = BTreeMap::new();
    for (&id, node) in &base.nodes {
        let Node::Requirement {
            retained: true,
            delegation: Some(spec),
            targets: wrappers,
            ..
        } = node
        else {
            continue;
        };
        // Branches and byte pipelines can omit or reorder arguments. Rewriting
        // a call would first need to evaluate all its original arguments in order.
        if matches!(
            spec,
            Delegation::Dispatch { .. } | Delegation::BytePipeline { .. }
        ) || current.nodes.get(&id) != Some(node)
        {
            continue;
        }
        for &wrapper in wrappers {
            let wrapper = delegation_wrapper(base, wrapper);
            if targets.contains(&wrapper) && forwarding::satisfies(current, wrapper, spec) {
                rules.entry(wrapper).or_insert((id, spec));
            }
        }
    }
    rules
}
