use super::{EffectIndex, PermissionSet, scoped_permissions};
use crate::{
    check::{CheckMode, analyze, validate},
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
        targets,
        ..
    }) = trial.nodes.get_mut(&requirement)
    else {
        return Err(expected_policy(requirement));
    };
    let Some(FileEffectPolicy::Always(allowed)) = allowed_file_effects.take() else {
        return Err(expected_policy(requirement));
    };
    let targets = targets.clone();
    validate(&trial)?;
    let permissions: BTreeMap<_, _> = scoped_permissions(&trial, &targets, &allowed)
        .map_err(|message| failure("invalid_file_effect_requirement", requirement, message))?
        .into_iter()
        .collect();
    let index = EffectIndex::build(&trial, true);
    let paths = index
        .paths
        .as_ref()
        .expect("the index was built with path origins");
    let mut routed = 0;
    for use_ in &paths.direct {
        let operation = use_.operation;
        let function = operation.witness.function;
        let Some(allowed) = permissions.get(&function) else {
            continue;
        };
        if let Some(destination) = destination(
            &trial,
            allowed,
            function,
            operation.kind,
            operation.witness.operation,
            use_.origins.iter().copied(),
        )? {
            retarget(&mut trial, operation.path, destination)?;
            routed += 1;
        }
    }
    let call_arguments = route_calls(&mut trial, &index, &permissions)?;
    let Some(Node::Requirement {
        allowed_file_effects,
        ..
    }) = trial.nodes.get_mut(&requirement)
    else {
        unreachable!("routing preserves the requirement");
    };
    drop(permissions);
    *allowed_file_effects = Some(FileEffectPolicy::Always(allowed));
    let result = analyze(&trial, CheckMode::Validate);
    if !result.diagnostics.is_empty() {
        return Err(result.diagnostics);
    }
    if let Some(pending) = result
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
    effect: FileEffect,
    witness: Id,
    origins: impl Iterator<Item = Option<Id>>,
) -> Outcome<Option<Id>> {
    if allowed.contains(&FilePermission::Any(effect)) {
        return Ok(None);
    }
    let mut disallowed = false;
    for origin in origins {
        let Some(parameter) = origin else {
            return Ok(None);
        };
        disallowed |= !allowed.contains(&FilePermission::Parameter { effect, parameter });
    }
    if !disallowed {
        return Ok(None);
    }
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a file effect has a function owner");
    };
    let mut approved = params
        .iter()
        .copied()
        .filter(|&parameter| allowed.contains(&FilePermission::Parameter { effect, parameter }));
    let choice = approved.next();
    if approved.next().is_some() {
        return Err(failure(
            "ambiguous_file_destination",
            witness,
            "the file policy permits multiple arguments for this operation",
        ));
    }
    Ok(choice)
}

fn retarget(graph: &mut Graph, path: Id, destination: Id) -> Outcome<()> {
    let Some(Node::Read { binding }) = graph.nodes.get_mut(&path) else {
        return Err(failure(
            "file_path_evaluation_required",
            path,
            "routing this path would remove the evaluation of an expression",
        ));
    };
    *binding = destination;
    Ok(())
}

fn route_calls(
    graph: &mut Graph,
    index: &EffectIndex,
    permissions: &BTreeMap<Id, PermissionSet<'_>>,
) -> Outcome<usize> {
    let paths = index
        .paths
        .as_ref()
        .expect("the index was built with path origins");
    // A callee that reaches a modified function could acquire a different effect summary.
    let affected = index.caller_closure(permissions.keys().copied());
    let mut replacements = Vec::new();
    for (&callee, calls) in &index.callers {
        if affected.contains(&callee)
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
            || paths.has_use(callee, FileEffect::Read, None)
            || paths.has_use(callee, FileEffect::Write, None)
        {
            continue;
        }
        // Path cannot be compared or passed to a native C import.
        // A parameter that only flows to one kind of file operation has no other observable use.
        for (position, &parameter) in params.iter().enumerate() {
            let effect = match (
                paths.has_use(callee, FileEffect::Read, Some(parameter)),
                paths.has_use(callee, FileEffect::Write, Some(parameter)),
            ) {
                (true, false) => FileEffect::Read,
                (false, true) => FileEffect::Write,
                _ => continue,
            };
            for &(caller, call) in calls {
                let Some(allowed) = permissions.get(&caller) else {
                    continue;
                };
                let Node::Call { args, .. } = &graph.nodes[&call] else {
                    unreachable!("incoming edges identify calls");
                };
                let argument = args[position];
                if !matches!(graph.nodes[&argument], Node::Read { .. }) {
                    continue;
                }
                if let Some(destination) = destination(
                    graph,
                    allowed,
                    caller,
                    effect,
                    call,
                    paths.origins(argument),
                )? {
                    replacements.push((argument, destination));
                }
            }
        }
    }
    for &(argument, destination) in &replacements {
        retarget(graph, argument, destination)?;
    }
    Ok(replacements.len())
}

fn expected_policy(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_file_policy",
        requirement,
        "select a requirement with unconditional allowed_file_effects",
    )
}
