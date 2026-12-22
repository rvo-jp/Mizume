use super::{EffectIndex, PermissionSet, scoped_permissions};
use crate::{
    check::{CheckedGraph, validate},
    diagnostic::{Diagnostic, PendingCondition},
    kernel::{Outcome, failure},
    model::{FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, Type},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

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
    // Only path checks can be settled by the planned edits. Type and
    // structure errors still stop the analysis before it reads the graph.
    if let Err(issues) = validate(graph)
        && !issues.iter().all(is_path_check)
    {
        return Err(issues);
    }
    let permissions: BTreeMap<_, _> = scoped_permissions(graph, targets, allowed)
        .map_err(|message| failure("invalid_file_effect_requirement", requirement, message))?
        .into_iter()
        .collect();
    let mut trial = graph.clone();
    let routed = route_operations(&mut trial, &permissions)?;
    let call_arguments = route_calls(&mut trial, &permissions)?;
    drop(permissions);
    let checked = CheckedGraph::new(&trial)?;
    if let Some(pending) = checked
        .analysis()
        .pending_file_effects
        .iter()
        .find(|item| item.requirement == requirement)
    {
        return Err(failure(
            "file_policy_pending",
            pending.witness.operation,
            "the file policy still has an unresolved path, Hole, or external call",
        ));
    }
    *graph = trial;
    Ok(Routing {
        requirement,
        routed_file_operations: routed,
        routed_call_arguments: call_arguments,
    })
}

fn is_path_check(issue: &Diagnostic) -> bool {
    issue
        .file_effect
        .as_ref()
        .is_some_and(|effect| effect.parameter.is_some())
        || matches!(
            issue.pending_condition,
            Some(PendingCondition::FileEffect {
                effect: Some(FileEffect::Write),
                ..
            })
        )
}

struct PathSite {
    function: Id,
    path: Id,
    witness: Id,
}

fn route_operations(
    graph: &mut Graph,
    permissions: &BTreeMap<Id, PermissionSet<'_>>,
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
    for (path, (site, effects)) in sites {
        let allowed = &permissions[&site.function];
        if let Some(binding) = destination(graph, allowed, site, &effects, paths.origins(path))? {
            retarget(graph, path, binding)?;
            count += 1;
        }
    }
    Ok(count)
}

fn destination(
    graph: &Graph,
    allowed: &BTreeSet<FilePermission>,
    site: PathSite,
    effects: &[FileEffect],
    origins: impl Iterator<Item = Option<Id>>,
) -> Outcome<Option<Id>> {
    let PathSite {
        function,
        path,
        witness,
    } = site;
    let unscoped = |effect| allowed.contains(&FilePermission::Any(effect));
    let permits = |effect, parameter| {
        unscoped(effect) || allowed.contains(&FilePermission::Parameter { effect, parameter })
    };
    if effects.iter().copied().all(unscoped) {
        return Ok(None);
    }
    if !matches!(graph.nodes[&path], Node::Hole { ty: Type::Path }) {
        let mut disallowed = false;
        for origin in origins {
            let Some(parameter) = origin else {
                return Ok(None);
            };
            disallowed |= !effects.iter().all(|&effect| permits(effect, parameter));
        }
        if !disallowed {
            return Ok(None);
        }
    }
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a file effect has a function owner");
    };
    let mut approved = params
        .iter()
        .copied()
        .filter(|&parameter| effects.iter().all(|&effect| permits(effect, parameter)));
    let choice = approved.next();
    if approved.next().is_some() {
        return Err(failure(
            "ambiguous_file_destination",
            witness,
            "the file policy permits multiple arguments for this operation",
        ));
    }
    if choice.is_none()
        && effects.len() > 1
        && effects
            .iter()
            .all(|&effect| params.iter().any(|&parameter| permits(effect, parameter)))
    {
        return Err(failure(
            "conflicting_file_destination",
            path,
            "no path argument is permitted for every file effect using this value",
        ));
    }
    Ok(choice)
}

fn retarget(graph: &mut Graph, path: Id, destination: Id) -> Outcome<()> {
    let node = graph
        .nodes
        .get_mut(&path)
        .expect("a validated path expression");
    if !matches!(node, Node::Read { .. } | Node::Hole { ty: Type::Path }) {
        return Err(failure(
            "file_path_evaluation_required",
            path,
            "routing this path would remove the evaluation of an expression",
        ));
    }
    *node = Node::Read {
        binding: destination,
    };
    Ok(())
}

fn route_calls(graph: &mut Graph, permissions: &BTreeMap<Id, PermissionSet<'_>>) -> Outcome<usize> {
    let mut count = 0;
    loop {
        let index = EffectIndex::shared(graph, true);
        let routes = call_routes(graph, &index, permissions);
        let affected = index.caller_closure(routes.iter().map(|route| route.caller));
        let before = count;
        // A callee that reaches a proposed edit may acquire different path
        // uses. Route calls from stable summaries first and recheck the rest
        // against the new graph. Cyclic proposals cannot justify each other.
        for route in routes {
            if !affected.contains(&route.callee) {
                retarget(graph, route.argument, route.destination?)?;
                count += 1;
            }
        }
        if before == count {
            return Ok(count);
        }
    }
}

struct CallRoute {
    caller: Id,
    callee: Id,
    argument: Id,
    destination: Outcome<Id>,
}

fn call_routes(
    graph: &Graph,
    index: &EffectIndex,
    permissions: &BTreeMap<Id, PermissionSet<'_>>,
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
        if *returns == Type::Path
            || effects.pending.is_some()
            || effects.external_call.is_some()
            || FileEffect::ALL
                .iter()
                .any(|&effect| paths.has_use(callee, effect, None))
        {
            continue;
        }
        // Path cannot be compared or passed to a native C import.
        // The path can only be observed at these file operations.
        for (position, &parameter) in params.iter().enumerate() {
            let kinds: Vec<_> = FileEffect::ALL
                .into_iter()
                .filter(|&effect| paths.has_use(callee, effect, Some(parameter)))
                .collect();
            if kinds.is_empty() {
                continue;
            }
            for &(caller, call) in calls {
                let Some(allowed) = permissions.get(&caller) else {
                    continue;
                };
                let Node::Call { args, .. } = &graph.nodes[&call] else {
                    unreachable!("incoming edges identify calls");
                };
                let argument = args[position];
                match graph.nodes[&argument] {
                    Node::Hole { ty: Type::Path } => {}
                    Node::Read { .. } if kinds.len() == 1 => {}
                    _ => continue,
                }
                if let Some(destination) = destination(
                    graph,
                    allowed,
                    PathSite {
                        function: caller,
                        path: argument,
                        witness: call,
                    },
                    &kinds,
                    paths.origins(argument),
                )
                .transpose()
                {
                    routes.push(CallRoute {
                        caller,
                        callee,
                        argument,
                        destination,
                    });
                }
            }
        }
    }
    routes
}

fn expected_policy(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_file_policy",
        requirement,
        "select a requirement with unconditional allowed_file_effects",
    )
}
