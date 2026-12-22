//! Resolve explicitly contract-defined values before checking their uses.
use super::{
    MAX_GUARDED_WORK,
    paths::Operation,
    policy::{ScopedPolicy, scopes},
    routing::{Decision, policy_decision},
};
use crate::{
    diagnostic::Diagnostic,
    model::{FileEffect, Graph, Id, Node},
};
use std::{
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    sync::Arc,
};

#[derive(Debug, Default)]
pub(super) struct PolicyPaths {
    decisions: BTreeMap<Id, Arc<Decision>>,
    pub(super) issue: Option<Diagnostic>,
}

impl PolicyPaths {
    pub(super) fn decision(&self, id: Id) -> Option<&Decision> {
        self.decisions.get(&id).map(Arc::as_ref)
    }

    pub(super) fn resolve(graph: &Graph, operations: &[Operation], sites: Vec<Id>) -> Self {
        let mut result = Self::default();
        if sites.is_empty() {
            return result;
        }
        let active: BTreeSet<_> = sites.iter().copied().collect();
        let mut uses = BTreeMap::<Id, (Id, BTreeSet<FileEffect>)>::new();
        for operation in operations {
            if !operation.entry_only && active.contains(&operation.path) {
                let (_, effects) = uses
                    .entry(operation.path)
                    .or_insert_with(|| (operation.witness.function, BTreeSet::new()));
                effects.insert(operation.kind);
            }
        }
        let mut resolver = Resolver {
            graph,
            scopes: BTreeMap::new(),
            plans: BTreeMap::new(),
        };
        let mut remaining = MAX_GUARDED_WORK;
        for site in sites {
            let Some((function, effects)) = uses.remove(&site) else {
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
            match resolver.decision(site, function, effects, requirements) {
                Ok(plan) if plan.cost <= remaining => {
                    remaining -= plan.cost;
                    result.decisions.insert(site, plan.decision);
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

type PolicyKey = (Id, BTreeSet<Id>, BTreeSet<FileEffect>);

#[derive(Clone)]
struct Plan {
    decision: Arc<Decision>,
    cost: usize,
}

struct Resolver<'a> {
    graph: &'a Graph,
    scopes: BTreeMap<Id, BTreeMap<Id, ScopedPolicy<'a>>>,
    plans: BTreeMap<PolicyKey, Plan>,
}

impl Resolver<'_> {
    fn decision(
        &mut self,
        site: Id,
        function: Id,
        effects: BTreeSet<FileEffect>,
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
        let key = (function, unique, effects);
        let slot = match self.plans.entry(key) {
            Entry::Occupied(slot) => return Ok(slot.get().clone()),
            Entry::Vacant(slot) => slot,
        };
        for &id in requirements {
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
                let resolved = scopes(self.graph, targets, policy).map_err(|message| {
                    Diagnostic::new("invalid_file_effect_requirement", id, message)
                })?;
                entry.insert(
                    resolved
                        .into_iter()
                        .map(|scope| (scope.function, scope))
                        .collect(),
                );
            }
            if !self.scopes[&id].contains_key(&function) {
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
        let effects: Vec<_> = slot.key().2.iter().copied().collect();
        let active = requirements
            .iter()
            .map(|&id| (id, &self.scopes[&id][&function]));
        let (decision, cost) = policy_decision(self.graph, params, &effects, active).ok_or_else(|| {
            Diagnostic::new("policy_path_not_unique", site,
                "the named policies must determine one path for every Boolean input within the analysis limit")
        })?;
        Ok(slot
            .insert(Plan {
                decision: Arc::new(decision),
                cost,
            })
            .clone())
    }
}
