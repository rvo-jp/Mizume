//! Carry an existing scalar parameter through calls to a selected operation.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Literal, Node, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Propagation {
    sources: Vec<Source>,
    target: Id,
    target_parameter: Id,
    name: String,
    previous: Literal,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    function: Id,
    parameter: Id,
}

#[derive(Serialize)]
pub(crate) struct Propagated {
    target: Id,
    target_parameter: Id,
    sources: usize,
    added_parameters: usize,
    forwarded_calls: usize,
    fallback_calls: usize,
    target_calls: usize,
}

impl Propagation {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<Propagated> {
        validate(graph)?;
        let ty = self.previous.ty();
        let target_slot = parameter_position(graph, self.target, self.target_parameter, ty)?;
        let name = self.name.trim();
        if name.is_empty() || self.sources.is_empty() {
            return Err(failure(
                "invalid_parameter_propagation",
                self.target,
                "provide named scalar parameters at one or more source functions",
            ));
        }
        let mut context = BTreeMap::new();
        for source in &self.sources {
            parameter_position(graph, source.function, source.parameter, ty)?;
            if source.function == self.target
                || context.insert(source.function, source.parameter).is_some()
            {
                return Err(failure(
                    "invalid_parameter_source",
                    source.function,
                    "choose distinct source functions other than the target",
                ));
            }
        }

        let sites = graph.call_sites_matching(|_| true);
        let upstream = upstream_of(&sites, self.target);
        if let Some(&source) = context.keys().find(|source| !upstream.contains(source)) {
            return Err(failure(
                "no_parameter_path",
                source,
                format!("this source has no direct call path to {}", self.target),
            ));
        }
        let affected = between(&sites, &upstream, &context, self.target);
        let intermediate: Vec<_> = affected
            .iter()
            .copied()
            .filter(|function| !context.contains_key(function))
            .collect();

        let membership = graph.function_memberships();
        for &function in &intermediate {
            if graph.entry == Some(function)
                || membership
                    .get(&function)
                    .is_some_and(|member| member.exported)
            {
                return Err(failure(
                    "parameter_crosses_public_boundary",
                    function,
                    "choose the context at this public boundary before changing its signature",
                ));
            }
            if parameters(graph, function)?.iter().any(|parameter| {
                matches!(&graph.nodes[parameter], Node::Parameter { name: current, .. } if current == name)
            }) {
                return Err(failure(
                    "duplicate_parameter_name",
                    function,
                    "choose a distinct name for the forwarded parameter",
                ));
            }
        }

        let mut target_arguments = Vec::new();
        for (&call, &caller) in &sites[&self.target] {
            if !affected.contains(&caller) {
                continue;
            }
            let Node::Call { args, .. } = &graph.nodes[&call] else {
                unreachable!("indexed calls are direct calls");
            };
            let argument = args[target_slot];
            if Literal::from_node(&graph.nodes[&argument]) != Some(self.previous) {
                return Err(failure(
                    "parameter_previous_value_mismatch",
                    argument,
                    format!(
                        "call {call} needs the declared previous literal at the target argument"
                    ),
                ));
            }
            target_arguments.push((argument, caller));
        }

        let mut candidate = graph.clone();
        for &function in &intermediate {
            let parameter = insert_node(
                &mut candidate,
                Node::Parameter {
                    name: name.into(),
                    ty,
                },
            )?;
            let Node::Function { params, .. } = candidate.nodes.get_mut(&function).unwrap() else {
                unreachable!("intermediate functions were validated");
            };
            params.push(parameter);
            context.insert(function, parameter);
        }

        let mut forwarded = 0;
        let mut fallbacks = 0;
        for &function in &intermediate {
            for (&call, &caller) in &sites[&function] {
                let value = if let Some(&binding) = context.get(&caller) {
                    forwarded += 1;
                    Node::Read { binding }
                } else {
                    fallbacks += 1;
                    self.previous.node()
                };
                let argument = insert_node(&mut candidate, value)?;
                let Node::Call { args, .. } = candidate.nodes.get_mut(&call).unwrap() else {
                    unreachable!("indexed calls are direct calls");
                };
                args.push(argument);
            }
        }
        for &(argument, caller) in &target_arguments {
            candidate.nodes.insert(
                argument,
                Node::Read {
                    binding: context[&caller],
                },
            );
        }

        validate(&candidate)?;
        *graph = candidate;
        Ok(Propagated {
            target: self.target,
            target_parameter: self.target_parameter,
            sources: self.sources.len(),
            added_parameters: intermediate.len(),
            forwarded_calls: forwarded,
            fallback_calls: fallbacks,
            target_calls: target_arguments.len(),
        })
    }
}

fn parameters(graph: &Graph, function: Id) -> Outcome<&[Id]> {
    match graph.nodes.get(&function) {
        Some(Node::Function { params, .. }) => Ok(params),
        _ => Err(failure("expected_function", function, "select a function")),
    }
}

fn parameter_position(graph: &Graph, function: Id, parameter: Id, ty: Type) -> Outcome<usize> {
    let position = parameters(graph, function)?
        .iter()
        .position(|&id| id == parameter);
    if let Some(position) = position
        && matches!(graph.nodes.get(&parameter), Some(Node::Parameter {ty: actual, ..}) if *actual == ty)
    {
        return Ok(position);
    }
    Err(failure(
        "invalid_parameter_binding",
        parameter,
        format!("select a parameter of function {function} with the previous literal's type"),
    ))
}

fn upstream_of(sites: &BTreeMap<Id, BTreeMap<Id, Id>>, target: Id) -> BTreeSet<Id> {
    let mut reached = BTreeSet::from([target]);
    let mut pending = vec![target];
    while let Some(callee) = pending.pop() {
        if let Some(calls) = sites.get(&callee) {
            for &caller in calls.values() {
                if reached.insert(caller) {
                    pending.push(caller);
                }
            }
        }
    }
    reached
}

fn between(
    sites: &BTreeMap<Id, BTreeMap<Id, Id>>,
    upstream: &BTreeSet<Id>,
    sources: &BTreeMap<Id, Id>,
    target: Id,
) -> BTreeSet<Id> {
    let mut outgoing = BTreeMap::<Id, BTreeSet<Id>>::new();
    for (&callee, calls) in sites {
        if callee == target || !upstream.contains(&callee) {
            continue;
        }
        for &caller in calls.values() {
            if caller != target && upstream.contains(&caller) {
                outgoing.entry(caller).or_default().insert(callee);
            }
        }
    }
    let mut reached: BTreeSet<_> = sources.keys().copied().collect();
    let mut pending: Vec<_> = sources.keys().copied().collect();
    while let Some(caller) = pending.pop() {
        if let Some(callees) = outgoing.get(&caller) {
            for &callee in callees {
                if reached.insert(callee) {
                    pending.push(callee);
                }
            }
        }
    }
    reached
}
