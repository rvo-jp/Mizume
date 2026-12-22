//! Conservatively check file effects under known Boolean arguments.
use super::{
    EffectIndex, EffectWitness, FilePolicyResult, MAX_GUARDED_WORK, Signal, assess_access,
    assess_file_policy, classify,
    paths::{FileUse, Origins, PathIndex},
    policy::ResolvedCondition,
};
use crate::{
    check::MAX_DEPTH,
    model::{FileEffect, FilePermission, Graph, Id, Node, Operator, Type},
};
use std::{
    collections::{BTreeMap, BTreeSet},
    rc::Rc,
};

// Facts are sorted by binding so equivalent call contexts share cache keys.
type Known = Option<Rc<[(Id, bool)]>>;

fn known_binding(known: &Known, binding: Id) -> Option<bool> {
    let known = known.as_deref()?;
    known
        .binary_search_by_key(&binding, |&(parameter, _)| parameter)
        .ok()
        .map(|at| known[at].1)
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
struct Frame {
    function: Id,
    known: Known,
    paths: BTreeMap<Id, Origins>,
}

impl Frame {
    fn translate(&self, local: Origins, remaining: &mut usize) -> Origins {
        let mut origins = Origins::new();
        for origin in local {
            if let Some(mapped) = origin.and_then(|parameter| self.paths.get(&parameter)) {
                if !spend(remaining, mapped.len()) {
                    break;
                }
                origins.extend(mapped);
            } else {
                if !spend(remaining, 1) {
                    break;
                }
                origins.insert(origin);
            }
        }
        origins
    }
}

#[derive(Clone)]
struct Visit {
    frame: Rc<Frame>,
    node: Id,
    first_call: Option<Id>,
}

impl Visit {
    fn witness(&self) -> EffectWitness {
        EffectWitness {
            function: self.frame.function,
            operation: self.node,
            first_call: self.first_call,
        }
    }
}

pub(super) fn assess(
    graph: &Graph,
    index: &EffectIndex,
    target: Id,
    condition: ResolvedCondition,
    allowed: &BTreeSet<FilePermission>,
) -> FilePolicyResult {
    if let Some(&witness) = index.entry_path_checks.get(&target)
        && let Some(Ok(publication)) = graph.nodes[&witness.operation].output_paths()
    {
        for parameter in publication.protect_inputs {
            if let outcome @ FilePolicyResult::Violated(_) =
                assess_access(target, FileEffect::Read, witness, allowed, || {
                    [FileUse {
                        parameter: Some(parameter),
                        witness,
                    }]
                })
            {
                return outcome;
            }
        }
    }
    // A linked library can have a constructor independent of the runtime branch.
    let mut unknown = (graph.entry == Some(target))
        .then(|| index.report(target).external_call)
        .flatten()
        .map(|witness| FilePolicyResult::Unknown {
            witness,
            effect: None,
            reason: "external_call",
        });
    let scoped = allowed
        .iter()
        .any(|permission| matches!(permission, FilePermission::Parameter { .. }));
    let mut values = GuardedValues::new(graph, index, scoped);
    let frame = Rc::new(Frame {
        function: target,
        known: Some(Rc::from([(condition.parameter, condition.equals)])),
        paths: BTreeMap::new(),
    });
    let mut functions = BTreeSet::from([Rc::clone(&frame)]);
    let mut pending = vec![Visit {
        frame,
        node: target,
        first_call: None,
    }];
    while let Some(step) = pending.pop() {
        if !spend(&mut values.remaining, 1) {
            return assess_file_policy(index, target, allowed);
        }
        let node = &graph.nodes[&step.node];
        for (signal, path) in classify(node) {
            match signal {
                Signal::Effect(effect) => {
                    let witness = step.witness();
                    let outcome = assess_access(target, effect, witness, allowed, || {
                        let path = path.expect("a file operation has a path");
                        let local = values.origins(&step.frame.known, path, 0);
                        step.frame
                            .translate(local, &mut values.remaining)
                            .into_iter()
                            .map(move |parameter| FileUse { parameter, witness })
                    });
                    if values.remaining == 0 {
                        return assess_file_policy(index, target, allowed);
                    }
                    match outcome {
                        FilePolicyResult::Satisfied => {}
                        outcome @ FilePolicyResult::Violated(_) => return outcome,
                        outcome @ FilePolicyResult::Unknown { .. } => {
                            unknown.get_or_insert(outcome);
                        }
                    }
                }
                Signal::ExternalCall => {
                    unknown.get_or_insert(FilePolicyResult::Unknown {
                        witness: step.witness(),
                        effect: None,
                        reason: "external_call",
                    });
                }
                Signal::Hole => {
                    unknown.get_or_insert(FilePolicyResult::Unknown {
                        witness: step.witness(),
                        effect: None,
                        reason: "hole",
                    });
                }
                _ => {}
            }
        }
        match node {
            Node::Call { function, args } => {
                let frame = Rc::new(values.callee(&step.frame, *function, args));
                if values.remaining == 0 {
                    return assess_file_policy(index, target, allowed);
                }
                if functions.insert(Rc::clone(&frame)) {
                    pending.push(Visit {
                        frame,
                        node: *function,
                        first_call: step.first_call.or(Some(step.node)),
                    });
                }
                node.children(|node, _| {
                    pending.push(Visit {
                        node,
                        ..step.clone()
                    })
                });
            }
            Node::If {
                condition,
                then_block: when_true,
                else_block: when_false,
            }
            | Node::IfValue {
                condition,
                when_true,
                when_false,
                ..
            } => match values.boolean(&step.frame.known, *condition) {
                Some(value) => {
                    let node = if value { *when_true } else { *when_false };
                    pending.push(Visit {
                        node,
                        ..step.clone()
                    });
                    pending.push(Visit {
                        node: *condition,
                        ..step
                    });
                }
                None => node.children(|node, _| {
                    pending.push(Visit {
                        node,
                        ..step.clone()
                    })
                }),
            },
            Node::While { condition, .. }
                if values.boolean(&step.frame.known, *condition) == Some(false) =>
            {
                pending.push(Visit {
                    node: *condition,
                    ..step
                });
            }
            _ => node.children(|node, _| {
                pending.push(Visit {
                    node,
                    ..step.clone()
                })
            }),
        }
    }
    unknown.unwrap_or(FilePolicyResult::Satisfied)
}

struct GuardedValues<'a> {
    graph: &'a Graph,
    paths: Option<&'a PathIndex>,
    index: &'a EffectIndex,
    assigned: &'a BTreeSet<Id>,
    constants: BTreeMap<(Known, Id), Option<bool>>,
    guarded_origins: BTreeMap<(Known, Id), Option<Origins>>,
    remaining: usize,
}

impl<'a> GuardedValues<'a> {
    fn new(graph: &'a Graph, index: &'a EffectIndex, scoped: bool) -> Self {
        let assigned = index.assigned.get_or_init(|| {
            let mut assigned = BTreeSet::new();
            for node in graph.nodes.values() {
                node.visit_possible_local_writes(|binding| {
                    assigned.insert(binding);
                });
            }
            assigned
        });
        Self {
            graph,
            index,
            paths: scoped.then(|| index.paths().expect("a scoped policy has path origins")),
            assigned,
            constants: BTreeMap::new(),
            guarded_origins: BTreeMap::new(),
            remaining: MAX_GUARDED_WORK,
        }
    }

    fn boolean(&mut self, known: &Known, id: Id) -> Option<bool> {
        known_boolean(self.graph, self.assigned, &mut self.constants, known, id, 0)
    }

    fn passed_booleans(&mut self, known: &Known, params: &[Id], args: &[Id]) -> Known {
        if !spend(&mut self.remaining, params.len()) {
            return None;
        }
        let mut facts = Vec::new();
        for (&parameter, &argument) in params.iter().zip(args) {
            if matches!(
                self.graph.nodes[&parameter],
                Node::Parameter { ty: Type::Bool, .. }
            ) && let Some(value) = self.boolean(known, argument)
            {
                facts.push((parameter, value));
            }
        }
        facts.sort_unstable_by_key(|&(parameter, _)| parameter);
        (!facts.is_empty()).then(|| facts.into())
    }

    fn callee(&mut self, caller: &Frame, function: Id, args: &[Id]) -> Frame {
        let Node::Function { params, .. } = &self.graph.nodes[&function] else {
            unreachable!("calls reference validated functions");
        };
        let known = self.passed_booleans(&caller.known, params, args);
        let mut paths = BTreeMap::new();
        if self.paths.is_some() {
            for (&parameter, &argument) in params.iter().zip(args) {
                if self.remaining == 0 {
                    break;
                }
                if matches!(
                    self.graph.nodes[&parameter],
                    Node::Parameter { ty: Type::Path, .. }
                ) {
                    let local = self.origins(&caller.known, argument, 0);
                    paths.insert(parameter, caller.translate(local, &mut self.remaining));
                }
            }
        }
        Frame {
            function,
            known,
            paths,
        }
    }

    fn origins(&mut self, known: &Known, id: Id, depth: usize) -> Origins {
        if !spend(&mut self.remaining, 1) {
            return Origins::new();
        }
        let key = (known.clone(), id);
        let paths = self.paths.expect("a scoped policy has path origins");
        if let Some(Some(cached)) = self.guarded_origins.get(&key) {
            return if spend(&mut self.remaining, cached.len()) {
                cached.clone()
            } else {
                Origins::new()
            };
        }
        if depth >= MAX_DEPTH || self.guarded_origins.contains_key(&key) {
            return self.unconditional_origins(paths, id);
        }
        // A recursive dependency can always use the unconditional origin bound.
        self.guarded_origins.insert(key.clone(), None);
        let result = match &self.graph.nodes[&id] {
            Node::PolicyPath { .. }
                if let Some((decision, params)) =
                    self.index.policy_paths.decision(self.graph, id) =>
            {
                let mut origins = Origins::new();
                let _ = decision.visit_bindings(
                    params,
                    &mut |guard| known_binding(known, guard),
                    &mut |binding| {
                        if !spend(&mut self.remaining, 1) {
                            return None;
                        }
                        origins.insert(Some(binding));
                        Some(())
                    },
                );
                origins
            }
            Node::IfValue {
                condition,
                when_true,
                when_false,
                ..
            } => match self.boolean(known, *condition) {
                Some(true) => self.origins(known, *when_true, depth + 1),
                Some(false) => self.origins(known, *when_false, depth + 1),
                None => self
                    .origins(known, *when_true, depth + 1)
                    .union(&self.origins(known, *when_false, depth + 1))
                    .copied()
                    .collect(),
            },
            Node::Read { binding }
                if !self.assigned.contains(binding)
                    && let Node::Let {
                        ty: Type::Path,
                        value,
                        ..
                    } = self.graph.nodes[binding] =>
            {
                self.origins(known, value, depth + 1)
            }
            Node::Call { function, args } => {
                let Node::Function { params, result, .. } = &self.graph.nodes[function] else {
                    unreachable!("calls reference validated functions");
                };
                let callee = self.passed_booleans(known, params, args);
                let mut mapped = Origins::new();
                for origin in self.origins(&callee, *result, depth + 1) {
                    if !spend(&mut self.remaining, 1) {
                        break;
                    }
                    if let Some(argument) = paths.argument_at_origin(origin, args) {
                        mapped.extend(self.origins(known, argument, depth + 1));
                    } else {
                        mapped.insert(None);
                    }
                }
                mapped
            }
            _ => self.unconditional_origins(paths, id),
        };
        if spend(&mut self.remaining, result.len()) {
            self.guarded_origins.insert(key, Some(result.clone()));
        }
        result
    }

    fn unconditional_origins(&mut self, paths: &PathIndex, id: Id) -> Origins {
        let origins: Origins = paths.origins(id).take(self.remaining).collect();
        spend(&mut self.remaining, origins.len());
        origins
    }
}

fn spend(remaining: &mut usize, work: usize) -> bool {
    *remaining = remaining.saturating_sub(work);
    *remaining != 0
}

fn known_boolean(
    graph: &Graph,
    assigned: &BTreeSet<Id>,
    constants: &mut BTreeMap<(Known, Id), Option<bool>>,
    known: &Known,
    node: Id,
    depth: usize,
) -> Option<bool> {
    let key = (known.clone(), node);
    if let Some(value) = constants.get(&key) {
        return *value;
    }
    if depth >= MAX_DEPTH || constants.len() >= MAX_GUARDED_WORK {
        return None;
    }
    let mut value = |id| known_boolean(graph, assigned, constants, known, id, depth + 1);
    let result = match graph.nodes[&node] {
        Node::Bool { value } => Some(value),
        Node::IfValue {
            condition,
            when_true,
            when_false,
            ..
        } => {
            let chosen = if value(condition)? {
                when_true
            } else {
                when_false
            };
            value(chosen)
        }

        Node::Read { binding } => {
            if let Some(value) = known_binding(known, binding) {
                return Some(value);
            }
            if assigned.contains(&binding) {
                return None;
            }
            match graph.nodes[&binding] {
                Node::Let { value: initial, .. } => value(initial),
                _ => None,
            }
        }
        Node::Binary {
            op: Operator::And,
            left,
            right,
        } => match (value(left), value(right)) {
            (Some(false), _) | (_, Some(false)) => Some(false),
            (Some(true), other) | (other, Some(true)) => other,
            _ => None,
        },
        Node::Binary {
            op: Operator::Or,
            left,
            right,
        } => match (value(left), value(right)) {
            (Some(true), _) | (_, Some(true)) => Some(true),
            (Some(false), other) | (other, Some(false)) => other,
            _ => None,
        },
        _ => None,
    };
    constants.insert(key, result);
    result
}
