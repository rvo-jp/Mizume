//! Select retained argument values before applying any of the changes.
use super::{Repair, Replay};
use crate::{
    check::parameter_flow::{
        ArgumentBindings, CallIndex, PlannedArguments, RelayBindings, call_argument,
    },
    diagnostic::Diagnostic,
    kernel::{Failure, Outcome, failure},
    model::{Graph, Id, Literal, Node},
};
use std::collections::{BTreeMap, BTreeSet};

// Forced assignments and walks along call edges do not spend this budget.
const ALTERNATIVE_LIMIT: usize = 256;

type Carriers = BTreeMap<Id, Vec<(usize, Id)>>;

struct Resolver<'a> {
    graph: &'a Graph,
    index: &'a CallIndex,
    flows: &'a [Replay<'a>],
    carriers: Vec<Carriers>,
    proven: Vec<Carriers>,
    deferred: &'a DeferredArguments,
    varying: BTreeSet<Id>,
    verify: &'a dyn Fn(&Graph) -> Outcome<()>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Argument {
    Forward(Id),
    Fallback(Literal),
}

#[derive(Clone, Copy)]
struct Use {
    flow: usize,
    caller: Id,
    kind: UseKind,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum UseKind {
    Target,
    Relay,
    ScopeOnly,
}

impl Use {
    fn demand(self, binding: Id) -> Demand {
        (
            self.flow,
            self.caller,
            binding,
            self.kind == UseKind::ScopeOnly,
        )
    }
}

#[derive(Clone)]
struct UnresolvedArgument {
    choices: Vec<Argument>,
    uses: Vec<Use>,
    assigned: Option<Argument>,
}

// A scope-only obligation checks a carrier without authorizing new writes.
type Demand = (usize, Id, Id, bool);

#[derive(Clone, Copy)]
enum Decision {
    Argument(Id),
    Relay(usize, Id),
}

#[derive(Clone, Copy)]
enum Selection {
    Argument(Id, Argument),
    Relay(usize, Id, Id),
}

#[derive(Clone, Default)]
struct Plan {
    pending: Vec<Demand>,
    visited: BTreeSet<Demand>,
    arguments: BTreeMap<Id, UnresolvedArgument>,
    unproven_relays: BTreeSet<(usize, Id)>,
}

pub(super) struct DeferredArguments {
    direct: BTreeMap<Id, ArgumentBindings>,
    first_generated: Id,
    generated: BTreeMap<Id, (Id, Id)>,
}

impl DeferredArguments {
    pub(super) fn new(graph: &Graph, index: &CallIndex, flows: &[Replay<'_>]) -> Self {
        let sites: Vec<Vec<_>> = flows
            .iter()
            .map(|replay| {
                index
                    .incoming(replay.target)
                    .filter_map(|(call, caller)| {
                        if !replay.scope.affected.contains(&caller) {
                            return None;
                        }
                        let id = call_argument(graph, call, replay.scope.target_slot);
                        let value = &graph.nodes[&id];
                        (matches!(value, Node::Hole { ty } if *ty == replay.flow.previous.ty())
                            || Literal::from_node(value) == Some(replay.flow.previous))
                        .then_some((id, caller))
                    })
                    .collect()
            })
            .collect();
        let forwards = sites.iter().flatten().map(|&(id, _)| id).collect();
        let mut direct = BTreeMap::<Id, ArgumentBindings>::new();
        for (replay, sites) in flows
            .iter()
            .zip(sites)
            .filter(|(_, sites)| !sites.is_empty())
        {
            // Ignore unknown inputs when bounding which existing bindings
            // can carry this flow. Adding parameters later cannot make an
            // incompatible, unchanged argument use a different binding.
            let possible = index.infer(
                graph,
                &replay.scope,
                replay.flow.previous,
                Some(PlannedArguments::Optimistic(&forwards)),
            );
            for (argument, caller) in sites {
                let existing: BTreeSet<_> = possible[&caller]
                    .iter()
                    .map(|&(_, binding)| binding)
                    .collect();
                let permits_new = !replay.scope.sources.contains_key(&caller);
                direct
                    .entry(argument)
                    .and_modify(|bounds| {
                        bounds.existing.retain(|id| existing.contains(id));
                        bounds.permits_new &= permits_new;
                    })
                    .or_insert(ArgumentBindings {
                        existing,
                        permits_new,
                    });
            }
        }
        Self {
            direct,
            first_generated: Id(graph.next_id),
            generated: BTreeMap::new(),
        }
    }

    pub(super) fn contains(&self, argument: Id) -> bool {
        self.direct.contains_key(&argument)
    }

    pub(super) fn provisional<'a>(&'a self, relays: &'a RelayBindings) -> PlannedArguments<'a> {
        PlannedArguments::Repair {
            targets: &self.direct,
            first_generated: self.first_generated,
            relays,
        }
    }

    pub(super) fn record_generated(&mut self, argument: Id, requirement: Id, caller: Id) {
        self.generated.insert(argument, (requirement, caller));
    }
}

pub(super) fn complete(
    graph: &mut Graph,
    index: &CallIndex,
    flows: &[Replay<'_>],
    deferred: &DeferredArguments,
    reports: &mut [Repair],
    verify: impl Fn(&Graph) -> Outcome<()>,
) -> Outcome<()> {
    let varying = deferred
        .direct
        .keys()
        .chain(deferred.generated.keys())
        .copied()
        .collect();
    let resolver = Resolver {
        graph,
        index,
        flows,
        carriers: flows
            .iter()
            .map(|replay| {
                index.infer(
                    graph,
                    &replay.scope,
                    replay.flow.previous,
                    Some(deferred.provisional(replay.known)),
                )
            })
            .collect(),
        proven: flows
            .iter()
            .map(|replay| {
                index.infer(
                    graph,
                    &replay.scope,
                    replay.flow.previous,
                    Some(PlannedArguments::WithoutEdits(&varying)),
                )
            })
            .collect(),
        deferred,
        varying,
        verify: &verify,
    };
    let initial = resolver.targets()?;
    let preferred = resolver
        .choose(initial.clone())
        .and_then(|plan| resolver.finish(plan));
    let (plan, checked) = match preferred {
        Ok(checked) => checked,
        Err(errors) if errors.iter().any(|issue| resolver.impossible_flow(issue)) => {
            return Err(errors);
        }
        Err(_) => {
            let mut budget = ALTERNATIVE_LIMIT;
            resolver.solve(initial, &mut budget)?
        }
    };
    for (id, argument) in plan.arguments {
        if deferred.generated.contains_key(&id) {
            // The signature change already counted its new argument.
            continue;
        }
        let value = argument
            .assigned
            .expect("each planned argument has a value");
        // A single edit can satisfy several flows. Count it once, at the
        // most direct use and where the source is defined when possible.
        let use_ = argument
            .uses
            .iter()
            .filter(|use_| use_.kind != UseKind::ScopeOnly)
            .min_by_key(|use_| {
                (
                    use_.kind != UseKind::Target,
                    !flows[use_.flow].scope.sources.contains_key(&use_.caller),
                    use_.flow,
                )
            })
            .unwrap();
        let report = &mut reports[use_.flow];
        if use_.kind == UseKind::Target {
            report.target_calls += 1;
        } else if matches!(value, Argument::Forward(_)) {
            report.forwarded_calls += 1;
        } else {
            report.fallback_calls += 1;
        }
    }
    *graph = checked;
    Ok(())
}

impl Resolver<'_> {
    fn impossible_flow(&self, issue: &Diagnostic) -> bool {
        if issue.code != "parameter_flow_violation" {
            return false;
        }
        let Some(Node::Requirement {
            targets,
            parameter_flow: Some(flow),
            ..
        }) = issue
            .parameter_flow_requirement
            .and_then(|id| self.graph.nodes.get(&id))
        else {
            return false;
        };
        let &[target] = targets.as_slice() else {
            return false;
        };
        let Ok(scope) = self.index.scope(self.graph, target, flow) else {
            return false;
        };
        // Allow any well-typed hole and any in-scope binding at an argument
        // that will forward. If even this cannot give the failing flow a
        // carrier, alternative assignments cannot repair the conflict.
        self.index
            .infer(
                self.graph,
                &scope,
                flow.previous,
                Some(PlannedArguments::Optimistic(&self.varying)),
            )
            .values()
            .any(Vec::is_empty)
    }

    fn targets(&self) -> Outcome<Plan> {
        let mut plan = Plan::default();
        for (flow, replay) in self.flows.iter().enumerate() {
            // An explicit source can replace the value before the target is
            // reached. The upstream relays still have to carry their source.
            plan.unproven_relays.extend(
                self.proven[flow]
                    .iter()
                    .filter_map(|(&relay, slots)| slots.is_empty().then_some((flow, relay))),
            );
            for (call, caller) in self.index.incoming(replay.target) {
                if !replay.scope.affected.contains(&caller) {
                    continue;
                }
                let id = call_argument(self.graph, call, replay.scope.target_slot);
                self.require_argument(
                    &mut plan,
                    id,
                    Use {
                        flow,
                        caller,
                        kind: UseKind::Target,
                    },
                )?;
            }
        }
        for (&argument, &(requirement, caller)) in &self.deferred.generated {
            let flow = self
                .flows
                .binary_search_by_key(&requirement, |replay| replay.id)
                .expect("a generated argument belongs to a replayed requirement");
            self.require_argument(
                &mut plan,
                argument,
                Use {
                    flow,
                    caller,
                    kind: UseKind::Relay,
                },
            )?;
        }
        Ok(plan)
    }

    fn require_argument(&self, plan: &mut Plan, id: Id, use_: Use) -> Outcome<()> {
        let flow = use_.flow;
        let callers = &self.carriers[flow];
        if self.varying.contains(&id) || matches!(self.graph.nodes[&id], Node::Hole { .. }) {
            let choices: Vec<_> = match callers.get(&use_.caller) {
                Some(slots) => slots
                    .iter()
                    .map(|&(_, binding)| Argument::Forward(binding))
                    .collect(),
                None => vec![Argument::Fallback(self.flows[flow].flow.previous)],
            };
            let argument = plan
                .arguments
                .entry(id)
                .or_insert_with(|| UnresolvedArgument {
                    choices: choices.clone(),
                    uses: Vec::new(),
                    assigned: None,
                });
            argument.choices.retain(|choice| choices.contains(choice));
            if argument.choices.is_empty()
                || argument
                    .assigned
                    .is_some_and(|value| !argument.choices.contains(&value))
            {
                return Err(self.conflict(id, flow));
            }
            if let Some(Argument::Forward(binding)) = argument.assigned {
                plan.pending.push(use_.demand(binding));
            }
            argument.uses.push(use_);
        } else if callers.contains_key(&use_.caller)
            && let Some(binding) = self.index.forwarded_binding(self.graph, id)
        {
            plan.pending.push(use_.demand(binding));
        }
        Ok(())
    }

    fn trace(&self, plan: &mut Plan) -> Outcome<()> {
        while let Some(demand @ (flow, relay, binding, scope_only)) = plan.pending.pop() {
            let replay = &self.flows[flow];
            if !plan.visited.insert(demand) {
                continue;
            }
            let Some(&(slot, _)) = self.carriers[flow]
                .get(&relay)
                .and_then(|slots| slots.iter().find(|&&(_, id)| id == binding))
            else {
                return Err(self.conflict(binding, flow));
            };
            plan.unproven_relays.remove(&(flow, relay));
            if replay.scope.sources.contains_key(&relay) {
                continue;
            }
            for (call, caller) in self.index.incoming(relay) {
                let id = call_argument(self.graph, call, slot);
                self.require_argument(
                    plan,
                    id,
                    Use {
                        flow,
                        caller,
                        kind: if scope_only {
                            UseKind::ScopeOnly
                        } else {
                            UseKind::Relay
                        },
                    },
                )?;
            }
        }
        Ok(())
    }

    fn advance(&self, plan: &mut Plan) -> Outcome<Option<Decision>> {
        loop {
            self.trace(plan)?;
            let mut forced = Vec::new();
            let mut next: Option<(Decision, (bool, usize))> = None;
            let mut consider = |decision, priority| {
                if next.is_none_or(|(_, current)| priority < current) {
                    next = Some((decision, priority));
                }
            };
            for &(flow, relay) in &plan.unproven_relays {
                match self.carriers[flow][&relay].as_slice() {
                    [] => return Err(self.conflict(relay, flow)),
                    &[(_, binding)] => forced.push(Selection::Relay(flow, relay, binding)),
                    slots => consider(Decision::Relay(flow, relay), (false, slots.len())),
                }
            }
            for (&id, argument) in plan
                .arguments
                .iter()
                .filter(|(_, argument)| argument.assigned.is_none())
            {
                if let &[only] = argument.choices.as_slice() {
                    forced.push(Selection::Argument(id, only));
                } else {
                    consider(
                        Decision::Argument(id),
                        (self.established(argument).is_some(), argument.choices.len()),
                    );
                }
            }
            if forced.is_empty() {
                return Ok(next.map(|(decision, _)| decision));
            }
            for selection in forced {
                plan.select(selection);
            }
        }
    }

    fn established(&self, argument: &UnresolvedArgument) -> Option<Argument> {
        argument
            .choices
            .iter()
            .copied()
            .find(|&choice| match choice {
                Argument::Fallback(_) => true,
                Argument::Forward(binding) => argument.uses.iter().all(|use_| {
                    self.proven[use_.flow]
                        .get(&use_.caller)
                        .is_some_and(|slots| {
                            slots.iter().any(|&(_, parameter)| parameter == binding)
                        })
                }),
            })
    }

    fn preferred(&self, argument: &UnresolvedArgument) -> Argument {
        self.established(argument).unwrap_or(argument.choices[0])
    }

    fn options(&self, plan: &Plan, decision: Decision) -> Vec<Selection> {
        match decision {
            Decision::Argument(id) => {
                let argument = &plan.arguments[&id];
                let preferred = self.preferred(argument);
                std::iter::once(preferred)
                    .chain(
                        argument
                            .choices
                            .iter()
                            .copied()
                            .filter(|&choice| choice != preferred),
                    )
                    .map(|choice| Selection::Argument(id, choice))
                    .collect()
            }
            Decision::Relay(flow, relay) => self.carriers[flow][&relay]
                .iter()
                .map(|&(_, binding)| Selection::Relay(flow, relay, binding))
                .collect(),
        }
    }

    fn choose(&self, mut plan: Plan) -> Outcome<Plan> {
        // Most choices have no conflicting downstream use. Try a complete
        // plan without copying state for every potential alternative.
        while let Some(decision) = self.advance(&mut plan)? {
            match decision {
                Decision::Argument(id) if self.established(&plan.arguments[&id]).is_some() => {
                    // No unproven relay or argument is left ahead of this one.
                    // These witnesses are valid without changing any pending
                    // argument, so the greedy pass can choose them together.
                    let independent: Vec<_> = plan
                        .arguments
                        .iter()
                        .filter(|(_, argument)| argument.assigned.is_none())
                        .filter_map(|(&id, argument)| {
                            self.established(argument)
                                .map(|value| Selection::Argument(id, value))
                        })
                        .collect();
                    for selection in independent {
                        plan.select(selection);
                    }
                }
                Decision::Argument(id) => {
                    let value = plan.arguments[&id].choices[0];
                    plan.select(Selection::Argument(id, value));
                }
                Decision::Relay(flow, relay) => {
                    let binding = self.carriers[flow][&relay][0].1;
                    plan.select(Selection::Relay(flow, relay, binding));
                }
            }
        }
        Ok(plan)
    }

    fn finish(&self, plan: Plan) -> Outcome<(Plan, Graph)> {
        let mut trial = self.graph.clone();
        for (&id, argument) in &plan.arguments {
            if argument
                .uses
                .iter()
                .all(|use_| use_.kind == UseKind::ScopeOnly)
            {
                return Err(self.diagnostic(
                    "parameter_flow_no_carrier",
                    id,
                    argument.uses[0].flow,
                    "choose an argument for this relay: its value does not reach a governed target",
                ));
            }
            let node = match argument
                .assigned
                .expect("each planned argument has a value")
            {
                Argument::Forward(binding) => Node::Read { binding },
                Argument::Fallback(value) => value.node(),
            };
            trial.nodes.insert(id, node);
        }
        (self.verify)(&trial)?;
        Ok((plan, trial))
    }

    fn solve(&self, mut plan: Plan, budget: &mut usize) -> Outcome<(Plan, Graph)> {
        let Some(decision) = self.advance(&mut plan)? else {
            return self.finish(plan);
        };
        // Different bindings can introduce different upstream obligations.
        // Explore only choices already admitted by every known use.
        let mut first_error = None;
        let options = self.options(&plan, decision);
        for &selection in &options {
            if *budget == 0 {
                let (node, flow) = match decision {
                    Decision::Argument(id) => (id, plan.arguments[&id].uses[0].flow),
                    Decision::Relay(flow, relay) => (relay, flow),
                };
                return Err(self.diagnostic(
                    "argument_hole_search_exhausted",
                    node,
                    flow,
                    "choose the value to forward through this argument or relay to resolve the remaining alternatives",
                ));
            }
            *budget -= 1;
            let mut trial = plan.clone();
            trial.select(selection);
            match self
                .choose(trial)
                .and_then(|candidate| self.finish(candidate))
            {
                Ok(complete) => return Ok(complete),
                Err(errors) => {
                    first_error.get_or_insert(errors);
                }
            }
        }
        for selection in options {
            let mut trial = plan.clone();
            trial.select(selection);
            match self.solve(trial, budget) {
                Ok(complete) => return Ok(complete),
                Err(errors) if errors[0].code == "argument_hole_search_exhausted" => {
                    return Err(errors);
                }
                Err(errors) => {
                    first_error.get_or_insert(errors);
                }
            }
        }
        Err(first_error.expect("every planned argument has an available choice"))
    }

    fn conflict(&self, node: Id, flow: usize) -> Failure {
        self.diagnostic(
            "parameter_flow_no_carrier",
            node,
            flow,
            "no approved binding or fallback satisfies the overlapping argument flows",
        )
    }

    fn diagnostic(&self, code: &'static str, node: Id, flow: usize, message: &str) -> Failure {
        let node = if self.deferred.generated.contains_key(&node) {
            self.graph.incoming().parent(node).unwrap_or(node)
        } else {
            node
        };
        let mut errors = failure(code, node, message);
        errors[0].parameter_flow_requirement = Some(self.flows[flow].id);
        errors
    }
}

impl Plan {
    fn select(&mut self, choice: Selection) {
        let (id, value) = match choice {
            Selection::Argument(id, value) => (id, value),
            Selection::Relay(flow, relay, binding) => {
                self.pending.push((flow, relay, binding, true));
                return;
            }
        };
        let argument = self.arguments.get_mut(&id).unwrap();
        argument.assigned = Some(value);
        if let Argument::Forward(binding) = value {
            self.pending
                .extend(argument.uses.iter().map(|use_| use_.demand(binding)));
        }
    }
}
