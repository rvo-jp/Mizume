//! Check parameter forwarding across direct calls without pinning intermediate signatures.
use crate::{
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    model::{EdgeKind, Graph, Id, Literal, Node, ParameterFlow, Type},
};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) struct CallIndex {
    incoming: BTreeMap<Id, BTreeMap<Id, Id>>,
    outgoing: BTreeMap<Id, BTreeSet<Id>>,
    public: BTreeSet<Id>,
}

pub(crate) struct Scope {
    pub(crate) sources: BTreeMap<Id, Id>,
    pub(crate) affected: BTreeSet<Id>,
    pub(crate) target_slot: usize,
}

pub(crate) type RelayBindings = BTreeMap<Id, BTreeSet<Id>>;

pub(crate) struct ArgumentBindings {
    pub(crate) existing: BTreeSet<Id>,
    pub(crate) permits_new: bool,
}

#[derive(Clone, Copy)]
pub(crate) enum PlannedArguments<'a> {
    Repair {
        targets: &'a BTreeMap<Id, ArgumentBindings>,
        first_generated: Id,
        relays: &'a RelayBindings,
    },
    WithoutEdits(&'a BTreeSet<Id>),
    Optimistic(&'a BTreeSet<Id>),
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Origin {
    Parameter(Id),
    Literal(Literal),
}

impl CallIndex {
    pub(crate) fn new(graph: &Graph) -> Self {
        let incoming = graph.call_sites_matching(|_| true);
        let mut outgoing = BTreeMap::<Id, BTreeSet<Id>>::new();
        for (&target, sites) in &incoming {
            for &caller in sites.values() {
                outgoing.entry(caller).or_default().insert(target);
            }
        }
        let mut public: BTreeSet<_> = graph
            .function_memberships()
            .iter()
            .filter_map(|(&function, member)| member.exported.then_some(function))
            .collect();
        public.extend(graph.entry);
        Self {
            incoming,
            outgoing,
            public,
        }
    }

    pub(crate) fn incoming(&self, callee: Id) -> impl Iterator<Item = (Id, Id)> + '_ {
        self.incoming
            .get(&callee)
            .into_iter()
            .flatten()
            .map(|(&call, &caller)| (call, caller))
    }

    pub(crate) fn is_public(&self, function: Id) -> bool {
        self.public.contains(&function)
    }

    pub(crate) fn scope(&self, graph: &Graph, target: Id, flow: &ParameterFlow) -> Outcome<Scope> {
        let ty = flow.previous.ty();
        let target_slot = parameter_position(graph, target, flow.target_parameter, ty)?;
        if flow.sources.is_empty() {
            return Err(failure(
                "invalid_parameter_propagation",
                target,
                "provide one or more typed source functions",
            ));
        }
        let mut sources = BTreeMap::new();
        for source in &flow.sources {
            parameter_position(graph, source.function, source.parameter, ty)?;
            if source.function == target
                || sources.insert(source.function, source.parameter).is_some()
            {
                return Err(failure(
                    "invalid_parameter_source",
                    source.function,
                    "choose distinct source functions other than the target",
                ));
            }
        }

        let mut upstream = BTreeSet::from([target]);
        let mut pending = vec![target];
        while let Some(callee) = pending.pop() {
            for (_, caller) in self.incoming(callee) {
                if upstream.insert(caller) {
                    pending.push(caller);
                }
            }
        }
        if let Some(&source) = sources.keys().find(|source| !upstream.contains(source)) {
            return Err(failure(
                "no_parameter_path",
                source,
                format!("this source has no direct call path to {target}"),
            ));
        }
        let mut affected: BTreeSet<_> = sources.keys().copied().collect();
        let mut pending: Vec<_> = sources.keys().copied().collect();
        while let Some(caller) = pending.pop() {
            for &callee in self.outgoing.get(&caller).into_iter().flatten() {
                if callee != target && upstream.contains(&callee) && affected.insert(callee) {
                    pending.push(callee);
                }
            }
        }
        Ok(Scope {
            sources,
            affected,
            target_slot,
        })
    }

    pub(crate) fn check(
        &self,
        graph: &Graph,
        requirement: Id,
        targets: &[Id],
        flow: &ParameterFlow,
    ) -> Outcome<()> {
        let [target] = *targets else {
            return Err(failure(
                "invalid_parameter_flow",
                requirement,
                "a retained parameter flow needs one target function",
            ));
        };
        let scope = self.scope(graph, target, flow)?;
        if let Some(&boundary) = scope
            .affected
            .iter()
            .find(|id| self.is_public(**id) && !scope.sources.contains_key(id))
        {
            return Err(violation(
                requirement,
                boundary,
                format!(
                    "requirement {requirement} needs an explicit source at this public boundary"
                ),
            ));
        }
        let contexts = self.infer(graph, &scope, flow.previous, None);
        if let Some((&function, _)) = contexts.iter().find(|(_, slots)| slots.is_empty()) {
            return Err(violation(
                requirement,
                function,
                format!(
                    "requirement {requirement} needs a parameter with the selected value on each incoming path"
                ),
            ));
        }
        for (call, caller) in self.incoming(target) {
            let Some(slots) = contexts.get(&caller) else {
                continue;
            };
            let argument = call_argument(graph, call, scope.target_slot);
            if !reads_candidate(self.forwarded_binding(graph, argument), slots) {
                return Err(violation(
                    requirement,
                    argument,
                    format!("call {call} needs the forwarded value required by {requirement}"),
                ));
            }
        }
        Ok(())
    }

    pub(crate) fn infer(
        &self,
        graph: &Graph,
        scope: &Scope,
        previous: Literal,
        pending_arguments: Option<PlannedArguments<'_>>,
    ) -> BTreeMap<Id, Vec<(usize, Id)>> {
        let mut candidates = BTreeMap::new();
        for &function in &scope.affected {
            let slots = parameters(graph, function)
                .expect("the direct call graph was checked")
                .iter()
                .enumerate()
                .filter_map(|(slot, &id)| {
                    if let Some(&explicit) = scope.sources.get(&function) {
                        return (id == explicit).then_some((slot, id));
                    }
                    matches!(&graph.nodes[&id], Node::Parameter { ty, .. } if *ty == previous.ty())
                        .then_some((slot, id))
                })
                .collect::<Vec<_>>();
            candidates.insert(function, slots);
        }
        // Eliminate any slot that an incoming edge cannot carry. Roots are the
        // base cases, and the fixed point covers recursive relays by induction.
        let mut pending: BTreeSet<_> = scope
            .affected
            .iter()
            .copied()
            .filter(|function| !scope.sources.contains_key(function))
            .collect();
        while let Some(function) = pending.pop_first() {
            let before = &candidates[&function];
            let supported = before
                .iter()
                .copied()
                .filter(|&(slot, binding)| {
                    self.incoming(function).all(|(call, caller)| {
                        let argument = call_argument(graph, call, slot);
                        let forwarded = candidates.get(&caller);
                        let is_hole = matches!(graph.nodes[&argument],
                            Node::Hole { ty } if ty == previous.ty());
                        match pending_arguments {
                            Some(PlannedArguments::Repair {
                                targets,
                                first_generated,
                                relays,
                            }) => {
                                if let Some(allowed) = targets.get(&argument) {
                                    // A prospective input can serve several
                                    // flows only if they allow the same origin.
                                    return forwarded.is_some_and(|slots| {
                                        slots.iter().any(|&(_, binding)| {
                                            allowed.existing.contains(&binding)
                                                || (allowed.permits_new
                                                    && binding >= first_generated)
                                        }) || (slots.is_empty()
                                            && allowed.permits_new
                                            && !relays.contains_key(&caller))
                                    });
                                }
                                if is_hole
                                    && relays
                                        .get(&function)
                                        .is_some_and(|approved| approved.contains(&binding))
                                {
                                    return true;
                                }
                            }
                            Some(PlannedArguments::WithoutEdits(edits))
                                if edits.contains(&argument) =>
                            {
                                return false;
                            }
                            Some(PlannedArguments::Optimistic(forwards)) => {
                                // A planned forward cannot satisfy a default
                                // on an edge outside this flow's scope.
                                if forwards.contains(&argument) {
                                    return forwarded.is_some();
                                }
                                if is_hole {
                                    return true;
                                }
                            }
                            _ => {}
                        }
                        if let Some(forwarded) = forwarded {
                            reads_candidate(self.forwarded_binding(graph, argument), forwarded)
                        } else {
                            self.origin(graph, argument) == Some(Origin::Literal(previous))
                        }
                    })
                })
                .collect::<Vec<_>>();
            if supported.len() != before.len() {
                candidates.insert(function, supported);
                pending.extend(
                    self.outgoing
                        .get(&function)
                        .into_iter()
                        .flatten()
                        .copied()
                        .filter(|callee| {
                            scope.affected.contains(callee) && !scope.sources.contains_key(callee)
                        }),
                );
            }
        }
        candidates
    }

    pub(crate) fn forwarded_binding(&self, graph: &Graph, expression: Id) -> Option<Id> {
        match self.origin(graph, expression)? {
            Origin::Parameter(id) => Some(id),
            Origin::Literal(_) => None,
        }
    }

    fn origin(&self, graph: &Graph, mut expression: Id) -> Option<Origin> {
        // Local declarations are resolved by the checker before this query.
        // Alias chains keep the initializer's value only for unassigned lets.
        for _ in 0..graph.nodes.len() {
            let node = graph.nodes.get(&expression)?;
            let Node::Read { binding } = node else {
                return Literal::from_node(node).map(Origin::Literal);
            };
            match graph.nodes.get(binding)? {
                Node::Parameter { .. } => return Some(Origin::Parameter(*binding)),
                Node::Let { value, .. } => {
                    // A direct reference other than Read may use the local as
                    // a destination, such as an array write's status field.
                    // Use the graph's reference index so new such fields do
                    // not need a separate write rule in this proof.
                    if graph.incoming().to(*binding).iter().any(|edge| {
                        edge.kind != EdgeKind::Containment
                            && !matches!(graph.nodes[&edge.source], Node::Read { .. })
                    }) {
                        return None;
                    }
                    expression = *value;
                }
                _ => return None,
            }
        }
        None
    }
}

fn violation(requirement: Id, node: Id, message: String) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new("parameter_flow_violation", node, message);
    diagnostic.parameter_flow_requirement = Some(requirement);
    vec![diagnostic]
}

fn reads_candidate(binding: Option<Id>, slots: &[(usize, Id)]) -> bool {
    binding.is_some_and(|binding| slots.iter().any(|&(_, id)| id == binding))
}

pub(crate) fn call_argument(graph: &Graph, call: Id, slot: usize) -> Id {
    let Node::Call { args, .. } = &graph.nodes[&call] else {
        unreachable!("indexed call sites are direct calls");
    };
    args[slot]
}

pub(crate) fn check_current(graph: &Graph, diagnostics: &mut Vec<Diagnostic>) {
    let mut index = None;
    for (&id, node) in &graph.nodes {
        let Node::Requirement {
            retained,
            targets,
            parameter_flow: Some(flow),
            ..
        } = node
        else {
            continue;
        };
        let checked = if *retained {
            index
                .get_or_insert_with(|| CallIndex::new(graph))
                .check(graph, id, targets, flow)
        } else {
            Err(failure(
                "invalid_parameter_flow",
                id,
                "retain the parameter flow requirement",
            ))
        };
        if let Err(mut errors) = checked {
            for error in &mut errors {
                error.parameter_flow_requirement.get_or_insert(id);
            }
            diagnostics.extend(errors);
        }
    }
}

pub(crate) fn parameters(graph: &Graph, function: Id) -> Outcome<&[Id]> {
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
