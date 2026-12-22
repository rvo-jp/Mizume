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
    let mut progress = ScopeProgress::default();
    progress.apply(plan, &mut candidate)?;
    let changes = progress.finish().expect("planned one scope").changes;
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

#[derive(Default)]
pub(super) struct ScopeProgress {
    requirements: BTreeSet<Id>,
    forwarding_requirements: BTreeSet<Id>,
    updated_calls: BTreeSet<Id>,
    routes: BTreeMap<Id, CallRoute>,
}

#[derive(Clone)]
struct CallRoute {
    original: Id,
    wrappers: BTreeSet<Id>,
}

impl ScopeProgress {
    pub(super) fn apply(&mut self, plan: ScopePlan, graph: &mut Graph) -> Outcome<()> {
        self.requirements.extend(plan.requirements);
        for (call, policy) in plan.rewrites {
            let Node::Requirement {
                delegation: Some(spec),
                ..
            } = &graph.nodes[&policy]
            else {
                unreachable!("plan names a retained forwarding contract");
            };
            let spec = spec.clone();
            let Node::Call { function, args } = &graph.nodes[&call] else {
                unreachable!("plan names an existing call");
            };
            let invocation = graph.invocation(*function, args).ok_or_else(|| {
                failure(
                    "invalid_call_bindings",
                    call,
                    "repair the call bindings before migration",
                )
            })?;
            if !invocation.is_in_formal_order() {
                return Err(failure(
                    "call_evaluation_order",
                    call,
                    "migrating this call would change operand evaluation order",
                ));
            }
            let args = invocation.arguments.into_owned();
            let route = self.routes.entry(call).or_insert_with(|| CallRoute {
                original: call,
                wrappers: BTreeSet::new(),
            });
            if !route.wrappers.insert(*function) {
                return Err(failure(
                    "cyclic_scope_repair",
                    route.original,
                    format!("automatic migration reaches function {function} again"),
                ));
            }
            let first_generated = graph.next_id;
            let replacement = delegation::forward_arguments(graph, args, &spec)?;
            graph.nodes.insert(call, replacement);
            self.forwarding_requirements.insert(policy);
            self.updated_calls.insert(call);
            // Projection can place a new call underneath the original node.
            // Its migration still belongs to the same chain.
            let route = route.clone();
            for generated in (first_generated..graph.next_id).map(Id) {
                if matches!(graph.nodes.get(&generated), Some(Node::Call { .. })) {
                    self.routes.insert(generated, route.clone());
                }
            }
        }
        Ok(())
    }

    pub(super) fn finish(self) -> Option<ScopeReplay> {
        (!self.requirements.is_empty()).then_some(ScopeReplay {
            requirements: self.requirements,
            changes: ScopeChanges {
                updated_calls: self.updated_calls.len(),
                forwarding_requirements: self.forwarding_requirements,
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
            scopes.iter().all(|&scope| {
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
