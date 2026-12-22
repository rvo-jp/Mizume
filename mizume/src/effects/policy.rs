//! Resolve file-effect requirements to the functions and argument roles they govern.
use crate::model::{BooleanCondition, FileEffectPolicy, FilePermission, Graph, Id, Node, Type};
use std::{borrow::Cow, collections::BTreeSet};

pub(super) type PermissionSet<'a> = Cow<'a, BTreeSet<FilePermission>>;

pub(super) struct ScopedPolicy<'a> {
    pub function: Id,
    pub allowed: PermissionSet<'a>,
    pub condition: Option<ResolvedCondition>,
}

#[derive(Clone, Copy)]
pub(super) struct ResolvedCondition {
    pub parameter: Id,
    pub position: usize,
    pub equals: bool,
}

pub(super) fn is_positional(policy: &FileEffectPolicy) -> bool {
    !matches!(policy, FileEffectPolicy::Conditional(rule)
        if matches!(rule.when, BooleanCondition::Parameter { .. }))
        && !policy
            .permissions()
            .iter()
            .any(|permission| matches!(permission, FilePermission::Parameter { .. }))
}

pub(super) fn scopes<'a>(
    graph: &Graph,
    targets: &[Id],
    policy: &'a FileEffectPolicy,
) -> Result<Vec<ScopedPolicy<'a>>, String> {
    let condition = match policy {
        FileEffectPolicy::Always(_) => None,
        FileEffectPolicy::Conditional(rule) => Some(rule.when),
    };
    if matches!(condition, Some(BooleanCondition::Parameter { .. }))
        && !matches!(targets, [target] if matches!(graph.nodes.get(target), Some(Node::Function { .. })))
    {
        return Err(
            "a Boolean condition on a module or multiple functions needs an argument position"
                .into(),
        );
    }
    if targets.is_empty() {
        return Err("a file policy needs at least one function or module target".into());
    }
    let allowed = policy.permissions();
    let mut unclaimed: BTreeSet<_> = allowed
        .iter()
        .filter_map(|permission| match permission {
            FilePermission::Parameter { parameter, .. } => Some(*parameter),
            _ => None,
        })
        .collect();
    let has_explicit = !unclaimed.is_empty();
    // Earlier unconditional rules could leave a foreign parameter grant
    // pending on an unfinished sibling. Keep those snapshots loadable.
    let local_grants = condition.is_some() && has_explicit && targets.len() > 1;
    for parameter in &unclaimed {
        if !matches!(
            graph.nodes.get(parameter),
            Some(Node::Parameter { ty: Type::Path, .. })
        ) {
            return Err(invalid_parameter(*parameter));
        }
    }
    let positional = allowed
        .iter()
        .any(|permission| matches!(permission, FilePermission::Argument { .. }));
    let mut seen = BTreeSet::new();
    let mut scopes = Vec::new();
    for &target in targets {
        let entries = match graph.nodes.get(&target) {
            Some(Node::Function { .. }) => std::slice::from_ref(&target),
            Some(Node::Module { exports, .. }) => {
                if has_explicit {
                    return Err(
                        "module file policies use argument positions or whole-effect permissions"
                            .into(),
                    );
                }
                exports.as_slice()
            }
            _ => {
                return Err(format!(
                    "file policy target {target} must be a function or module"
                ));
            }
        };
        for &function in entries.iter().filter(|&&id| seen.insert(id)) {
            let Some(Node::Function { params, .. }) = graph.nodes.get(&function) else {
                return Err(format!("file-policy export {function} must be a function"));
            };
            if !unclaimed.is_empty() {
                for parameter in params {
                    unclaimed.remove(parameter);
                }
            }
            let condition = condition
                .map(|condition| resolve_condition(graph, function, params, condition))
                .transpose()?;
            let allowed = if positional || local_grants {
                Cow::Owned(permissions_for(
                    graph,
                    function,
                    params,
                    allowed,
                    local_grants,
                )?)
            } else {
                Cow::Borrowed(allowed)
            };
            scopes.push(ScopedPolicy {
                function,
                allowed,
                condition,
            });
        }
    }
    if let Some(parameter) = unclaimed.first() {
        return Err(invalid_parameter(*parameter));
    }
    Ok(scopes)
}

fn invalid_parameter(parameter: Id) -> String {
    format!("file policy parameter {parameter} must be a path parameter of a selected function")
}

fn permissions_for(
    graph: &Graph,
    function: Id,
    params: &[Id],
    allowed: &BTreeSet<FilePermission>,
    local_grants: bool,
) -> Result<BTreeSet<FilePermission>, String> {
    let mut permissions = BTreeSet::new();
    for &permission in allowed {
        match permission {
            FilePermission::Any(_) => {
                permissions.insert(permission);
            }
            FilePermission::Parameter { parameter, .. } => {
                if !local_grants || params.contains(&parameter) {
                    permissions.insert(permission);
                }
            }
            FilePermission::Argument { effect, argument } => {
                let Some(&parameter) = params.get(argument as usize).filter(|id| {
                    matches!(
                        graph.nodes.get(id),
                        Some(Node::Parameter { ty: Type::Path, .. })
                    )
                }) else {
                    return Err(format!(
                        "argument {argument} of function {function} must be a path for this file policy"
                    ));
                };
                permissions.insert(FilePermission::Parameter { effect, parameter });
            }
        }
    }
    Ok(permissions)
}

fn resolve_condition(
    graph: &Graph,
    function: Id,
    params: &[Id],
    condition: BooleanCondition,
) -> Result<ResolvedCondition, String> {
    let (position, equals) = match condition {
        BooleanCondition::Parameter { parameter, equals } => {
            (params.iter().position(|&id| id == parameter), equals)
        }
        BooleanCondition::Argument { argument, equals } => (Some(argument as usize), equals),
    };
    let Some((position, parameter)) = position
        .and_then(|position| params.get(position).map(|&id| (position, id)))
        .filter(|&(_, id)| {
            matches!(
                graph.nodes.get(&id),
                Some(Node::Parameter { ty: Type::Bool, .. })
            )
        })
    else {
        return Err(format!(
            "the file policy condition needs a Boolean parameter of function {function}"
        ));
    };
    Ok(ResolvedCondition {
        parameter,
        position,
        equals,
    })
}

pub(crate) fn validate_policy(
    graph: &Graph,
    targets: &[Id],
    policy: &FileEffectPolicy,
) -> Result<(), String> {
    scopes(graph, targets, policy).map(drop)
}
