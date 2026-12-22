//! Resolve file-effect requirements to the functions and argument roles they govern.
use crate::model::{BooleanCondition, FileEffectPolicy, FilePermission, Graph, Id, Node, Type};
use std::{borrow::Cow, collections::BTreeSet};

pub(super) type PermissionSet<'a> = Cow<'a, BTreeSet<FilePermission>>;

/// Expand a policy over each public function of a targeted module. Positions
/// become stable parameter references for this validated snapshot.
fn scoped_permissions<'a>(
    graph: &Graph,
    targets: &[Id],
    allowed: &'a BTreeSet<FilePermission>,
) -> Result<Vec<(Id, PermissionSet<'a>)>, String> {
    if targets.is_empty() {
        return Err("a file policy needs at least one function or module target".into());
    }
    let mut functions = Vec::new();
    let mut seen = BTreeSet::new();
    let mut by_module = false;
    for &target in targets {
        let entries = match graph.nodes.get(&target) {
            Some(Node::Function { .. }) => std::slice::from_ref(&target),
            Some(Node::Module { exports, .. }) => {
                by_module = true;
                exports.as_slice()
            }
            _ => {
                return Err(format!(
                    "file policy target {target} must be a function or module"
                ));
            }
        };
        functions.extend(entries.iter().copied().filter(|id| seen.insert(*id)));
    }
    for permission in allowed {
        if let FilePermission::Parameter { parameter, .. } = permission {
            if by_module {
                return Err(
                    "module file policies use argument positions or whole-effect permissions"
                        .into(),
                );
            }
            if !matches!(graph.nodes.get(parameter), Some(Node::Parameter { ty: Type::Path, .. }))
                || !functions.iter().any(|target| {
                    matches!(&graph.nodes[target], Node::Function { params, .. } if params.contains(parameter))
                })
            {
                return Err(format!("file policy parameter {parameter} must be a path parameter of a selected function"));
            }
        }
    }
    let positional = allowed
        .iter()
        .any(|permission| matches!(permission, FilePermission::Argument { .. }));
    functions
        .into_iter()
        .map(|function| {
            let Some(Node::Function { params, .. }) = graph.nodes.get(&function) else {
                return Err(format!("file-policy export {function} must be a function"));
            };
            if !positional {
                return Ok((function, Cow::Borrowed(allowed)));
            }
            let mut permissions = BTreeSet::new();
            for &permission in allowed {
                if let FilePermission::Argument { argument, .. } = permission
                    && !params.get(argument as usize).is_some_and(|parameter| {
                        matches!(graph.nodes.get(parameter), Some(Node::Parameter { ty: Type::Path, .. }))
                    })
                {
                    return Err(format!("argument {argument} of function {function} must be a path for this file policy"));
                }
                permissions.insert(permission.for_parameters(params));
            }
            Ok((function, Cow::Owned(permissions)))
        })
        .collect()
}

pub(super) struct ScopedPolicy<'a> {
    pub function: Id,
    pub allowed: PermissionSet<'a>,
    pub condition: Option<ResolvedCondition>,
}

#[derive(Clone, Copy)]
pub(super) struct ResolvedCondition {
    pub parameter: Id,
    pub equals: bool,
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
    scoped_permissions(graph, targets, policy.permissions())?
        .into_iter()
        .map(|(function, allowed)| {
            let condition = condition
                .map(|condition| resolve_condition(graph, function, condition))
                .transpose()?;
            Ok(ScopedPolicy {
                function,
                allowed,
                condition,
            })
        })
        .collect()
}

fn resolve_condition(
    graph: &Graph,
    function: Id,
    condition: BooleanCondition,
) -> Result<ResolvedCondition, String> {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("file policy scopes resolve to functions");
    };
    let (parameter, equals) = match condition {
        BooleanCondition::Parameter { parameter, equals } => {
            (params.contains(&parameter).then_some(parameter), equals)
        }
        BooleanCondition::Argument { argument, equals } => {
            (params.get(argument as usize).copied(), equals)
        }
    };
    let Some(parameter) = parameter.filter(|id| {
        matches!(
            graph.nodes.get(id),
            Some(Node::Parameter { ty: Type::Bool, .. })
        )
    }) else {
        return Err(format!(
            "the file policy condition needs a Boolean parameter of function {function}"
        ));
    };
    Ok(ResolvedCondition { parameter, equals })
}

pub(crate) fn validate_policy(
    graph: &Graph,
    targets: &[Id],
    policy: &FileEffectPolicy,
) -> Result<(), String> {
    scopes(graph, targets, policy).map(drop)
}
