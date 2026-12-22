use super::{EffectIndex, PermissionSet, scoped_permissions};
use crate::{
    check::{CheckedGraph, validate},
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
    let mut trial = graph.clone();
    // The operation can follow insertion of its policy in the same draft.
    // Temporarily omit that policy while checking structural preconditions.
    let Some(Node::Requirement {
        allowed_file_effects,
        publish_output_on_success,
        targets,
        ..
    }) = trial.nodes.get_mut(&requirement)
    else {
        return Err(expected_policy(requirement));
    };
    let Some(FileEffectPolicy::Always(allowed)) = allowed_file_effects.take() else {
        return Err(expected_policy(requirement));
    };
    // The output check also constrains the write path before it is routed.
    // Restore the declaration before validating and installing the result.
    let publication = publish_output_on_success.take();
    let targets = targets.clone();
    validate(&trial)?;
    let permissions: BTreeMap<_, _> = scoped_permissions(&trial, &targets, &allowed)
        .map_err(|message| failure("invalid_file_effect_requirement", requirement, message))?
        .into_iter()
        .collect();
    let index = EffectIndex::shared(&trial, true);
    let paths = index
        .paths()
        .expect("the index was built with path origins");
    let mut routed = 0;
    for use_ in &paths.direct {
        let operation = use_.operation;
        if operation.entry_only {
            continue;
        }
        let function = operation.witness.function;
        let Some(allowed) = permissions.get(&function) else {
            continue;
        };
        if let Some(destination) = destination(
            &trial,
            allowed,
            function,
            &[operation.kind],
            operation.path,
            operation.witness.operation,
            use_.origins.iter().copied(),
        )? {
            retarget(&mut trial, operation.path, destination)?;
            routed += 1;
        }
    }
    let call_arguments = route_calls(&mut trial, &permissions)?;
    let Some(Node::Requirement {
        allowed_file_effects,
        publish_output_on_success,
        ..
    }) = trial.nodes.get_mut(&requirement)
    else {
        unreachable!("routing preserves the requirement");
    };
    drop(permissions);
    *allowed_file_effects = Some(FileEffectPolicy::Always(allowed));
    *publish_output_on_success = publication;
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

fn destination(
    graph: &Graph,
    allowed: &BTreeSet<FilePermission>,
    function: Id,
    effects: &[FileEffect],
    path: Id,
    witness: Id,
    origins: impl Iterator<Item = Option<Id>>,
) -> Outcome<Option<Id>> {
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
                    caller,
                    &kinds,
                    argument,
                    call,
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
