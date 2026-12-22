//! Resolve explicitly contract-defined values before checking their uses.
use super::{
    EffectIndex, MAX_GUARDED_WORK,
    paths::{Operation, direct_paths},
    policy::{ParameterOrder, ScopedPolicy, scopes},
    routing::{ChoiceFailure, Decision, policy_decision},
};
use crate::{
    check::{CheckedGraph, path_routing_permissions},
    diagnostic::{BooleanInput, Diagnostic, FileSelectionEvidence},
    kernel::Outcome,
    model::{FileEffect, FileEffectPolicy, Graph, Id, Node, PathPolicySource, Type},
};
use std::{
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    sync::Arc,
};

#[derive(Debug)]
struct PolicyPathError {
    code: &'static str,
    node: Option<Id>,
    message: String,
    selection: Option<FileSelectionEvidence>,
}

impl PolicyPathError {
    fn new(code: &'static str, node: impl Into<Option<Id>>, message: impl Into<String>) -> Self {
        Self {
            code,
            node: node.into(),
            message: message.into(),
            selection: None,
        }
    }

    fn diagnostic(&self) -> Diagnostic {
        let mut diagnostic = Diagnostic::new(self.code, self.node, &self.message);
        diagnostic.file_selection = self.selection.clone().map(Box::new);
        diagnostic
    }
}

pub(crate) fn bind(graph: &mut Graph, source: PathPolicySource) -> Outcome<usize> {
    let listed = match &source {
        PathPolicySource::Requirements { requirements } => requirements.as_slice(),
        PathPolicySource::Definition { definition } => {
            definition_requirements(graph, *definition).map_err(|issue| vec![issue.diagnostic()])?
        }
    };
    let requirements =
        distinct_requirements(listed, None).map_err(|issue| vec![issue.diagnostic()])?;
    path_routing_permissions(graph)?;
    let mut targets: Option<BTreeSet<Id>> = None;
    for &requirement in &requirements {
        let scopes = load_scopes(graph, requirement, requirement)
            .map_err(|issue| vec![issue.diagnostic()])?;
        match &mut targets {
            Some(targets) => targets.retain(|id| scopes.by_function.contains_key(id)),
            None => targets = Some(scopes.by_function.into_keys().collect()),
        }
    }
    let targets = targets.expect("a named policy list is nonempty");
    let index = EffectIndex::of(graph, false);
    let paths = direct_paths(&index.operations, |operation| {
        targets.contains(&operation.witness.function)
            && matches!(graph.nodes[&operation.path], Node::Hole { ty: Type::Path })
    });
    let count = paths.len();
    let source = match source {
        PathPolicySource::Requirements { .. } => PathPolicySource::Requirements {
            requirements: requirements.into_iter().collect(),
        },
        definition => definition,
    };
    let mut trial = graph.clone();
    for path in paths.into_keys() {
        trial.nodes.insert(path, Node::PolicyPath(source.clone()));
    }
    CheckedGraph::new(&trial)?;
    *graph = trial;
    Ok(count)
}

fn distinct_requirements(
    requirements: &[Id],
    site: Option<Id>,
) -> Result<BTreeSet<Id>, PolicyPathError> {
    let unique: BTreeSet<_> = requirements.iter().copied().collect();
    if unique.is_empty() || unique.len() != requirements.len() {
        return Err(PolicyPathError::new(
            "invalid_policy_path",
            site,
            "name one or more distinct file policies",
        ));
    }
    Ok(unique)
}

fn definition_requirements(graph: &Graph, definition: Id) -> Result<&[Id], PolicyPathError> {
    let Some(Node::PolicyPathDefinition { requirements }) = graph.nodes.get(&definition) else {
        return Err(PolicyPathError::new(
            "invalid_policy_path_definition",
            definition,
            "select a saved policy path definition",
        ));
    };
    Ok(requirements)
}

pub(crate) fn check_definition(
    graph: &Graph,
    id: Id,
    requirements: &[Id],
) -> Result<(), Diagnostic> {
    let unique =
        distinct_requirements(requirements, Some(id)).map_err(|error| error.diagnostic())?;
    if let Some(requirement) = unique
        .into_iter()
        .find(|&id| file_policy(graph, id).is_none())
    {
        return Err(Diagnostic::new(
            "invalid_policy_path_definition",
            id,
            format!("requirement {requirement} must declare an allowed_file_effects policy"),
        ));
    }
    Ok(())
}

#[derive(Debug, Default)]
pub(super) struct PolicyPaths {
    decisions: BTreeMap<Id, BoundPlan>,
    issue: Option<PolicyPathError>,
}

impl PolicyPaths {
    pub(super) fn diagnostic(&self) -> Option<Diagnostic> {
        self.issue.as_ref().map(PolicyPathError::diagnostic)
    }

    pub(super) fn decision<'a>(
        &'a self,
        graph: &'a Graph,
        id: Id,
    ) -> Option<(&'a Decision, &'a [Id])> {
        let binding = self.decisions.get(&id)?;
        Some((&binding.plan.decision, binding.parameters(graph)))
    }

    pub(super) fn resolve(graph: &Graph, operations: &[Operation], sites: Vec<Id>) -> Self {
        if sites.is_empty() {
            return Self::default();
        }
        let (result, reordered) = Self::resolve_paths(graph, operations, &sites, true);
        if reordered
            && result
                .issue
                .as_ref()
                .is_some_and(|issue| issue.code == "file_policy_work_limit")
        {
            // A different guard order can produce a larger tree. Preserve
            // graphs that fit the original signature-ordered proof budget.
            drop(result);
            Self::resolve_paths(graph, operations, &sites, false).0
        } else {
            result
        }
    }

    fn resolve_paths(
        graph: &Graph,
        operations: &[Operation],
        sites: &[Id],
        normalize_roles: bool,
    ) -> (Self, bool) {
        let mut result = Self::default();
        let active: BTreeSet<_> = sites.iter().copied().collect();
        let mut uses = direct_paths(operations, |operation| active.contains(&operation.path));
        let mut resolver = Resolver {
            graph,
            scopes: BTreeMap::new(),
            definitions: BTreeMap::new(),
            plans: BTreeMap::new(),
            templates: BTreeMap::new(),
            normalize_roles,
            reordered: false,
            remaining: MAX_GUARDED_WORK,
        };
        let mut remaining = MAX_GUARDED_WORK;
        for &site in sites {
            let Some(direct) = uses.remove(&site) else {
                result.issue = Some(PolicyPathError::new(
                    "invalid_policy_path",
                    site,
                    "use a policy path directly as the path of a file operation",
                ));
                break;
            };
            let Node::PolicyPath(source) = &graph.nodes[&site] else {
                unreachable!("a policy path site belongs to this immutable graph");
            };
            match resolver.decision(site, direct.witness.function, direct.effects, source) {
                Ok(binding) if binding.plan.cost <= remaining => {
                    remaining -= binding.plan.cost;
                    result.decisions.insert(site, binding);
                }
                Ok(_) => {
                    result.issue = Some(PolicyPathError::new(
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
        (result, resolver.reordered)
    }
}

#[derive(Clone, Eq, Ord, PartialEq, PartialOrd)]
struct PolicyKey {
    selection: PolicySelection,
    effects: BTreeSet<FileEffect>,
}

#[derive(Clone, Eq, Ord, PartialEq, PartialOrd)]
enum PolicySelection {
    Requirements(BTreeSet<Id>),
    Definition(Id),
}

type ParameterLayout = Vec<(Type, Option<Id>)>;

struct PolicyScopes<'a> {
    order: ParameterOrder,
    roles: BTreeSet<Id>,
    by_function: BTreeMap<Id, ScopedPolicy<'a>>,
}

impl<'a> PolicyScopes<'a> {
    fn new(graph: &Graph, targets: &[Id], policy: &'a FileEffectPolicy) -> Result<Self, String> {
        let order = ParameterOrder::for_policy(policy);
        let by_function = scopes(graph, targets, policy)?
            .into_iter()
            .map(|scope| (scope.function, scope))
            .collect();
        Ok(Self {
            order,
            roles: policy.roles().collect(),
            by_function,
        })
    }
}

#[derive(Clone, Debug)]
struct Plan {
    decision: Arc<Decision>,
    cost: usize,
}

#[derive(Clone, Debug)]
struct BoundPlan {
    function: Id,
    plan: Plan,
    ordered: Option<Arc<[Id]>>,
}

impl BoundPlan {
    fn parameters<'a>(&'a self, graph: &'a Graph) -> &'a [Id] {
        self.ordered
            .as_deref()
            .unwrap_or_else(|| function_parameters(graph, self.function))
    }
}

fn function_parameters(graph: &Graph, function: Id) -> &[Id] {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("file operations have a function owner");
    };
    params
}

struct Resolver<'a> {
    graph: &'a Graph,
    scopes: BTreeMap<Id, PolicyScopes<'a>>,
    definitions: BTreeMap<Id, BTreeSet<Id>>,
    plans: BTreeMap<(Id, PolicyKey), BoundPlan>,
    templates: BTreeMap<(ParameterLayout, PolicyKey), Plan>,
    remaining: usize,
    normalize_roles: bool,
    reordered: bool,
}

fn load_scopes(graph: &Graph, id: Id, site: Id) -> Result<PolicyScopes<'_>, PolicyPathError> {
    let (targets, policy) = file_policy(graph, id).ok_or_else(|| {
        PolicyPathError::new(
            "invalid_policy_path",
            site,
            format!("requirement {id} must declare an allowed_file_effects policy"),
        )
    })?;
    PolicyScopes::new(graph, targets, policy)
        .map_err(|message| PolicyPathError::new("invalid_file_effect_requirement", id, message))
}

fn file_policy(graph: &Graph, id: Id) -> Option<(&[Id], &FileEffectPolicy)> {
    let Node::Requirement {
        targets,
        allowed_file_effects: Some(policy),
        ..
    } = graph.nodes.get(&id)?
    else {
        return None;
    };
    Some((targets, policy))
}

impl Resolver<'_> {
    fn decision(
        &mut self,
        site: Id,
        function: Id,
        effects: Vec<FileEffect>,
        source: &PathPolicySource,
    ) -> Result<BoundPlan, PolicyPathError> {
        let selection = match source {
            PathPolicySource::Requirements { requirements } => {
                PolicySelection::Requirements(distinct_requirements(requirements, Some(site))?)
            }
            PathPolicySource::Definition { definition } => PolicySelection::Definition(*definition),
        };
        let key = PolicyKey {
            selection,
            effects: effects.into_iter().collect(),
        };
        let bound = (function, key.clone());
        if let Some(binding) = self.plans.get(&bound) {
            return Ok(binding.clone());
        }
        let requirements = match &key.selection {
            PolicySelection::Requirements(requirements) => requirements,
            PolicySelection::Definition(id) => match self.definitions.entry(*id) {
                Entry::Occupied(entry) => entry.into_mut(),
                Entry::Vacant(entry) => entry.insert(distinct_requirements(
                    definition_requirements(self.graph, *id)?,
                    Some(*id),
                )?),
            },
        };
        let mut order = ParameterOrder::Roles;
        let mut roles = BTreeSet::new();
        for &id in requirements {
            if let Entry::Vacant(entry) = self.scopes.entry(id) {
                entry.insert(load_scopes(self.graph, id, site)?);
            }
            let scope = &self.scopes[&id];
            order = order.max(scope.order);
            roles.extend(scope.roles.iter().copied());
            if !scope.by_function.contains_key(&function) {
                return Err(PolicyPathError::new(
                    "invalid_policy_path",
                    site,
                    format!("requirement {id} must apply to function {function}"),
                ));
            }
        }
        let params = function_parameters(self.graph, function);
        let mut ordered = None;
        let template = (order != ParameterOrder::Function).then(|| {
            let by_slot = params.iter().map(|&parameter| {
                let Node::Parameter { ty, role, .. } = self.graph.nodes[&parameter] else {
                    unreachable!("validated function parameters");
                };
                ((ty, role.filter(|id| roles.contains(id))), parameter)
            });
            let layout =
                if self.normalize_roles && order == ParameterOrder::Roles && !roles.is_empty() {
                    // Rules expressed by role give no meaning to the physical
                    // argument order. Sort the proof inputs independently of it.
                    let mut bindings: Vec<_> = by_slot.collect();
                    bindings.sort_by_key(|&(slot, _)| slot);
                    let (layout, parameters): (Vec<_>, Vec<_>) = bindings.into_iter().unzip();
                    ordered = (parameters != params).then(|| Arc::from(parameters));
                    layout
                } else {
                    by_slot.map(|(slot, _)| slot).collect()
                };
            (layout, key.clone())
        });
        self.reordered |= ordered.is_some();
        let selected_params = ordered.as_deref().unwrap_or(params);
        let effects: Vec<_> = key.effects.iter().copied().collect();
        let active = requirements
            .iter()
            .map(|&id| (id, &self.scopes[&id].by_function[&function]));
        let make_plan = || -> Result<Plan, PolicyPathError> {
            let (decision, cost) = policy_decision(
                self.graph,
                selected_params,
                &effects,
                active,
                &mut self.remaining,
            )
            .map_err(|failure| match failure {
                ChoiceFailure::NotUnique(example) => {
                    let mut diagnostic = PolicyPathError::new(
                        "policy_path_not_unique",
                        site,
                        "the named policies must determine one path for every Boolean input",
                    );
                    diagnostic.selection = example.map(|example| FileSelectionEvidence {
                        function,
                        effects: effects.clone(),
                        when: example
                            .when
                            .into_iter()
                            .map(|(slot, equals)| BooleanInput {
                                parameter: selected_params[slot],
                                equals,
                            })
                            .collect(),
                        paths: example
                            .paths
                            .map(|pair| pair.map(|slot| selected_params[slot])),
                    });
                    diagnostic
                }
                ChoiceFailure::WorkLimit => PolicyPathError::new(
                    "file_policy_work_limit",
                    site,
                    "proving policy paths would exceed the analysis work or depth limit",
                ),
            })?;
            Ok(Plan {
                decision: Arc::new(decision),
                cost,
            })
        };
        let plan = match template {
            Some(template) => match self.templates.entry(template) {
                Entry::Occupied(entry) => entry.get().clone(),
                Entry::Vacant(entry) => entry.insert(make_plan()?).clone(),
            },
            None => make_plan()?,
        };
        let binding = BoundPlan {
            function,
            ordered,
            plan,
        };
        self.plans.insert(bound, binding.clone());
        Ok(binding)
    }
}
