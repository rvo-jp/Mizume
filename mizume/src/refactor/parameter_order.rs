//! Reorder private formals without changing what callers evaluate or receive.
use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{BooleanCondition, EdgeKind, FileEffectPolicy, FilePermission, Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ReorderParameters {
    function: Id,
    order: Vec<Id>,
}

#[derive(Serialize)]
pub(crate) struct ReorderedParameters {
    function: Id,
    bound_legacy_calls: usize,
}

impl ReorderParameters {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ReorderedParameters> {
        validate(graph)?;
        let function = self.function;
        let Some(Node::Function { params, .. }) = graph.nodes.get(&function) else {
            return Err(failure(
                "expected_function",
                function,
                "select a function to reorder",
            ));
        };
        let mut report = ReorderedParameters {
            function,
            bound_legacy_calls: 0,
        };
        if *params == self.order {
            return Ok(report);
        }
        if self.order.len() != params.len() {
            return Err(invalid_order(function));
        }
        let mut indices: BTreeMap<_, _> = params
            .iter()
            .enumerate()
            .map(|(index, &id)| (id, index))
            .collect();
        let Some(new_to_old) = self
            .order
            .iter()
            .map(|id| indices.remove(id))
            .collect::<Option<Vec<_>>>()
        else {
            return Err(invalid_order(function));
        };
        let moved = |argument: u32| {
            let slot = argument as usize;
            new_to_old
                .get(slot)
                .is_some_and(|&original| original != slot)
        };
        if let Some(usage) = positional_use(graph, function, moved, |_| true) {
            return Err(match usage {
                PositionalUse::External(id) => {
                    let subject = match graph.nodes.get(&id) {
                        Some(Node::CExport { .. } | Node::Module { .. }) => function,
                        _ => id,
                    };
                    failure(
                        "external_signature",
                        subject,
                        "preserve the positions used by a public or native caller",
                    )
                }
                PositionalUse::Requirement(id) => failure(
                    "positional_requirement",
                    id,
                    "preserve the argument slots used by this saved requirement",
                ),
            });
        }
        let mut trial = graph.clone();
        for edge in graph
            .incoming()
            .to(function)
            .iter()
            .filter(|edge| edge.kind == EdgeKind::Call)
        {
            if let Node::Call { function, args } = &graph.nodes[&edge.source]
                && let Some(args) = args.bind_legacy(params)
            {
                trial.nodes.insert(
                    edge.source,
                    Node::Call {
                        function: *function,
                        args,
                    },
                );
                report.bound_legacy_calls += 1;
            }
        }
        let Some(Node::Function { params, .. }) = trial.nodes.get_mut(&function) else {
            unreachable!("selected a validated function");
        };
        *params = self.order;
        validate(&trial)?;
        *graph = trial;
        Ok(report)
    }
}

fn invalid_order(function: Id) -> crate::kernel::Failure {
    failure(
        "invalid_parameter_order",
        function,
        "list every existing formal parameter ID once",
    )
}

pub(super) enum PositionalUse {
    External(Id),
    Requirement(Id),
}

impl PositionalUse {
    pub(super) fn node(self) -> Id {
        match self {
            Self::External(id) | Self::Requirement(id) => id,
        }
    }
}

/// Find an authored consumer whose positional contract needs a migration.
pub(super) fn positional_use(
    graph: &Graph,
    function: Id,
    moved: impl Fn(u32) -> bool,
    includes: impl Fn(Id) -> bool,
) -> Option<PositionalUse> {
    if graph.entry == Some(function) && includes(function) {
        return Some(PositionalUse::External(function));
    }
    if let Some(member) = graph.function_memberships().get(&function)
        && member.exported
        && includes(member.module)
    {
        return Some(PositionalUse::External(member.module));
    }
    if let Some((requirement, publication)) = graph.entry_publication()
        && includes(requirement)
        && publication
            .verify_candidate
            .is_some_and(|verifier| verifier.function == function)
    {
        return Some(PositionalUse::External(requirement));
    }
    graph
        .incoming()
        .to(function)
        .iter()
        .filter(|edge| includes(edge.source))
        .find_map(|edge| {
            let id = edge.source;
            if edge.kind == EdgeKind::CExport {
                return Some(PositionalUse::External(id));
            }
            let Node::Requirement {
                targets,
                expected_result,
                preserve_reference,
                preserve_result_from,
                postcondition,
                allowed_file_effects,
                substitute,
                ..
            } = &graph.nodes[&id]
            else {
                return None;
            };
            if substitute.is_some_and(|spec| spec.replacement == function) {
                return Some(PositionalUse::External(id));
            }
            if !targets.contains(&function) {
                return None;
            }
            let ordinal_policy = allowed_file_effects.as_ref().is_some_and(|policy| {
                matches!(policy, FileEffectPolicy::Conditional(rule)
                    if matches!(rule.when, BooleanCondition::Argument { argument, .. } if moved(argument)))
                    || policy.permissions().iter().any(|permission|
                        matches!(*permission, FilePermission::Argument { argument, .. } if moved(argument)))
            });
            (expected_result.is_some()
                || *preserve_reference
                || preserve_result_from.is_some()
                || postcondition.is_some()
                || ordinal_policy)
                .then_some(PositionalUse::Requirement(id))
        })
}
