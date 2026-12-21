use crate::{
    diagnostic::{Diagnostic, PolicyEvidence},
    kernel::{Outcome, failure},
    model::{CallScope, Graph, Id, Literal, Membership, Node},
};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};

pub(crate) const MAX_EXCEPTIONS: usize = 32;
const MAX_EXAMPLES: usize = 8;

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct CallerException {
    caller: Id,
    value: Literal,
}

/// Resolve stored restrictions in one traversal, even when they name different targets.
pub(crate) struct ScopeIndex {
    sites: BTreeMap<Id, BTreeMap<Id, Id>>,
}

pub(crate) struct ScopedSite {
    pub(crate) call: Id,
    pub(crate) caller: Id,
    pub(crate) target: Id,
    pub(crate) excepted: bool,
}

impl ScopeIndex {
    pub(crate) fn for_requirements<'a>(
        graph: &Graph,
        requirements: impl Iterator<Item = &'a Node>,
    ) -> Option<Self> {
        let targets: BTreeSet<_> = requirements
            .filter_map(|node| match node {
                Node::Requirement {
                    forbid_calls: Some(_),
                    targets,
                    ..
                } => Some(targets.as_slice()),
                _ => None,
            })
            .flatten()
            .copied()
            .collect();
        (!targets.is_empty()).then(|| Self {
            sites: graph.call_sites_matching(|target| targets.contains(&target)),
        })
    }

    pub(crate) fn check_current(
        graph: &Graph,
        memberships: &BTreeMap<Id, Membership>,
        diagnostics: &mut Vec<Diagnostic>,
    ) {
        let Some(index) = Self::for_requirements(graph, graph.nodes.values()) else {
            return;
        };
        for (&id, node) in &graph.nodes {
            let Node::Requirement {
                forbid_calls: Some(scope),
                targets,
                ..
            } = node
            else {
                continue;
            };
            diagnostics.extend(index.check(graph, memberships, id, targets, scope, false));
        }
    }

    pub(crate) fn scoped_sites<'a>(
        &'a self,
        memberships: &'a BTreeMap<Id, Membership>,
        targets: &'a [Id],
        scope: &CallScope,
    ) -> impl Iterator<Item = ScopedSite> + 'a {
        let modules: BTreeSet<_> = scope.modules.iter().copied().collect();
        let exceptions: BTreeSet<_> = scope.except_callers.iter().copied().collect();
        targets
            .iter()
            .copied()
            .flat_map(move |target| {
                self.sites
                    .get(&target)
                    .into_iter()
                    .flatten()
                    .map(move |(&call, &caller)| (target, call, caller))
            })
            .filter_map(move |(target, call, caller)| {
                memberships
                    .get(&caller)
                    .filter(|owner| modules.contains(&owner.module))
                    .map(|_| ScopedSite {
                        call,
                        caller,
                        target,
                        excepted: exceptions.contains(&caller),
                    })
            })
    }

    pub(crate) fn check(
        &self,
        graph: &Graph,
        memberships: &BTreeMap<Id, Membership>,
        requirement: Id,
        targets: &[Id],
        scope: &CallScope,
        historical: bool,
    ) -> Vec<Diagnostic> {
        let modules: BTreeSet<_> = scope.modules.iter().copied().collect();
        let exceptions: BTreeSet<_> = scope.except_callers.iter().copied().collect();
        let targets_unique: BTreeSet<_> = targets.iter().copied().collect();
        let in_scope = |caller| {
            memberships
                .get(&caller)
                .is_some_and(|owner| modules.contains(&owner.module))
        };
        if targets.is_empty()
            || targets_unique.len() != targets.len()
            || !targets
                .iter()
                .all(|id| matches!(graph.nodes.get(id), Some(Node::Function { .. })))
            || modules.is_empty()
            || modules.len() != scope.modules.len()
            || !modules
                .iter()
                .all(|id| matches!(graph.nodes.get(id), Some(Node::Module { .. })))
            || exceptions.len() != scope.except_callers.len()
            || !historical && !exceptions.iter().copied().all(in_scope)
        {
            return failure(
                "invalid_call_scope",
                requirement,
                "name distinct functions, existing caller modules and distinct exceptions within those modules",
            );
        }
        let mut checked_calls = 0;
        let mut failed_calls = 0;
        let mut examples = Vec::new();
        for ScopedSite {
            call,
            caller,
            target,
            excepted,
        } in self.scoped_sites(memberships, targets, scope)
        {
            checked_calls += 1;
            if excepted {
                continue;
            }
            failed_calls += 1;
            if examples.len() < MAX_EXAMPLES {
                let mut issue = Diagnostic::new(
                    "forbidden_call_site",
                    call,
                    format!("call to {target} violates requirement {requirement}"),
                );
                issue.call_policy = Some(PolicyEvidence::Site { call, caller });
                examples.push(issue);
            }
        }
        if failed_calls > 0 {
            let mut issue = Diagnostic::new(
                "forbidden_call",
                requirement,
                "the call scope forbids these direct calls",
            );
            issue.call_policy = Some(PolicyEvidence::Counts {
                checked_calls,
                failed_calls,
            });
            examples.insert(0, issue);
        }
        examples
    }
}

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct CallPolicy {
    function: Id,
    argument: usize,
    value: Literal,
    #[serde(default)]
    #[schemars(length(max = MAX_EXCEPTIONS))]
    exceptions: Vec<CallerException>,
}

impl CallPolicy {
    pub(crate) fn check(&self, base: &Graph, candidate: &Graph) -> Outcome<usize> {
        let Some(Node::Function { params, .. }) = candidate.nodes.get(&self.function) else {
            return Err(failure(
                "expected_function",
                self.function,
                "select a function",
            ));
        };
        let Some(param) = params.get(self.argument) else {
            return Err(failure(
                "missing_argument",
                self.function,
                "select an argument by its zero-based position",
            ));
        };
        let Node::Parameter { ty, .. } = candidate.nodes[param] else {
            unreachable!()
        };
        if self.value.ty() != ty || self.exceptions.iter().any(|e| e.value.ty() != ty) {
            return Err(failure(
                "policy_type_mismatch",
                *param,
                "use a literal matching the parameter type",
            ));
        }
        if self.exceptions.len() > MAX_EXCEPTIONS {
            return Err(failure(
                "too_many_exceptions",
                self.function,
                format!("provide up to {MAX_EXCEPTIONS} caller exceptions"),
            ));
        }

        let previous = base.call_sites(self.function);
        if previous.is_empty() {
            return Err(failure(
                "no_prior_calls",
                self.function,
                "the base revision must contain calls to this function",
            ));
        }
        let current = candidate.call_sites(self.function);
        if previous != current {
            let changed = previous
                .iter()
                .find(|(id, caller)| current.get(id) != Some(caller))
                .map(|(id, _)| *id)
                .or_else(|| {
                    current
                        .keys()
                        .find(|id| !previous.contains_key(id))
                        .copied()
                });
            return Err(failure(
                "call_sites_changed",
                changed,
                "the set of call IDs and their enclosing functions must be preserved",
            ));
        }

        let callers: BTreeSet<_> = current.values().copied().collect();
        let mut overrides = BTreeMap::new();
        for entry in &self.exceptions {
            if !callers.contains(&entry.caller) {
                return Err(failure(
                    "missing_caller",
                    entry.caller,
                    "the exception must name an existing caller",
                ));
            }
            if overrides.insert(entry.caller, entry.value).is_some() {
                return Err(failure(
                    "duplicate_caller",
                    entry.caller,
                    "specify one value per caller",
                ));
            }
        }
        let mut failed = 0;
        let mut examples = Vec::new();
        for (&call, caller) in &current {
            let Node::Call { args, .. } = &candidate.nodes[&call] else {
                unreachable!()
            };
            let argument = args[self.argument];
            let value = overrides.get(caller).unwrap_or(&self.value);
            let reason = match value.matches(&candidate.nodes[&argument]) {
                Some(true) => continue,
                Some(false) => "call_literal_mismatch",
                None => "call_literal_unknown",
            };
            failed += 1;
            if examples.len() < MAX_EXAMPLES {
                let mut example = Diagnostic::new(
                    reason,
                    argument,
                    "the argument must be the requested literal",
                );
                example.call_policy = Some(PolicyEvidence::Site {
                    call,
                    caller: *caller,
                });
                examples.push(example);
            }
        }
        if failed > 0 {
            let mut diagnostics = failure(
                "call_policy_failed",
                self.function,
                format!(
                    "{failed} of {} call sites failed the literal policy",
                    current.len()
                ),
            );
            diagnostics[0].call_policy = Some(PolicyEvidence::Counts {
                checked_calls: current.len(),
                failed_calls: failed,
            });
            diagnostics.extend(examples);
            return Err(diagnostics);
        }
        Ok(current.len())
    }
}
