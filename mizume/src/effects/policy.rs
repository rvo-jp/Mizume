//! Resolve file-effect requirements to the functions and argument roles they govern.
use crate::model::{
    BooleanCondition, FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, Type,
};
use std::{borrow::Cow, collections::BTreeSet};

/// File permissions bound to whole effects and concrete path parameters.
pub(crate) struct FileGrants<'a>(Cow<'a, BTreeSet<FilePermission>>);

impl FileGrants<'static> {
    /// The caller supplies validated path formals of the function being assessed.
    pub(crate) fn from_checked_paths(
        whole: impl IntoIterator<Item = FileEffect>,
        paths: impl IntoIterator<Item = (FileEffect, Id)>,
    ) -> Self {
        Self(Cow::Owned(
            whole
                .into_iter()
                .map(FilePermission::Any)
                .chain(
                    paths
                        .into_iter()
                        .map(|(effect, parameter)| FilePermission::Parameter { effect, parameter }),
                )
                .collect(),
        ))
    }
}

impl<'a> FileGrants<'a> {
    /// Call selectors may name roles, argument positions, or whole effects.
    /// A position or role that does not bind to a path makes this call ineligible.
    pub(crate) fn for_call(
        graph: &Graph,
        params: &[Id],
        allowed: &'a BTreeSet<FilePermission>,
    ) -> Option<Self> {
        if allowed
            .iter()
            .all(|permission| !permission.needs_path_origin())
        {
            return Some(Self(Cow::Borrowed(allowed)));
        }
        let permissions = allowed
            .iter()
            .map(|&permission| match permission {
                FilePermission::Parameter { .. } => None,
                _ => permission.for_parameters(graph, params),
            })
            .collect::<Option<BTreeSet<_>>>()?;
        Some(Self(Cow::Owned(permissions)))
    }

    pub(super) fn as_borrowed(&self) -> FileGrants<'_> {
        FileGrants(Cow::Borrowed(self.0.as_ref()))
    }

    pub(super) fn allows_effect(&self, effect: FileEffect) -> bool {
        self.0.contains(&FilePermission::Any(effect))
    }

    pub(super) fn allows_path(&self, effect: FileEffect, parameter: Id) -> bool {
        self.allows_effect(effect)
            || self
                .0
                .contains(&FilePermission::Parameter { effect, parameter })
    }

    pub(super) fn has_paths(&self, effect: Option<FileEffect>) -> bool {
        self.0.iter().any(|permission| {
            matches!(permission, FilePermission::Parameter { effect: granted, .. }
                if effect.is_none_or(|effect| *granted == effect))
        })
    }
}

pub(super) struct ScopedPolicy<'a> {
    pub function: Id,
    pub allowed: FileGrants<'a>,
    pub condition: Option<ResolvedCondition>,
}

#[derive(Clone, Copy)]
pub(super) struct ResolvedCondition {
    pub parameter: Id,
    pub position: usize,
    pub equals: bool,
}

#[derive(Clone, Copy, Eq, Ord, PartialEq, PartialOrd)]
pub(super) enum ParameterOrder {
    Roles,
    Signature,
    Function,
}

impl ParameterOrder {
    pub(super) fn for_policy(policy: &FileEffectPolicy) -> Self {
        let condition = match policy {
            FileEffectPolicy::Conditional(rule) => match rule.when {
                BooleanCondition::Parameter { .. } => Self::Function,
                BooleanCondition::Argument { .. } => Self::Signature,
                BooleanCondition::Role { .. } => Self::Roles,
            },
            FileEffectPolicy::Always(_) => Self::Roles,
        };
        let permissions = policy
            .permissions()
            .iter()
            .map(|permission| match permission {
                FilePermission::Parameter { .. } => Self::Function,
                FilePermission::Argument { .. } => Self::Signature,
                FilePermission::Any(_) | FilePermission::Role { .. } => Self::Roles,
            });
        permissions.fold(condition, Self::max)
    }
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
            "a Boolean condition on a module or multiple functions needs a parameter role or argument position"
                .into(),
        );
    }
    if targets.is_empty() {
        return Err("a file policy needs at least one function or module target".into());
    }
    if let Some(role) = condition.and_then(|condition| condition.invalid_role(graph)) {
        return Err(format!(
            "file policy condition role {role} must declare a Boolean argument"
        ));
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
    if let Some(role) = allowed
        .iter()
        .find_map(|permission| permission.invalid_role(graph))
    {
        return Err(format!(
            "file policy role {role} must declare a path argument"
        ));
    }
    let needs_binding = allowed.iter().any(|permission| {
        matches!(
            permission,
            FilePermission::Argument { .. } | FilePermission::Role { .. }
        )
    });
    let mut seen = BTreeSet::new();
    let mut scopes = Vec::new();
    for &target in targets {
        let entries = match graph.nodes.get(&target) {
            Some(Node::Function { .. }) => std::slice::from_ref(&target),
            Some(Node::Module { exports, .. }) => {
                if has_explicit {
                    return Err(
                        "module file policies use parameter roles, argument positions, or whole-effect permissions"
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
            let allowed = FileGrants(if needs_binding || local_grants {
                Cow::Owned(permissions_for(
                    graph,
                    function,
                    params,
                    allowed,
                    local_grants,
                )?)
            } else {
                Cow::Borrowed(allowed)
            });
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
            FilePermission::Role { role, .. } => {
                let Some(bound) = permission.for_parameters(graph, params) else {
                    return Err(format!(
                        "function {function} must bind path role {role} for this file policy"
                    ));
                };
                permissions.insert(bound);
            }
            FilePermission::Argument { argument, .. } => {
                let Some(bound) = permission.for_parameters(graph, params) else {
                    return Err(format!(
                        "argument {argument} of function {function} must be a path for this file policy"
                    ));
                };
                permissions.insert(bound);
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
    let Some((position, parameter, equals)) = condition.for_parameters(graph, params) else {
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
