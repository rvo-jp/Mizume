//! Carry an existing scalar parameter through calls to a selected operation.
mod holes;

use crate::{
    check::{
        parameter_flow::{
            CallIndex, PlannedArguments, RelayBindings, Scope, call_argument, parameters,
        },
        validate, validate_transition,
    },
    diagnostic::Diagnostic,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Literal, Node, ParameterFlow, ParameterSource},
};
use serde::{Deserialize, Serialize};
use std::{
    cell::OnceCell,
    collections::{BTreeMap, BTreeSet},
};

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
        let (forwarded, fallbacks) = add_relay_parameters(
            &mut candidate,
            &index,
            &mut context,
            &relays,
            self.previous,
            |_, _| {},
        )?;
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
    let has_holes = has_holes(graph);
    let known = approved_relays(base, &CallIndex::new(base), requirement, has_holes)?;
    let (approved, target, flow) = retained_policy(graph, requirement)?;
    let mut candidate = graph.clone();
    suspend_flow(&mut candidate, requirement);
    validate(&candidate)?;
    let index = CallIndex::new(&candidate);
    let scope = index.scope(&candidate, target, flow)?;
    let replay = Replay {
        id: requirement,
        approved,
        target,
        flow,
        scope,
        known: &known,
    };
    let flows = std::slice::from_ref(&replay);
    let mut pending = has_holes.then(|| holes::DeferredArguments::new(&candidate, &index, flows));
    let mut report = replay.repair(&mut candidate, &index, &[], pending.as_mut())?;
    candidate.nodes.insert(requirement, approved.clone());
    if let Some(direct) = &pending {
        holes::complete(
            &mut candidate,
            &index,
            flows,
            direct,
            std::slice::from_mut(&mut report),
            validate,
        )?;
    } else {
        validate(&candidate)?;
    }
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
    let has_holes = has_holes(graph);
    let known = known_from_base(graph, base, requirements, has_holes)?;
    let (candidate, reports) = repair_flows(graph, base, &known, has_holes)?;
    *graph = candidate;
    Ok(reports)
}

pub(super) fn known_from_base(
    graph: &Graph,
    base: &Graph,
    requirements: BTreeSet<Id>,
    has_holes: bool,
) -> Outcome<BTreeMap<Id, RelayBindings>> {
    validate(base)?;
    let index = CallIndex::new(base);
    let mut known = BTreeMap::new();
    for requirement in requirements {
        if graph.nodes.get(&requirement) != base.nodes.get(&requirement) {
            return Err(expected_policy(requirement));
        }
        known.insert(
            requirement,
            approved_relays(base, &index, requirement, has_holes)?,
        );
    }
    Ok(known)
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
    has_holes: bool,
) -> Outcome<RelayBindings> {
    let (_, target, flow) = retained_policy(graph, requirement)?;
    let scope = index.scope(graph, target, flow)?;
    if !has_holes {
        return Ok(scope
            .affected
            .into_iter()
            .map(|relay| (relay, BTreeSet::new()))
            .collect());
    }
    Ok(index
        .infer(graph, &scope, flow.previous, None)
        .into_iter()
        .map(|(relay, slots)| {
            (
                relay,
                slots.into_iter().map(|(_, parameter)| parameter).collect(),
            )
        })
        .collect())
}

pub(super) fn has_holes(graph: &Graph) -> bool {
    graph
        .nodes
        .values()
        .any(|node| matches!(node, Node::Hole { .. }))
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
    known: &'a RelayBindings,
}

fn upstream_targets(replays: &[Replay<'_>]) -> BTreeMap<Id, BTreeSet<Id>> {
    let targets: BTreeSet<_> = replays.iter().map(|replay| replay.target).collect();
    let mut upstream = BTreeMap::<Id, BTreeSet<Id>>::new();
    for replay in replays {
        // Resolved sources don't infer their slots from incoming arguments.
        upstream.entry(replay.target).or_default().extend(
            replay
                .scope
                .affected
                .intersection(&targets)
                .copied()
                .filter(|relay| !replay.scope.sources.contains_key(relay)),
        );
    }
    upstream
}

pub(super) fn repair_flows(
    graph: &Graph,
    transition_from: &Graph,
    flows: &BTreeMap<Id, RelayBindings>,
    has_holes: bool,
) -> Outcome<(Graph, Vec<Repair>)> {
    let policies: Vec<_> = flows
        .iter()
        .map(|(&id, known)| retained_policy(graph, id).map(|policy| (id, policy, known)))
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
    let replays: Vec<_> = policies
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
    let upstream = upstream_targets(&replays);
    let mut deferred_arguments =
        has_holes.then(|| holes::DeferredArguments::new(&candidate, &index, &replays));
    let mut by_argument = BTreeMap::<_, Vec<_>>::new();
    for replay in &replays {
        by_argument
            .entry((replay.target, replay.scope.target_slot))
            .or_default()
            .push(replay);
    }
    let mut pending: Vec<_> = replays.iter().collect();
    let mut repairs = Vec::with_capacity(pending.len());
    while !pending.is_empty() {
        let remaining = pending.len();
        let targets: BTreeSet<_> = pending.iter().map(|replay| replay.target).collect();
        let ready: BTreeSet<_> = targets
            .iter()
            .copied()
            .filter(|target| upstream[target].is_disjoint(&targets))
            .collect();
        let mut deferred = Vec::new();
        let mut blocked = Vec::new();
        for replay in pending {
            // Wait for every condition that can change a relay's inputs. If a
            // cycle leaves no ready target, try the remaining repairs and
            // check the result as a whole before returning it.
            if !ready.is_empty() && !ready.contains(&replay.target) {
                deferred.push(replay);
                continue;
            }
            let peers = &by_argument[&(replay.target, replay.scope.target_slot)];
            match replay.repair(&mut candidate, &index, peers, deferred_arguments.as_mut()) {
                Ok(report) => {
                    candidate.nodes.insert(replay.id, replay.approved.clone());
                    repairs.push(report);
                }
                Err(mut errors) => {
                    for error in &mut errors {
                        error.parameter_flow_requirement = Some(replay.id);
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
    repairs.sort_by_key(|report| report.requirement);
    if let Some(deferred) = &deferred_arguments {
        holes::complete(
            &mut candidate,
            &index,
            &replays,
            deferred,
            &mut repairs,
            |graph| validate_transition(transition_from, graph).map(drop),
        )?;
    } else {
        validate_transition(transition_from, &candidate)?;
    }
    repairs.retain(|report| {
        report.added_parameters != 0
            || report.target_calls != 0
            || report.forwarded_calls != 0
            || report.fallback_calls != 0
    });
    Ok((candidate, repairs))
}

impl Replay<'_> {
    fn provisional<'a>(&'a self, direct: &'a BTreeSet<Id>) -> PlannedArguments<'a> {
        PlannedArguments {
            direct,
            relays: Some(self.known),
        }
    }

    fn repair(
        &self,
        candidate: &mut Graph,
        index: &CallIndex,
        peers: &[&Replay<'_>],
        mut deferred: Option<&mut holes::DeferredArguments>,
    ) -> Outcome<Repair> {
        let Self {
            id: requirement,
            target,
            flow,
            scope: current,
            known,
            ..
        } = self;
        let direct = deferred.as_ref().map(|deferred| &deferred.sites);
        let carriers = index.infer(
            candidate,
            current,
            flow.previous,
            direct.map(|sites| self.provisional(sites)),
        );
        let Node::Parameter { name, .. } = &candidate.nodes[&flow.target_parameter] else {
            unreachable!("validated target parameter");
        };
        let mut context = BTreeMap::new();
        let mut relays = Vec::new();
        let peer_carriers = OnceCell::new();
        for (&function, slots) in &carriers {
            if index.is_public(function) && !current.sources.contains_key(&function) {
                return Err(failure(
                    "parameter_crosses_public_boundary",
                    function,
                    "choose a source at this public boundary before repairing the flow",
                ));
            }
            if let Some(&first) = slots.first() {
                let mut selected = first;
                if slots.len() > 1 && peers.len() > 1 {
                    // Both direct calls and new relay arguments use this binding.
                    let related = peer_carriers.get_or_init(|| {
                        peers
                            .iter()
                            .filter(|peer| peer.id != *requirement)
                            .map(|peer| {
                                index.infer(
                                    candidate,
                                    &peer.scope,
                                    peer.flow.previous,
                                    direct.map(|sites| peer.provisional(sites)),
                                )
                            })
                            .collect::<Vec<_>>()
                    });
                    if let Some(&shared) = slots.iter().find(|&&(_, binding)| {
                        related.iter().all(|peer| {
                            peer.get(&function).is_none_or(|accepted| {
                                // A pending repair can still establish this
                                // peer's carriers. Check it after the batch.
                                accepted.is_empty()
                                    || accepted.iter().any(|&(_, parameter)| parameter == binding)
                            })
                        })
                    }) {
                        selected = shared;
                    }
                }
                let (_, parameter) = selected;
                context.insert(function, parameter);
            } else if !known.contains_key(&function) {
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
        for (call, caller) in index.incoming(*target) {
            let Some(slots) = carriers.get(&caller) else {
                continue;
            };
            let argument = call_argument(candidate, call, current.target_slot);
            let value = &candidate.nodes[&argument];
            if index
                .forwarded_binding(candidate, argument)
                .is_some_and(|binding| slots.iter().any(|&(_, parameter)| parameter == binding))
                || direct.is_some_and(|sites| sites.contains(&argument))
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

        let (forwarded, fallbacks) = add_relay_parameters(
            candidate,
            index,
            &mut context,
            &relays,
            flow.previous,
            |argument, caller| {
                if let Some(deferred) = &mut deferred {
                    deferred.record_generated(argument, *requirement, caller);
                }
            },
        )?;
        for &(argument, caller) in &edits {
            let binding = context[&caller];
            candidate.nodes.insert(argument, Node::Read { binding });
        }
        Ok(Repair {
            requirement: *requirement,
            added_parameters: relays.len(),
            forwarded_calls: forwarded,
            fallback_calls: fallbacks,
            target_calls: edits.len(),
        })
    }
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
    mut forwarded_argument: impl FnMut(Id, Id),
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
            let binding = context.get(&caller).copied();
            let value = if let Some(binding) = binding {
                forwarded += 1;
                Node::Read { binding }
            } else {
                fallbacks += 1;
                previous.node()
            };
            let argument = insert_node(graph, value)?;
            if binding.is_some() {
                forwarded_argument(argument, caller);
            }
            let Node::Call { args, .. } = graph.nodes.get_mut(&call).unwrap() else {
                unreachable!("indexed calls are direct calls");
            };
            args.push(argument);
        }
    }
    Ok((forwarded, fallbacks))
}
