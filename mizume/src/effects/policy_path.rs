//! Resolve explicitly contract-defined values before checking their uses.
use super::{
    MAX_GUARDED_WORK,
    paths::{Operation, direct_paths},
    policy::{ScopedPolicy, scopes},
    routing::{ChoiceFailure, Decision, policy_decision},
};
use crate::{
    diagnostic::Diagnostic,
    model::{
        BooleanCondition, FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, Type,
    },
};
use std::{
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    sync::Arc,
};

#[derive(Debug, Default)]
pub(super) struct PolicyPaths {
    decisions: BTreeMap<Id, (Id, Arc<Decision>)>,
    pub(super) issue: Option<Diagnostic>,
}

impl PolicyPaths {
    pub(super) fn decision<'a>(
        &'a self,
        graph: &'a Graph,
        id: Id,
    ) -> Option<(&'a Decision, &'a [Id])> {
        let (function, decision) = self.decisions.get(&id)?;
        let Node::Function { params, .. } = &graph.nodes[function] else {
            unreachable!("a resolved policy path has a function owner");
        };
        Some((decision, params))
    }

    pub(super) fn resolve(graph: &Graph, operations: &[Operation], sites: Vec<Id>) -> Self {
        let mut result = Self::default();
        if sites.is_empty() {
            return result;
        }
        let active: BTreeSet<_> = sites.iter().copied().collect();
        let mut uses = direct_paths(operations, |operation| active.contains(&operation.path));
        let mut resolver = Resolver {
            graph,
            scopes: BTreeMap::new(),
            plans: BTreeMap::new(),
            remaining: MAX_GUARDED_WORK,
        };
        let mut remaining = MAX_GUARDED_WORK;
        for site in sites {
            let Some(direct) = uses.remove(&site) else {
                result.issue = Some(Diagnostic::new(
                    "invalid_policy_path",
                    site,
                    "use a policy path directly as the path of a file operation",
                ));
                break;
            };
            let Node::PolicyPath { requirements } = &graph.nodes[&site] else {
                unreachable!("a policy path site belongs to this immutable graph");
            };
            match resolver.decision(site, direct.witness.function, direct.effects, requirements) {
                Ok(plan) if plan.cost <= remaining => {
                    remaining -= plan.cost;
                    result
                        .decisions
                        .insert(site, (direct.witness.function, plan.decision));
                }
                Ok(_) => {
                    result.issue = Some(Diagnostic::new(
                        "file_policy_work_limit",
                        site,
                        "resolving policy paths would exceed the graph's selection work budget",
                    ));
                    break;
                }
                Err(diagnostic) => {
                    result.issue = Some(diagnostic);
                    break;
                }
            }
        }
        result
    }
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
struct PolicyKey {
    params: ParameterLayout,
    requirements: BTreeSet<Id>,
    effects: BTreeSet<FileEffect>,
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
enum ParameterLayout {
    Function(Id),
    ByPosition(Vec<Type>),
}

struct PolicyScopes<'a> {
    positional: bool,
    by_function: BTreeMap<Id, ScopedPolicy<'a>>,
}

impl<'a> PolicyScopes<'a> {
    fn new(graph: &Graph, targets: &[Id], policy: &'a FileEffectPolicy) -> Result<Self, String> {
        let positional = !matches!(policy, FileEffectPolicy::Conditional(rule)
            if matches!(rule.when, BooleanCondition::Parameter { .. }))
            && !policy
                .permissions()
                .iter()
                .any(|permission| matches!(permission, FilePermission::Parameter { .. }));
        let by_function = scopes(graph, targets, policy)?
            .into_iter()
            .map(|scope| (scope.function, scope))
            .collect();
        Ok(Self {
            positional,
            by_function,
        })
    }
}

#[derive(Clone)]
struct Plan {
    decision: Arc<Decision>,
    cost: usize,
}

struct Resolver<'a> {
    graph: &'a Graph,
    scopes: BTreeMap<Id, PolicyScopes<'a>>,
    plans: BTreeMap<PolicyKey, Plan>,
    remaining: usize,
}

impl Resolver<'_> {
    fn decision(
        &mut self,
        site: Id,
        function: Id,
        effects: Vec<FileEffect>,
        requirements: &[Id],
    ) -> Result<Plan, Diagnostic> {
        let unique: BTreeSet<_> = requirements.iter().copied().collect();
        if unique.is_empty() || unique.len() != requirements.len() {
            return Err(Diagnostic::new(
                "invalid_policy_path",
                site,
                "name one or more distinct file policies",
            ));
        }
        let mut positional = true;
        for &id in &unique {
            if let Entry::Vacant(entry) = self.scopes.entry(id) {
                let Some(Node::Requirement {
                    targets,
                    allowed_file_effects: Some(policy),
                    ..
                }) = self.graph.nodes.get(&id)
                else {
                    return Err(Diagnostic::new(
                        "invalid_policy_path",
                        site,
                        format!("requirement {id} must declare an allowed_file_effects policy"),
                    ));
                };
                let resolved =
                    PolicyScopes::new(self.graph, targets, policy).map_err(|message| {
                        Diagnostic::new("invalid_file_effect_requirement", id, message)
                    })?;
                entry.insert(resolved);
            }
            let scope = &self.scopes[&id];
            positional &= scope.positional;
            if !scope.by_function.contains_key(&function) {
                return Err(Diagnostic::new(
                    "invalid_policy_path",
                    site,
                    format!("requirement {id} must apply to function {function}"),
                ));
            }
        }
        let Node::Function { params, .. } = &self.graph.nodes[&function] else {
            unreachable!("file operations have a function owner");
        };
        // A positional policy refers to the same argument slots in each
        // covered function with this signature. Its proof is reusable.
        let params_key = if positional {
            ParameterLayout::ByPosition(
                params
                    .iter()
                    .map(|parameter| {
                        let Node::Parameter { ty, .. } = self.graph.nodes[parameter] else {
                            unreachable!("validated function parameters");
                        };
                        ty
                    })
                    .collect(),
            )
        } else {
            ParameterLayout::Function(function)
        };
        let key = PolicyKey {
            params: params_key,
            requirements: unique,
            effects: effects.into_iter().collect(),
        };
        let slot = match self.plans.entry(key) {
            Entry::Occupied(slot) => return Ok(slot.get().clone()),
            Entry::Vacant(slot) => slot,
        };
        let effects: Vec<_> = slot.key().effects.iter().copied().collect();
        let active = slot
            .key()
            .requirements
            .iter()
            .map(|&id| (id, &self.scopes[&id].by_function[&function]));
        let (decision, cost) =
            policy_decision(self.graph, params, &effects, active, &mut self.remaining).map_err(
                |failure| match failure {
                    ChoiceFailure::NotUnique => Diagnostic::new(
                        "policy_path_not_unique",
                        site,
                        "the named policies must determine one path for every Boolean input",
                    ),
                    ChoiceFailure::WorkLimit => Diagnostic::new(
                        "file_policy_work_limit",
                        site,
                        "proving policy paths would exceed the analysis work or depth limit",
                    ),
                },
            )?;
        Ok(slot
            .insert(Plan {
                decision: Arc::new(decision),
                cost,
            })
            .clone())
    }
}
