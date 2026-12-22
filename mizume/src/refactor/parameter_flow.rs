//! Carry an existing scalar parameter through calls to a selected operation.
use crate::{
    check::{
        parameter_flow::{CallIndex, parameters},
        validate,
    },
    diagnostic::Diagnostic,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Literal, Node, ParameterFlow, ParameterSource},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct Propagation {
    sources: Vec<ParameterSource>,
    target: Id,
    target_parameter: Id,
    name: String,
    previous: Literal,
    retain_parameter_flow: Option<String>,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
}

impl Propagation {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<Propagated> {
        validate(graph)?;
        let name = self.name.trim();
        if name.is_empty() {
            return Err(failure(
                "invalid_parameter_propagation",
                self.target,
                "provide a name for the forwarded parameter",
            ));
        }
        let flow = ParameterFlow {
            sources: self.sources,
            target_parameter: self.target_parameter,
            previous: self.previous,
        };
        let sources = flow.sources.len();
        let index = CallIndex::new(graph);
        let scope = index.scope(graph, self.target, &flow)?;
        let mut context = scope.sources;
        let intermediate: Vec<_> = scope
            .affected
            .iter()
            .copied()
            .filter(|function| !context.contains_key(function))
            .collect();

        for &function in &intermediate {
            if index.is_public(function) {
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
        for (call, caller) in index.incoming(self.target) {
            if !scope.affected.contains(&caller) {
                continue;
            }
            let Node::Call { args, .. } = &graph.nodes[&call] else {
                unreachable!("indexed calls are direct calls");
            };
            let argument = args[scope.target_slot];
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
        let relays: Vec<_> = intermediate
            .iter()
            .map(|&id| (id, name.to_owned()))
            .collect();
        let (forwarded, fallbacks) =
            add_relay_parameters(&mut candidate, &index, &mut context, &relays, self.previous)?;
        for &(argument, caller) in &target_arguments {
            candidate.nodes.insert(
                argument,
                Node::Read {
                    binding: context[&caller],
                },
            );
        }

        let requirement = self
            .retain_parameter_flow
            .map(|statement| {
                insert_node(
                    &mut candidate,
                    Node::Requirement {
                        retained: true,
                        preserve_reference: false,
                        preserve_result_from: None,
                        postcondition: None,
                        delegation: None,
                        allowed_file_effects: None,
                        file_read_limits: None,
                        publish_output_on_success: None,
                        forbid_calls: None,
                        parameter_flow: Some(Box::new(flow)),
                        statement,
                        targets: vec![self.target],
                        expected_result: None,
                        substitute: None,
                        exit_code: None,
                        inputs: Vec::new(),
                        files: None,
                        streams: None,
                        argv: None,
                        arguments: None,
                    },
                )
            })
            .transpose()?;
        validate(&candidate)?;
        *graph = candidate;
        Ok(Propagated {
            target: self.target,
            target_parameter: self.target_parameter,
            sources,
            added_parameters: intermediate.len(),
            forwarded_calls: forwarded,
            fallback_calls: fallbacks,
            target_calls: target_arguments.len(),
            requirement,
        })
    }
}

#[derive(Serialize)]
pub(crate) struct Repair {
    requirement: Id,
    added_parameters: usize,
    forwarded_calls: usize,
    fallback_calls: usize,
    target_calls: usize,
}

pub(crate) fn enforce(graph: &mut Graph, base: &Graph, requirement: Id) -> Outcome<Repair> {
    if graph.nodes.get(&requirement) != base.nodes.get(&requirement) {
        return Err(expected_policy(requirement));
    }
    validate(base)?;
    let known = relay_scope(base, requirement)?;
    repair(graph, requirement, &known)
}

pub(crate) fn enforce_violations(graph: &mut Graph, base: &Graph) -> Outcome<Vec<Repair>> {
    let Err(diagnostics) = validate(graph) else {
        return Ok(Vec::new());
    };
    let Some(requirements) = violated_requirements(&diagnostics) else {
        return Err(diagnostics);
    };
    validate(base)?;
    let index = CallIndex::new(base);
    let mut known = BTreeMap::new();
    for requirement in requirements {
        if graph.nodes.get(&requirement) != base.nodes.get(&requirement) {
            return Err(expected_policy(requirement));
        }
        let (_, target, flow) = retained_policy(base, requirement)?;
        known.insert(requirement, index.scope(base, target, flow)?.affected);
    }
    repair_flows(graph, known.iter().map(|(&id, relays)| (id, relays)))
}

pub(super) fn violated_requirements(diagnostics: &[Diagnostic]) -> Option<BTreeSet<Id>> {
    diagnostics
        .iter()
        .map(|diagnostic| diagnostic.parameter_flow_requirement)
        .collect()
}

pub(super) fn relay_scope(graph: &Graph, requirement: Id) -> Outcome<BTreeSet<Id>> {
    let (_, target, flow) = retained_policy(graph, requirement)?;
    Ok(CallIndex::new(graph).scope(graph, target, flow)?.affected)
}

fn retained_policy(graph: &Graph, requirement: Id) -> Outcome<(&Node, Id, &ParameterFlow)> {
    let Some(
        approved @ Node::Requirement {
            retained: true,
            targets,
            parameter_flow: Some(flow),
            ..
        },
    ) = graph.nodes.get(&requirement)
    else {
        return Err(expected_policy(requirement));
    };
    let [target] = targets.as_slice() else {
        return Err(expected_policy(requirement));
    };
    Ok((approved, *target, flow))
}

fn repair(graph: &mut Graph, requirement: Id, known: &BTreeSet<Id>) -> Outcome<Repair> {
    let mut repairs = repair_flows(graph, [(requirement, known)])?;
    Ok(repairs.pop().expect("selected one parameter flow"))
}

pub(super) fn repair_flows<'a>(
    graph: &mut Graph,
    flows: impl IntoIterator<Item = (Id, &'a BTreeSet<Id>)>,
) -> Outcome<Vec<Repair>> {
    let policies: Vec<_> = flows
        .into_iter()
        .map(|(id, known)| retained_policy(graph, id).map(|policy| (id, policy, known)))
        .collect::<Outcome<_>>()?;
    let mut candidate = graph.clone();
    // Each violated policy is checked again after all repairs have been tried.
    // Other requirements stay in force throughout structural validation.
    for &(id, _, _) in &policies {
        let Node::Requirement { parameter_flow, .. } = candidate.nodes.get_mut(&id).unwrap() else {
            unreachable!("selected an approved parameter flow");
        };
        *parameter_flow = None;
    }
    validate(&candidate)?;
    // Adding parameters and replacing literals with reads preserves the
    // direct call edges and public boundaries throughout the batch.
    let index = CallIndex::new(&candidate);
    let mut repairs = Vec::with_capacity(policies.len());
    for (id, (approved, target, flow), known) in policies {
        let repair = repair_flow(&mut candidate, &index, id, target, flow, known).map_err(
            |mut errors| {
                for error in &mut errors {
                    error.parameter_flow_requirement.get_or_insert(id);
                }
                errors
            },
        )?;
        candidate.nodes.insert(id, approved.clone());
        repairs.push(repair);
    }
    validate(&candidate)?;
    *graph = candidate;
    Ok(repairs)
}

fn repair_flow(
    candidate: &mut Graph,
    index: &CallIndex,
    requirement: Id,
    target: Id,
    flow: &ParameterFlow,
    known: &BTreeSet<Id>,
) -> Outcome<Repair> {
    let current = index.scope(candidate, target, flow)?;
    let carriers = index.infer(candidate, &current, flow.previous);
    let Node::Parameter { name, .. } = &candidate.nodes[&flow.target_parameter] else {
        unreachable!("validated target parameter");
    };
    let mut context = BTreeMap::new();
    let mut relays = Vec::new();
    for (&function, slots) in &carriers {
        if index.is_public(function) && !current.sources.contains_key(&function) {
            return Err(failure(
                "parameter_crosses_public_boundary",
                function,
                "choose a source at this public boundary before repairing the flow",
            ));
        }
        if let Some(&(_, parameter)) = slots.first() {
            context.insert(function, parameter);
        } else if !known.contains(&function) {
            relays.push((function, relay_name(candidate, function, name)));
        } else {
            return Err(failure(
                "parameter_flow_no_carrier",
                function,
                "the existing relay needs an explicit decision about which parameter to forward",
            ));
        }
    }

    let mut edits = Vec::new();
    for (call, caller) in index.incoming(target) {
        let Some(slots) = carriers.get(&caller) else {
            continue;
        };
        let Node::Call { args, .. } = &candidate.nodes[&call] else {
            unreachable!("indexed calls are direct calls");
        };
        let argument = args[current.target_slot];
        let value = &candidate.nodes[&argument];
        if matches!(value, Node::Read {binding} if slots.iter().any(|&(_, parameter)| parameter == *binding))
        {
            continue;
        }
        if Literal::from_node(value) != Some(flow.previous) {
            return Err(failure(
                "parameter_previous_value_mismatch",
                argument,
                format!("call {call} needs an explicit decision about the target argument"),
            ));
        }
        edits.push((argument, caller));
    }

    let (forwarded, fallbacks) =
        add_relay_parameters(candidate, index, &mut context, &relays, flow.previous)?;
    for &(argument, caller) in &edits {
        candidate.nodes.insert(
            argument,
            Node::Read {
                binding: context[&caller],
            },
        );
    }
    Ok(Repair {
        requirement,
        added_parameters: relays.len(),
        forwarded_calls: forwarded,
        fallback_calls: fallbacks,
        target_calls: edits.len(),
    })
}

fn expected_policy(requirement: Id) -> crate::kernel::Failure {
    failure(
        "expected_retained_parameter_flow",
        requirement,
        "select an unchanged parameter flow requirement from the committed graph",
    )
}

fn relay_name(graph: &Graph, function: Id, base: &str) -> String {
    let params = parameters(graph, function).expect("validated relay");
    let mut result = base.to_owned();
    let mut suffix = 2usize;
    while params.iter().any(|id| {
        matches!(
            &graph.nodes[id], Node::Parameter {name, ..} if *name == result
        )
    }) {
        result = format!("{base}_{suffix}");
        suffix += 1;
    }
    result
}

fn add_relay_parameters(
    graph: &mut Graph,
    index: &CallIndex,
    context: &mut BTreeMap<Id, Id>,
    relays: &[(Id, String)],
    previous: Literal,
) -> Outcome<(usize, usize)> {
    for (function, name) in relays {
        let parameter = insert_node(
            graph,
            Node::Parameter {
                name: name.clone(),
                ty: previous.ty(),
            },
        )?;
        let Node::Function { params, .. } = graph.nodes.get_mut(function).unwrap() else {
            unreachable!("relay functions were validated");
        };
        params.push(parameter);
        context.insert(*function, parameter);
    }
    let (mut forwarded, mut fallbacks) = (0, 0);
    for (function, _) in relays {
        for (call, caller) in index.incoming(*function) {
            let value = if let Some(&binding) = context.get(&caller) {
                forwarded += 1;
                Node::Read { binding }
            } else {
                fallbacks += 1;
                previous.node()
            };
            let argument = insert_node(graph, value)?;
            let Node::Call { args, .. } = graph.nodes.get_mut(&call).unwrap() else {
                unreachable!("indexed calls are direct calls");
            };
            args.push(argument);
        }
    }
    Ok((forwarded, fallbacks))
}
