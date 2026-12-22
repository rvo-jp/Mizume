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
        if graph.entry == Some(function)
            || graph
                .function_memberships()
                .get(&function)
                .is_some_and(|member| member.exported)
            || graph
                .incoming()
                .to(function)
                .iter()
                .any(|edge| edge.kind == EdgeKind::CExport)
        {
            return Err(failure(
                "external_signature",
                function,
                "provide a compatible public entry before reordering its parameters",
            ));
        }
        if let Some(contract) = native_call_contract(graph, function) {
            return Err(failure(
                "external_signature",
                contract,
                "this native use of the function binds its arguments by position",
            ));
        }
        if let Some(requirement) = positional_contract(graph, function, &new_to_old) {
            return Err(failure(
                "positional_requirement",
                requirement,
                "preserve the argument slots used by this saved requirement",
            ));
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

fn native_call_contract(graph: &Graph, function: Id) -> Option<Id> {
    if let Some((requirement, publication)) = graph.entry_publication()
        && publication
            .verify_candidate
            .is_some_and(|verifier| verifier.function == function)
    {
        return Some(requirement);
    }
    graph.incoming().to(function).iter().find_map(|edge| {
        matches!(&graph.nodes[&edge.source],
            Node::Requirement { substitute: Some(spec), .. } if spec.replacement == function)
        .then_some(edge.source)
    })
}

fn positional_contract(graph: &Graph, function: Id, new_to_old: &[usize]) -> Option<Id> {
    graph.incoming().to(function).iter().find_map(|edge| {
        let Node::Requirement { targets, expected_result, preserve_reference, preserve_result_from,
            postcondition, allowed_file_effects, .. } = &graph.nodes[&edge.source] else {
            return None;
        };
        if !targets.contains(&function) {
            return None;
        }
        let moved = |argument: u32| {
            let slot = argument as usize;
            new_to_old.get(slot).is_some_and(|&original| original != slot)
        };
        let ordinal_policy = allowed_file_effects.as_ref().is_some_and(|policy| {
            matches!(policy, FileEffectPolicy::Conditional(rule)
                if matches!(rule.when, BooleanCondition::Argument { argument, .. } if moved(argument)))
                || policy.permissions().iter().any(|permission|
                    matches!(*permission, FilePermission::Argument { argument, .. } if moved(argument)))
        });
        (expected_result.is_some() || *preserve_reference || preserve_result_from.is_some()
            || postcondition.is_some() || ordinal_policy).then_some(edge.source)
    })
}
