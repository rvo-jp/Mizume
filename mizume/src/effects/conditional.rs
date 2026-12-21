//! Conservatively check file effects under one known Boolean argument.
use super::{EffectIndex, EffectWitness, FilePolicyResult, Signal, assess_file_policy, classify};
use crate::{
    diagnostic::FileEffectEvidence,
    model::{
        BooleanCondition, ConditionalFileEffects, FileEffect, FilePermission, Graph, Id, Node,
        Operator, Type,
    },
};
use std::collections::{BTreeMap, BTreeSet};

const MAX_BRANCH_EXPRESSION_DEPTH: usize = 64;
const MAX_VISITS: usize = 200_000;

type Known = Option<(Id, bool)>;

#[derive(Clone, Copy)]
struct Visit {
    function: Id,
    node: Id,
    known: Known,
    first_call: Option<Id>,
}

impl Visit {
    fn witness(self) -> EffectWitness {
        EffectWitness {
            function: self.function,
            operation: self.node,
            first_call: self.first_call,
        }
    }
}

pub(super) fn valid_target(graph: &Graph, targets: &[Id], condition: BooleanCondition) -> bool {
    let [target] = targets else {
        return false;
    };
    matches!(graph.nodes.get(target), Some(Node::Function { params, .. })
        if params.contains(&condition.parameter))
        && matches!(
            graph.nodes.get(&condition.parameter),
            Some(Node::Parameter { ty: Type::Bool, .. })
        )
}

pub(super) fn assess(
    graph: &Graph,
    index: &EffectIndex,
    target: Id,
    rule: &ConditionalFileEffects,
) -> FilePolicyResult {
    if !rule.allow.contains(&FileEffect::Read)
        && let Some(&witness) = index.entry_path_checks.get(&target)
        && matches!(&graph.nodes[&witness.operation],
            Node::Requirement { publish_output_on_success: Some(publication), .. }
            if publication.path_checks().is_some_and(|(inputs, _)| !inputs.is_empty()))
    {
        return FilePolicyResult::Violated(FileEffectEvidence {
            target,
            effect: FileEffect::Read,
            witness,
            parameter: None,
        });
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
    let assigned = index.assigned.get_or_init(|| {
        graph
            .nodes
            .values()
            .filter_map(|node| match node {
                Node::Set { binding, .. } => Some(*binding),
                _ => None,
            })
            .collect()
    });
    let known = Some((rule.when.parameter, rule.when.equals));
    let mut functions = BTreeSet::from([(target, known)]);
    let mut pending = vec![Visit {
        function: target,
        node: target,
        known,
        first_call: None,
    }];
    let mut visits = 0;
    let mut constants = BTreeMap::new();
    while let Some(step) = pending.pop() {
        visits += 1;
        if visits > MAX_VISITS {
            let allowed = rule
                .allow
                .iter()
                .copied()
                .map(FilePermission::Any)
                .collect();
            return assess_file_policy(index, target, &allowed);
        }
        let node = &graph.nodes[&step.node];
        for (signal, _) in classify(node) {
            match signal {
                Signal::Effect(effect) if !rule.allow.contains(&effect) => {
                    return FilePolicyResult::Violated(FileEffectEvidence {
                        target,
                        effect,
                        witness: step.witness(),
                        parameter: None,
                    });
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
        let mut value = |id| known_boolean(graph, assigned, &mut constants, step.known, id, 0);
        match node {
            Node::Call { function, args } => {
                let Node::Function { params, .. } = &graph.nodes[function] else {
                    unreachable!("calls reference validated functions");
                };
                // One known parameter suffices to split the common dispatch case.
                // Forgetting other known arguments only widens the effect estimate.
                let known = params
                    .iter()
                    .zip(args)
                    .find_map(|(&param, &arg)| value(arg).map(|value| (param, value)));
                if functions.insert((*function, known)) {
                    pending.push(Visit {
                        function: *function,
                        node: *function,
                        known,
                        first_call: step.first_call.or(Some(step.node)),
                    });
                }
                node.children(|node, _| pending.push(Visit { node, ..step }));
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
            } => match value(*condition) {
                Some(value) => {
                    let node = if value { *when_true } else { *when_false };
                    pending.push(Visit { node, ..step });
                    pending.push(Visit {
                        node: *condition,
                        ..step
                    });
                }
                None => node.children(|node, _| pending.push(Visit { node, ..step })),
            },
            Node::While { condition, .. } if value(*condition) == Some(false) => {
                pending.push(Visit {
                    node: *condition,
                    ..step
                });
            }
            _ => node.children(|node, _| pending.push(Visit { node, ..step })),
        }
    }
    unknown.unwrap_or(FilePolicyResult::Satisfied)
}

fn known_boolean(
    graph: &Graph,
    assigned: &BTreeSet<Id>,
    constants: &mut BTreeMap<(Known, Id), Option<bool>>,
    known: Known,
    node: Id,
    depth: usize,
) -> Option<bool> {
    let key = (known, node);
    if let Some(value) = constants.get(&key) {
        return *value;
    }
    if depth >= MAX_BRANCH_EXPRESSION_DEPTH || constants.len() >= MAX_VISITS {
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
            if let Some((parameter, value)) = known
                && binding == parameter
            {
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
