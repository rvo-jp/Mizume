use super::{EffectIndex, FilePolicyResult, PermissionSet, assess_file_policy, scoped_permissions};
use crate::{
    check::{CheckedGraph, path_routing_permissions},
    diagnostic::{Diagnostic, FileRoutingCandidate, FileRoutingEvidence},
    kernel::{Outcome, failure},
    model::{FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, Type},
};
use serde::Serialize;
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
};

#[derive(Serialize)]
pub(crate) struct Routing {
    requirement: Id,
    routed_file_operations: usize,
    #[serde(skip_serializing_if = "is_zero")]
    routed_call_arguments: usize,
}

fn is_zero(count: &usize) -> bool {
    *count == 0
}

pub(crate) fn enforce(graph: &mut Graph, requirement: Id) -> Outcome<Routing> {
    let Some(Node::Requirement {
        allowed_file_effects: Some(FileEffectPolicy::Always(allowed)),
        targets,
        ..
    }) = graph.nodes.get(&requirement)
    else {
        return Err(expected_policy(requirement));
    };
    let publication = path_routing_permissions(graph)?;
    let mut permissions: BTreeMap<_, _> = scoped_permissions(graph, targets, allowed)
        .map_err(|message| failure("invalid_file_effect_requirement", requirement, message))?
        .into_iter()
        .map(|(function, selected)| (function, FileRoles::new(selected)))
        .collect();
    for (&id, node) in &graph.nodes {
        if id != requirement
            && let Node::Requirement {
                targets,
                allowed_file_effects: Some(FileEffectPolicy::Always(allowed)),
                ..
            } = node
        {
            for (function, allowed) in scoped_permissions(graph, targets, allowed)
                .expect("file policy scope was validated")
            {
                if let Some(roles) = permissions.get_mut(&function) {
                    roles.other.push(allowed);
                }
            }
        }
    }
    if let Some((entry, allowed)) = publication
        && let Some(roles) = permissions.get_mut(&entry)
    {
        roles.other.push(Cow::Owned(allowed));
    }
    let mut trial = graph.clone();
    let routed = route_operations(&mut trial, &permissions)?;
    let call_arguments = route_calls(&mut trial, &permissions)?;
    CheckedGraph::new(&trial)?;
    let index = EffectIndex::of(&trial, true);
    // A requirement can cover many functions. Check the rules used for each
    // selected function even if another target reported the first pending use.
    for (function, roles) in permissions {
        for allowed in roles.rules() {
            if let FilePolicyResult::Unknown { witness, .. } =
                assess_file_policy(index, function, allowed)
            {
                return Err(failure(
                    "file_policy_pending",
                    witness.operation,
                    "an applicable file policy still has an unresolved path, Hole, or external call",
                ));
            }
        }
    }
    *graph = trial;
    Ok(Routing {
        requirement,
        routed_file_operations: routed,
        routed_call_arguments: call_arguments,
    })
}

struct PathSite {
    function: Id,
    path: Id,
    witness: Id,
}

enum BlockedPath {
    EvaluationRequired,
    Conflicting,
    Ambiguous {
        effects: Vec<FileEffect>,
        shown: Vec<Id>,
        candidate_count: usize,
    },
}

impl PathSite {
    fn apply(&self, graph: &mut Graph, destination: Result<Id, BlockedPath>) -> Outcome<()> {
        match destination {
            Ok(binding) => {
                *graph
                    .nodes
                    .get_mut(&self.path)
                    .expect("a validated path expression") = Node::Read { binding };
                Ok(())
            }
            Err(BlockedPath::EvaluationRequired) => Err(failure(
                "file_path_evaluation_required",
                self.path,
                "routing this path would remove the evaluation of an expression",
            )),
            Err(BlockedPath::Conflicting) => Err(failure(
                "conflicting_file_destination",
                self.path,
                "no path argument satisfies every applicable rule for this value",
            )),
            Err(BlockedPath::Ambiguous {
                effects,
                shown,
                candidate_count,
            }) => {
                let mut diagnostic = Diagnostic::new(
                    "ambiguous_file_destination",
                    self.witness,
                    "the file policy permits multiple arguments for this operation",
                );
                let candidates = shown
                    .into_iter()
                    .map(|parameter| {
                        let Node::Parameter { name, .. } = &graph.nodes[&parameter] else {
                            unreachable!("a validated function parameter");
                        };
                        FileRoutingCandidate {
                            parameter,
                            name: name.clone(),
                        }
                    })
                    .collect();
                diagnostic.file_routing = Some(Box::new(FileRoutingEvidence {
                    function: self.function,
                    path: self.path,
                    effects,
                    candidate_count,
                    candidates,
                }));
                Err(vec![diagnostic])
            }
        }
    }
}

struct FileRoles<'a> {
    selected: PermissionSet<'a>,
    other: Vec<PermissionSet<'a>>,
}

impl<'a> FileRoles<'a> {
    fn new(selected: PermissionSet<'a>) -> Self {
        Self {
            selected,
            other: Vec::new(),
        }
    }

    fn rules(&self) -> impl Iterator<Item = &BTreeSet<FilePermission>> {
        std::iter::once(self.selected.as_ref()).chain(self.other.iter().map(PermissionSet::as_ref))
    }

    fn constrains(&self, effect: FileEffect) -> bool {
        self.rules()
            .any(|rule| !rule.contains(&FilePermission::Any(effect)))
    }

    fn permits(&self, effect: FileEffect, parameter: Id) -> bool {
        self.rules().all(|rule| permits(rule, effect, parameter))
    }
}

fn permits(allowed: &BTreeSet<FilePermission>, effect: FileEffect, parameter: Id) -> bool {
    allowed.contains(&FilePermission::Any(effect))
        || allowed.contains(&FilePermission::Parameter { effect, parameter })
}

fn route_operations(
    graph: &mut Graph,
    permissions: &BTreeMap<Id, FileRoles<'_>>,
) -> Outcome<usize> {
    let index = EffectIndex::shared(graph, true);
    let paths = index
        .paths()
        .expect("the index was built with path origins");
    let mut sites = BTreeMap::<Id, (PathSite, Vec<FileEffect>)>::new();
    for operation in index
        .operations
        .iter()
        .filter(|operation| !operation.entry_only)
    {
        let function = operation.witness.function;
        if !permissions.contains_key(&function) {
            continue;
        }
        let path = operation.path;
        let (_, effects) = sites.entry(path).or_insert_with(|| {
            (
                PathSite {
                    function,
                    path,
                    witness: operation.witness.operation,
                },
                Vec::new(),
            )
        });
        if !effects.contains(&operation.kind) {
            effects.push(operation.kind);
        }
    }
    let mut count = 0;
    for (site, effects) in sites.into_values() {
        let allowed = &permissions[&site.function];
        if let Some(destination) =
            destination(graph, allowed, &site, &effects, paths.origins(site.path))
        {
            site.apply(graph, destination)?;
            count += 1;
        }
    }
    Ok(count)
}

fn destination(
    graph: &Graph,
    roles: &FileRoles<'_>,
    site: &PathSite,
    effects: &[FileEffect],
    origins: impl Iterator<Item = Option<Id>>,
) -> Option<Result<Id, BlockedPath>> {
    let PathSite { function, path, .. } = *site;
    if !effects.iter().any(|&effect| roles.constrains(effect)) {
        return None;
    }
    if !matches!(graph.nodes[&path], Node::Hole { ty: Type::Path }) {
        let mut disallowed = false;
        for origin in origins {
            let Some(parameter) = origin else {
                return None;
            };
            disallowed |= !effects
                .iter()
                .all(|&effect| permits(&roles.selected, effect, parameter));
        }
        if !disallowed {
            return None;
        }
    }
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a file effect has a function owner");
    };
    let mut approved = params.iter().copied().filter(|&parameter| {
        effects
            .iter()
            .all(|&effect| roles.permits(effect, parameter))
    });
    if let Some(binding) = approved.next() {
        if !matches!(
            graph.nodes[&path],
            Node::Read { .. } | Node::Hole { ty: Type::Path }
        ) {
            return Some(Err(BlockedPath::EvaluationRequired));
        }
        if let Some(another) = approved.next() {
            let shown: Vec<_> = [binding, another]
                .into_iter()
                .chain(approved.by_ref())
                .take(8)
                .collect();
            return Some(Err(BlockedPath::Ambiguous {
                effects: effects.to_vec(),
                candidate_count: shown.len() + approved.count(),
                shown,
            }));
        }
        return Some(Ok(binding));
    }
    if roles.rules().all(|rule| {
        effects.iter().all(|&effect| {
            params
                .iter()
                .any(|&parameter| permits(rule, effect, parameter))
        })
    }) {
        return Some(Err(BlockedPath::Conflicting));
    }
    None
}

fn route_calls(graph: &mut Graph, permissions: &BTreeMap<Id, FileRoles<'_>>) -> Outcome<usize> {
    let mut count = 0;
    loop {
        let index = EffectIndex::shared(graph, true);
        let routes = call_routes(graph, &index, permissions);
        let affected = index.caller_closure(routes.iter().map(|route| route.site.function));
        let before = count;
        // Implementation-derived roles need a stable callee. Declared
        // roles hold under any completion that passes the final policy
        // checks, so changes through them can proceed together.
        for route in routes {
            if route.by_policy || !affected.contains(&route.callee) {
                route.site.apply(graph, route.destination)?;
                count += 1;
            }
        }
        if before == count {
            return Ok(count);
        }
    }
}

struct CallRoute {
    site: PathSite,
    callee: Id,
    by_policy: bool,
    destination: Result<Id, BlockedPath>,
}

fn call_routes(
    graph: &Graph,
    index: &EffectIndex,
    permissions: &BTreeMap<Id, FileRoles<'_>>,
) -> Vec<CallRoute> {
    let paths = index
        .paths()
        .expect("the index was built with path origins");
    let mut routes = Vec::new();
    for (&callee, calls) in &index.callers {
        if index.entry_path_checks.contains_key(&callee)
            || !calls
                .iter()
                .any(|(caller, _)| permissions.contains_key(caller))
        {
            continue;
        }
        let Node::Function {
            params, returns, ..
        } = &graph.nodes[&callee]
        else {
            unreachable!("incoming edges have a function target");
        };
        let effects = index.report(callee);
        if *returns == Type::Path || effects.external_call.is_some() {
            continue;
        }
        let resolved = effects.pending.is_none()
            && !FileEffect::ALL
                .iter()
                .any(|&effect| paths.has_use(callee, effect, None));
        let declared = permissions
            .get(&callee)
            .and_then(|allowed| declared_roles(index, callee, params, allowed));
        if !resolved && declared.is_none() {
            continue;
        }
        // Path cannot be compared or passed to a native C import.
        // The path can only be observed at these file operations.
        for (position, &parameter) in params.iter().enumerate() {
            let actual: Vec<_> = FileEffect::ALL
                .into_iter()
                .filter(|&effect| resolved && paths.has_use(callee, effect, Some(parameter)))
                .collect();
            let promised = declared
                .as_ref()
                .map(|roles| roles.get(&parameter).map(Vec::as_slice).unwrap_or_default());
            for &(caller, call) in calls {
                let Some(allowed) = permissions.get(&caller) else {
                    continue;
                };
                let Node::Call { args, .. } = &graph.nodes[&call] else {
                    unreachable!("incoming edges identify calls");
                };
                let argument = args[position];
                let (kinds, by_policy) = match graph.nodes[&argument] {
                    Node::Hole { ty: Type::Path } => match promised {
                        Some(kinds) => (kinds, true),
                        None => (actual.as_slice(), false),
                    },
                    Node::Read { .. } if actual.len() == 1 => (actual.as_slice(), false),
                    _ => continue,
                };
                if kinds.is_empty() {
                    continue;
                }
                let site = PathSite {
                    function: caller,
                    path: argument,
                    witness: call,
                };
                if let Some(destination) =
                    destination(graph, allowed, &site, kinds, paths.origins(argument))
                {
                    routes.push(CallRoute {
                        site,
                        callee,
                        by_policy,
                        destination,
                    });
                }
            }
        }
    }
    routes
}

fn declared_roles(
    index: &EffectIndex,
    function: Id,
    params: &[Id],
    allowed: &FileRoles<'_>,
) -> Option<BTreeMap<Id, Vec<FileEffect>>> {
    let mut roles = BTreeMap::<_, Vec<_>>::new();
    for effect in FileEffect::ALL
        .into_iter()
        .filter(|&effect| index.effect(function, effect).is_some())
    {
        if !allowed.constrains(effect) {
            return None;
        }
        let mut bindings = params
            .iter()
            .copied()
            .filter(|&parameter| allowed.permits(effect, parameter));
        let binding = bindings.next()?;
        if bindings.next().is_some() {
            return None;
        }
        roles.entry(binding).or_default().push(effect);
    }
    Some(roles)
}

fn expected_policy(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_file_policy",
        requirement,
        "select a requirement with unconditional allowed_file_effects",
    )
}
