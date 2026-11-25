use super::EffectIndex;
use crate::{
    check::{CheckMode, analyze, validate},
    kernel::{Outcome, failure},
    model::{FilePermission, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::BTreeSet;

#[derive(Serialize)]
pub(crate) struct Routing {
    requirement: Id,
    routed_file_operations: usize,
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
    let Some(allowed) = allowed_file_effects.take() else {
        return Err(expected_policy(requirement));
    };
    let targets: BTreeSet<_> = targets.iter().copied().collect();
    validate(&trial)?;
    let index = EffectIndex::build(&trial, true);
    let paths = index.paths.expect("the index was built with path origins");
    let mut routed = 0;
    for use_ in paths.direct {
        let operation = use_.operation;
        let function = operation.witness.function;
        let effect = operation.kind;
        if !targets.contains(&function) || allowed.contains(&FilePermission::Any(effect)) {
            continue;
        }
        if use_.origins.contains(&None)
            || use_.origins.iter().all(|parameter| {
                parameter.is_some_and(|parameter| {
                    allowed.contains(&FilePermission::Parameter { effect, parameter })
                })
            })
        {
            continue;
        }
        let Node::Function { params, .. } = &trial.nodes[&function] else {
            unreachable!("a direct effect has a function owner");
        };
        let mut approved = params.iter().copied().filter(|&parameter| {
            allowed.contains(&FilePermission::Parameter { effect, parameter })
        });
        let Some(destination) = approved.next() else {
            // Final validation will report an effect that the caller did not permit.
            continue;
        };
        if approved.next().is_some() {
            return Err(failure(
                "ambiguous_file_destination",
                operation.witness.operation,
                "the file policy permits multiple arguments for this operation",
            ));
        }
        let node = trial
            .nodes
            .get_mut(&operation.path)
            .expect("validated file operand");
        let Node::Read { binding } = node else {
            return Err(failure(
                "file_path_evaluation_required",
                operation.path,
                "routing this path would remove the evaluation of an expression",
            ));
        };
        *binding = destination;
        routed += 1;
    }
    let Some(Node::Requirement {
        allowed_file_effects,
        ..
    }) = trial.nodes.get_mut(&requirement)
    else {
        unreachable!("routing preserves the requirement");
    };
    *allowed_file_effects = Some(allowed);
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
            "the file policy still has an unresolved path or Hole",
        ));
    }
    *graph = trial;
    Ok(Routing {
        requirement,
        routed_file_operations: routed,
    })
}

fn expected_policy(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_file_policy",
        requirement,
        "select a requirement with allowed_file_effects",
    )
}
