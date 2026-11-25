use crate::{
    diagnostic::{Diagnostic, FileEffectEvidence},
    model::{FileEffect, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, VecDeque, btree_map::Entry};

#[derive(Clone, Copy, Ord, PartialOrd, Eq, PartialEq)]
enum Signal {
    Effect(FileEffect),
    Hole,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub(crate) struct EffectWitness {
    pub function: Id,
    pub operation: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub first_call: Option<Id>,
}

#[derive(Serialize)]
pub(crate) struct FunctionEffects {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub read: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub write: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pending: Option<EffectWitness>,
}

pub(crate) struct EffectIndex {
    witnesses: BTreeMap<(Id, Signal), EffectWitness>,
}

impl EffectIndex {
    /// A structurally validated graph has unique containment and resolved calls.
    /// Reverse propagation visits each call edge once per kind of evidence.
    pub(crate) fn build(graph: &Graph) -> Self {
        let mut callers = BTreeMap::<Id, Vec<(Id, Id)>>::new();
        let mut witnesses = BTreeMap::<_, EffectWitness>::new();
        for (&function, node) in &graph.nodes {
            let Node::Function { body, result, .. } = node else {
                continue;
            };
            let mut pending = vec![*body, *result];
            while let Some(id) = pending.pop() {
                let node = &graph.nodes[&id];
                match node {
                    Node::Call {
                        function: target, ..
                    } => {
                        callers.entry(*target).or_default().push((function, id));
                    }
                    node => {
                        if let Some(signal) = classify(node) {
                            let entry =
                                witnesses
                                    .entry((function, signal))
                                    .or_insert(EffectWitness {
                                        function,
                                        operation: id,
                                        first_call: None,
                                    });
                            entry.operation = entry.operation.min(id);
                        }
                    }
                }
                node.children(|child, _| pending.push(child));
            }
        }

        let mut wave = VecDeque::from_iter(witnesses.keys().copied());
        while let Some((callee, signal)) = wave.pop_front() {
            let origin = witnesses[&(callee, signal)];
            for &(caller, call) in callers.get(&callee).into_iter().flatten() {
                if let Entry::Vacant(slot) = witnesses.entry((caller, signal)) {
                    slot.insert(EffectWitness {
                        first_call: Some(call),
                        ..origin
                    });
                    wave.push_back((caller, signal));
                }
            }
        }
        Self { witnesses }
    }

    pub(crate) fn effect(&self, function: Id, kind: FileEffect) -> Option<EffectWitness> {
        self.witnesses
            .get(&(function, Signal::Effect(kind)))
            .copied()
    }

    pub(crate) fn report(&self, function: Id) -> FunctionEffects {
        FunctionEffects {
            read: self.effect(function, FileEffect::Read),
            write: self.effect(function, FileEffect::Write),
            pending: self.witnesses.get(&(function, Signal::Hole)).copied(),
        }
    }
}

#[derive(Debug, Serialize)]
pub(crate) struct PendingFileEffects {
    pub requirement: Id,
    pub target: Id,
    pub witness: EffectWitness,
}

pub(crate) fn check_requirements(
    graph: &Graph,
    diagnostics: &mut Vec<Diagnostic>,
) -> Vec<PendingFileEffects> {
    let contracts = graph.nodes.iter().filter_map(|(&requirement, node)| {
        if let Node::Requirement {
            allowed_file_effects: Some(allowed),
            targets,
            ..
        } = node
        {
            Some((requirement, targets, allowed))
        } else {
            None
        }
    });
    let mut contracts = contracts.peekable();
    if contracts.peek().is_none() {
        return Vec::new();
    }
    let index = EffectIndex::build(graph);
    let mut pending = Vec::new();
    for (requirement, targets, allowed) in contracts {
        let mut unresolved = None;
        let mut violation = None;
        for &target in targets {
            for effect in [FileEffect::Read, FileEffect::Write] {
                if !allowed.contains(&effect)
                    && let Some(witness) = index.effect(target, effect)
                {
                    violation = Some(FileEffectEvidence {
                        target,
                        effect,
                        witness,
                    });
                    break;
                }
            }
            if violation.is_some() {
                break;
            }
            if unresolved.is_none()
                && let Some(witness) = index.report(target).pending
            {
                unresolved = Some(PendingFileEffects {
                    requirement,
                    target,
                    witness,
                });
            }
        }
        if let Some(evidence) = violation {
            let mut diagnostic = Diagnostic::new(
                "file_effect_not_allowed",
                requirement,
                "a function may reach a file operation outside its saved policy",
            );
            diagnostic.file_effect = Some(evidence);
            diagnostics.push(diagnostic);
        } else if let Some(item) = unresolved {
            pending.push(item);
        }
    }
    pending
}

fn classify(node: &Node) -> Option<Signal> {
    match node {
        Node::ByteBuffer {
            source: Some(_), ..
        } => Some(Signal::Effect(FileEffect::Read)),
        Node::SaveBytes { .. } => Some(Signal::Effect(FileEffect::Write)),
        Node::Hole { .. } => Some(Signal::Hole),
        _ => None,
    }
}
