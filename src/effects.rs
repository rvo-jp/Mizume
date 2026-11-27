mod paths;
pub(crate) mod routing;

use crate::{
    diagnostic::{Diagnostic, FileEffectEvidence},
    model::{FileEffect, FilePermission, Graph, Id, Node},
};
use paths::{Operation, PathIndex};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque, btree_map::Entry};

#[derive(Clone, Copy, Ord, PartialOrd, Eq, PartialEq)]
enum Signal {
    Effect(FileEffect),
    OutputWrite,
    ExternalCall,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub external_call: Option<EffectWitness>,
}

pub(crate) struct EffectIndex {
    witnesses: BTreeMap<(Id, Signal), EffectWitness>,
    callers: BTreeMap<Id, Vec<(Id, Id)>>,
    pub(crate) paths: Option<PathIndex>,
}

impl EffectIndex {
    pub(crate) fn for_policies<'a>(
        graph: &Graph,
        policies: impl Iterator<Item = &'a BTreeSet<FilePermission>>,
    ) -> Option<Self> {
        let mut policies = policies.peekable();
        policies.peek()?;
        let include_paths = policies.any(|allowed| {
            allowed
                .iter()
                .any(|permission| matches!(permission, FilePermission::Parameter { .. }))
        });
        Some(Self::build(graph, include_paths))
    }

    /// A structurally validated graph has unique containment and resolved calls.
    /// Reverse propagation visits each call edge once per kind of evidence.
    pub(crate) fn build(graph: &Graph, include_paths: bool) -> Self {
        let mut callers = BTreeMap::<Id, Vec<(Id, Id)>>::new();
        let mut witnesses = BTreeMap::<_, EffectWitness>::new();
        let mut operations = Vec::new();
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
                        if let Some((signal, path)) = classify(node) {
                            let witness = EffectWitness {
                                function,
                                operation: id,
                                first_call: None,
                            };
                            let entry = witnesses.entry((function, signal)).or_insert(witness);
                            entry.operation = entry.operation.min(id);
                            if include_paths
                                && let (Signal::Effect(kind), Some(path)) = (signal, path)
                            {
                                operations.push(Operation {
                                    kind,
                                    path,
                                    witness,
                                });
                            }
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
        let paths = include_paths.then(|| PathIndex::build(graph, &callers, operations));
        Self {
            witnesses,
            callers,
            paths,
        }
    }

    /// Return the selected functions and every transitive caller.
    pub(crate) fn caller_closure(&self, targets: impl IntoIterator<Item = Id>) -> BTreeSet<Id> {
        let mut affected: BTreeSet<_> = targets.into_iter().collect();
        let mut pending: Vec<_> = affected.iter().copied().collect();
        while let Some(function) = pending.pop() {
            for &(caller, _) in self.callers.get(&function).into_iter().flatten() {
                if affected.insert(caller) {
                    pending.push(caller);
                }
            }
        }
        affected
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
            external_call: self
                .witnesses
                .get(&(function, Signal::ExternalCall))
                .copied(),
        }
    }

    pub(crate) fn writes_output(&self, function: Id) -> bool {
        self.witnesses
            .contains_key(&(function, Signal::OutputWrite))
    }

    pub(crate) fn is_pure(&self, function: Id) -> bool {
        let report = self.report(function);
        report.read.is_none()
            && report.write.is_none()
            && report.pending.is_none()
            && report.external_call.is_none()
            && !self.writes_output(function)
    }
}

#[derive(Debug, Serialize)]
pub(crate) struct PendingFileEffects {
    pub requirement: Id,
    pub target: Id,
    pub witness: EffectWitness,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub effect: Option<FileEffect>,
}

pub(crate) fn check_requirements(
    graph: &Graph,
    diagnostics: &mut Vec<Diagnostic>,
) -> Vec<PendingFileEffects> {
    let contracts: Vec<_> = graph
        .nodes
        .iter()
        .filter_map(|(&requirement, node)| {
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
        })
        .collect();
    let Some(index) =
        EffectIndex::for_policies(graph, contracts.iter().map(|(_, _, allowed)| *allowed))
    else {
        return Vec::new();
    };
    contracts
        .into_iter()
        .filter_map(|(requirement, targets, allowed)| {
            check_requirement(&index, requirement, targets, allowed, diagnostics)
        })
        .collect()
}

pub(crate) enum FilePolicyResult {
    Satisfied,
    Violated(FileEffectEvidence),
    Unknown {
        witness: EffectWitness,
        effect: Option<FileEffect>,
        reason: &'static str,
    },
}

pub(crate) fn assess_file_policy(
    index: &EffectIndex,
    target: Id,
    allowed: &BTreeSet<FilePermission>,
) -> FilePolicyResult {
    use FilePolicyResult::*;
    let mut unresolved = None;
    for effect in [FileEffect::Read, FileEffect::Write] {
        let Some(witness) = index.effect(target, effect) else {
            continue;
        };
        if allowed.contains(&FilePermission::Any(effect)) {
            continue;
        }
        let scoped = allowed.iter().any(|permission| {
            matches!(permission, FilePermission::Parameter { effect: kind, .. } if *kind == effect)
        });
        if !scoped {
            return Violated(FileEffectEvidence {
                target,
                effect,
                witness,
                parameter: None,
            });
        }
        let paths = index
            .paths
            .as_ref()
            .expect("some policy scopes an effect by path");
        for site in paths.uses(target, effect) {
            if let Some(parameter) = site.parameter {
                if !allowed.contains(&FilePermission::Parameter { effect, parameter }) {
                    return Violated(FileEffectEvidence {
                        target,
                        effect,
                        witness: site.witness,
                        parameter: Some(parameter),
                    });
                }
            } else if unresolved.is_none() {
                unresolved = Some(Unknown {
                    witness: site.witness,
                    effect: Some(effect),
                    reason: "path_origin",
                });
            }
        }
    }
    let report = index.report(target);
    unresolved
        .or_else(|| {
            report
                .external_call
                .map(|witness| (witness, "external_call"))
                .or_else(|| report.pending.map(|witness| (witness, "hole")))
                .map(|(witness, reason)| Unknown {
                    witness,
                    effect: None,
                    reason,
                })
        })
        .unwrap_or(Satisfied)
}

pub(crate) fn check_requirement(
    index: &EffectIndex,
    requirement: Id,
    targets: &[Id],
    allowed: &BTreeSet<FilePermission>,
    diagnostics: &mut Vec<Diagnostic>,
) -> Option<PendingFileEffects> {
    let mut unresolved = None;
    for &target in targets {
        match assess_file_policy(index, target, allowed) {
            FilePolicyResult::Satisfied => {}
            FilePolicyResult::Unknown {
                witness, effect, ..
            } => {
                unresolved.get_or_insert(PendingFileEffects {
                    requirement,
                    target,
                    witness,
                    effect,
                });
            }
            FilePolicyResult::Violated(evidence) => {
                let (code, message) = if evidence.parameter.is_some() {
                    (
                        "file_path_not_allowed",
                        "a file operation may use an argument outside its saved policy",
                    )
                } else {
                    (
                        "file_effect_not_allowed",
                        "a function may reach a file operation outside its saved policy",
                    )
                };
                let mut diagnostic = Diagnostic::new(code, requirement, message);
                diagnostic.file_effect = Some(evidence);
                diagnostics.push(diagnostic);
                return None;
            }
        }
    }
    unresolved
}

fn classify(node: &Node) -> Option<(Signal, Option<Id>)> {
    match node {
        Node::ByteBuffer {
            source: Some(path), ..
        } => Some((Signal::Effect(FileEffect::Read), Some(*path))),
        Node::SaveBytes { path, .. } => Some((Signal::Effect(FileEffect::Write), Some(*path))),
        Node::ViewWriteByte { .. } => Some((Signal::OutputWrite, None)),
        Node::UnsafeCCall { .. } | Node::WithCResource { .. } => Some((Signal::ExternalCall, None)),
        Node::Hole { .. } => Some((Signal::Hole, None)),
        _ => None,
    }
}
