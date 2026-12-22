//! Carry an existing scalar parameter through calls to a selected operation.
use crate::{
    check::{
        parameter_flow::{CallIndex, Scope, parameters},
        validate, validate_transition,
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
    let known = approved_relays(base, &CallIndex::new(base), requirement)?;
    let (approved, target, flow) = retained_policy(graph, requirement)?;
    let mut candidate = graph.clone();
    suspend_flow(&mut candidate, requirement);
    validate(&candidate)?;
    let index = CallIndex::new(&candidate);
    let scope = index.scope(&candidate, target, flow)?;
    let report = repair_flow(
        &mut candidate,
        &index,
        requirement,
        target,
        flow,
        &scope,
        &known,
    )?;
    candidate.nodes.insert(requirement, approved.clone());
    validate(&candidate)?;
    *graph = candidate;
    Ok(report)
}

pub(crate) fn enforce_violations(graph: &mut Graph, base: &Graph) -> Outcome<Vec<Repair>> {
    let Err(diagnostics) = validate_transition(base, graph) else {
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
        known.insert(requirement, approved_relays(base, &index, requirement)?);
    }
    let (candidate, reports) = repair_flows(graph, known.iter().map(|(&id, relays)| (id, relays)))?;
    validate_transition(base, &candidate)?;
    *graph = candidate;
    Ok(reports)
}

pub(super) fn violated_requirements(diagnostics: &[Diagnostic]) -> Option<BTreeSet<Id>> {
    diagnostics
        .iter()
        .map(|diagnostic| match diagnostic.code {
            "parameter_flow_violation" => diagnostic.parameter_flow_requirement,
            _ => None,
        })
        .collect()
}

pub(super) fn approved_relays(
    graph: &Graph,
    index: &CallIndex,
    requirement: Id,
) -> Outcome<BTreeSet<Id>> {
    let (_, target, flow) = retained_policy(graph, requirement)?;
    Ok(index.scope(graph, target, flow)?.affected)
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

fn suspend_flow(graph: &mut Graph, id: Id) {
    let Node::Requirement { parameter_flow, .. } = graph.nodes.get_mut(&id).unwrap() else {
        unreachable!("selected an approved parameter flow");
    };
    *parameter_flow = None;
}

struct Replay<'a> {
    id: Id,
    approved: &'a Node,
    target: Id,
    flow: &'a ParameterFlow,
    scope: Scope,
    known: &'a BTreeSet<Id>,
}

fn upstream_first(replays: &mut [Replay<'_>]) {
    let targets: BTreeSet<_> = replays.iter().map(|replay| replay.target).collect();
    let mut waiting: BTreeMap<_, usize> = targets.iter().map(|&target| (target, 0)).collect();
    let mut downstream = BTreeMap::<Id, BTreeSet<Id>>::new();
    for replay in replays.iter() {
        for &relay in replay.scope.affected.intersection(&targets) {
            // An upstream repair can replace an incoming fallback literal.
            // Inspect carrier slots only after those arguments have settled.
            if !replay.scope.sources.contains_key(&relay)
                && downstream.entry(relay).or_default().insert(replay.target)
            {
                *waiting.get_mut(&replay.target).unwrap() += 1;
            }
        }
    }
    let mut ready: BTreeSet<_> = targets
        .into_iter()
        .filter(|target| waiting[target] == 0)
        .collect();
    let mut order = BTreeMap::new();
    while let Some(target) = ready.pop_first() {
        order.insert(target, order.len());
        for next in downstream.remove(&target).into_iter().flatten() {
            let count = waiting.get_mut(&next).unwrap();
            *count -= 1;
            if *count == 0 {
                ready.insert(next);
            }
        }
    }
    // Recursive dependencies keep their input order, retry deferred repairs,
    // and are still checked together before the candidate can be accepted.
    replays.sort_by_key(|replay| order.get(&replay.target).copied().unwrap_or(usize::MAX));
}

pub(super) fn repair_flows<'a>(
    graph: &Graph,
    flows: impl IntoIterator<Item = (Id, &'a BTreeSet<Id>)>,
) -> Outcome<(Graph, Vec<Repair>)> {
    let policies: Vec<_> = flows
        .into_iter()
        .map(|(id, known)| retained_policy(graph, id).map(|policy| (id, policy, known)))
        .collect::<Outcome<_>>()?;
    let mut candidate = graph.clone();
    // Each violated policy is checked again after all repairs have been tried.
    // Other requirements stay in force throughout structural validation.
    for &(id, _, _) in &policies {
        suspend_flow(&mut candidate, id);
    }
    validate(&candidate)?;
    // Adding parameters and replacing literals with reads preserves the
    // direct call edges and public boundaries throughout the batch.
    let index = CallIndex::new(&candidate);
    let mut pending: Vec<_> = policies
        .into_iter()
        .map(|(id, (approved, target, flow), known)| {
            Ok(Replay {
                id,
                approved,
                target,
                flow,
                scope: index.scope(&candidate, target, flow)?,
                known,
            })
        })
        .collect::<Outcome<_>>()?;
    upstream_first(&mut pending);
    let mut repairs = Vec::with_capacity(pending.len());
    while !pending.is_empty() {
        let remaining = pending.len();
        let mut deferred = Vec::new();
        let mut blocked = Vec::new();
        for replay in pending {
            let Replay {
                id,
                approved,
                target,
                flow,
                ref scope,
                known,
            } = replay;
            match repair_flow(&mut candidate, &index, id, target, flow, scope, known) {
                Ok(report) => {
                    candidate.nodes.insert(id, approved.clone());
                    if report.added_parameters != 0 || report.target_calls != 0 {
                        repairs.push(report);
                    }
                }
                Err(mut errors) => {
                    for error in &mut errors {
                        error.parameter_flow_requirement = Some(id);
                    }
                    // These checks run before mutation. Another flow may restore the
                    // argument that supplies the missing carrier in this flow.
                    if errors.iter().any(|error| {
                        !matches!(
                            error.code,
                            "parameter_flow_no_carrier" | "parameter_previous_value_mismatch"
                        )
                    }) {
                        return Err(errors);
                    }
                    deferred.push(replay);
                    blocked.extend(errors);
                }
            }
        }
        if deferred.len() == remaining {
            return Err(blocked);
        }
        pending = deferred;
    }
    validate(&candidate)?;
    repairs.sort_by_key(|report| report.requirement);
    Ok((candidate, repairs))
}

fn repair_flow(
    candidate: &mut Graph,
    index: &CallIndex,
    requirement: Id,
    target: Id,
    flow: &ParameterFlow,
    current: &Scope,
    known: &BTreeSet<Id>,
) -> Outcome<Repair> {
    let carriers = index.infer(candidate, current, flow.previous);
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
