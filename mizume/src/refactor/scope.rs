//! Repair stale calls using retained forwarding contracts.
use super::delegation;
use crate::{
    call_policy::ScopeIndex,
    check::{delegation_wrapper, forwarding, validate},
    diagnostic::Diagnostic,
    kernel::{Failure, Outcome, failure},
    model::{Delegation, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(crate) struct ScopeRepair {
    requirement: Id,
    #[serde(flatten)]
    changes: ScopeChanges,
}

#[derive(Serialize)]
struct ScopeChanges {
    updated_calls: usize,
    forwarding_requirements: BTreeSet<Id>,
}

#[derive(Serialize)]
pub(super) struct ScopeReplay {
    requirements: BTreeSet<Id>,
    #[serde(flatten)]
    changes: ScopeChanges,
}

pub(crate) fn enforce(graph: &mut Graph, base: &Graph, requirement: Id) -> Outcome<ScopeRepair> {
    let mut candidate = graph.clone();
    let Some(Node::Requirement {
        retained: true,
        forbid_calls,
        ..
    }) = candidate.nodes.get_mut(&requirement)
    else {
        return Err(scope_required(requirement));
    };
    let Some(scope) = forbid_calls.take() else {
        return Err(scope_required(requirement));
    };
    // Temporarily permit the stale calls while checking every other constraint.
    validate(&candidate)?;
    let Node::Requirement { forbid_calls, .. } = candidate.nodes.get_mut(&requirement).unwrap()
    else {
        unreachable!()
    };
    *forbid_calls = Some(scope);

    let plan = plan(
        &candidate,
        BTreeSet::from([requirement]),
        |_, policy, target| {
            matches!(base.nodes.get(&policy), Some(node @ Node::Requirement { targets, .. })
            if Some(node) == candidate.nodes.get(&policy)
                && targets.iter().any(|&wrapper| delegation_wrapper(base, wrapper) == target))
        },
    )?;
    let changes = plan.apply(&mut candidate)?.changes;
    validate(&candidate)?;
    *graph = candidate;
    Ok(ScopeRepair {
        requirement,
        changes,
    })
}

pub(super) fn verified_forwarding(graph: &Graph, policy: Id, wrapper: Id) -> bool {
    matches!(graph.nodes.get(&policy), Some(Node::Requirement { targets, delegation: Some(spec), .. })
        if targets.iter().any(|&target| delegation_wrapper(graph, target) == wrapper)
            && forwarding::satisfies(graph, wrapper, spec))
}

fn scope_required(requirement: Id) -> Failure {
    failure(
        "expected_retained_call_scope",
        requirement,
        "select a retained requirement restricting direct calls",
    )
}

pub(super) fn is_violation(issue: &Diagnostic) -> bool {
    matches!(issue.code, "forbidden_call" | "forbidden_call_site")
}

pub(super) fn plan_violations(
    graph: &Graph,
    mut diagnostics: Failure,
    approved: impl Fn(Id, Id, Id) -> bool,
) -> Outcome<ScopePlan> {
    let mut requirements = BTreeSet::new();
    for issue in &diagnostics {
        match (issue.code, issue.node) {
            ("forbidden_call", Some(id))
                if matches!(
                    graph.nodes.get(&id),
                    Some(Node::Requirement { retained: true, .. })
                ) =>
            {
                requirements.insert(id);
            }
            ("forbidden_call_site", _) => {}
            _ => return Err(diagnostics),
        }
    }
    if requirements.is_empty() {
        return Err(diagnostics);
    }
    plan(graph, requirements, approved).map_err(|blocking| {
        diagnostics.splice(1..1, blocking);
        diagnostics
    })
}

pub(super) struct ScopePlan {
    requirements: BTreeSet<Id>,
    rewrites: BTreeMap<Id, Id>,
}

impl ScopePlan {
    pub(super) fn apply(self, graph: &mut Graph) -> Outcome<ScopeReplay> {
        let mut forwarding_requirements = BTreeSet::new();
        let updated_calls = self.rewrites.len();
        for (call, policy) in self.rewrites {
            let Node::Requirement {
                delegation: Some(spec),
                ..
            } = &graph.nodes[&policy]
            else {
                unreachable!("plan names a retained forwarding contract");
            };
            let spec = spec.clone();
            let Node::Call { args, .. } = &graph.nodes[&call] else {
                unreachable!("plan names an existing call");
            };
            let replacement = delegation::forward_arguments(graph, args.clone(), &spec)?;
            graph.nodes.insert(call, replacement);
            forwarding_requirements.insert(policy);
        }
        Ok(ScopeReplay {
            requirements: self.requirements,
            changes: ScopeChanges {
                updated_calls,
                forwarding_requirements,
            },
        })
    }
}

fn plan(
    graph: &Graph,
    requirements: BTreeSet<Id>,
    approved: impl Fn(Id, Id, Id) -> bool,
) -> Outcome<ScopePlan> {
    let required_nodes = requirements.iter().map(|id| &graph.nodes[id]);
    let Some(index) = ScopeIndex::for_requirements(graph, required_nodes) else {
        return Ok(ScopePlan {
            requirements,
            rewrites: BTreeMap::new(),
        });
    };
    let memberships = graph.function_memberships();
    let mut violations = BTreeMap::<Id, (Id, Vec<Id>)>::new();
    for &requirement in &requirements {
        let Node::Requirement {
            forbid_calls: Some(scope),
            targets,
            ..
        } = &graph.nodes[&requirement]
        else {
            unreachable!("the selected requirements restrict calls");
        };
        for site in index.scoped_sites(&memberships, targets, scope) {
            if !site.excepted {
                violations
                    .entry(site.call)
                    .or_insert_with(|| (site.target, Vec::new()))
                    .1
                    .push(requirement);
            }
        }
    }
    let needed = violations.values().map(|(target, _)| *target).collect();
    let contracts = forwarding_contracts(graph, &needed);
    let mut checked = BTreeMap::new();
    let mut rewrites = BTreeMap::new();
    for (call, (target, scopes)) in violations {
        let policy = contracts.get(&target).into_iter().flatten().find(|&&id| {
            scopes.iter().any(|&scope| {
                *checked
                    .entry((scope, id, target))
                    .or_insert_with(|| approved(scope, id, target))
            })
        });
        let Some(&policy) = policy else {
            return Err(failure(
                "no_equivalent_scope_repair",
                call,
                format!("function {target} needs an approved, implemented forwarding contract"),
            ));
        };
        rewrites.insert(call, policy);
    }
    Ok(ScopePlan {
        requirements,
        rewrites,
    })
}

fn forwarding_contracts(graph: &Graph, targets: &BTreeSet<Id>) -> BTreeMap<Id, Vec<Id>> {
    let mut rules = BTreeMap::<_, Vec<_>>::new();
    for (&id, node) in &graph.nodes {
        let Node::Requirement {
            retained: true,
            delegation: Some(spec),
            targets: wrappers,
            ..
        } = node
        else {
            continue;
        };
        // These contracts can omit or reorder evaluation of original arguments.
        if matches!(
            spec,
            Delegation::Dispatch { .. } | Delegation::BytePipeline { .. }
        ) {
            continue;
        }
        for &wrapper in wrappers {
            let wrapper = delegation_wrapper(graph, wrapper);
            if targets.contains(&wrapper) && forwarding::satisfies(graph, wrapper, spec) {
                rules.entry(wrapper).or_default().push(id);
            }
        }
    }
    rules
}
