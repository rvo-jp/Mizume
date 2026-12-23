mod conditional;
mod entry;
mod paths;
mod policy;
mod policy_path;
mod read_budgets;
pub(crate) mod routing;

pub(crate) use entry::EffectScope;
pub(crate) use policy::validate_policy;
pub(crate) use policy_path::{
    bind as bind_file_paths, check_definition as check_policy_path_definition,
};
pub(crate) use read_budgets::ReadBudgets;

use crate::{
    diagnostic::{Diagnostic, FileEffectEvidence},
    model::{
        FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, PublicationSource,
        StandardStream,
    },
};
use paths::{FileUse, Operation, PathIndex};
use policy_path::PolicyPaths;
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque, btree_map::Entry},
    sync::{Arc, OnceLock},
};

const MAX_GUARDED_WORK: usize = 200_000;

#[derive(Clone, Copy, Debug, Ord, PartialOrd, Eq, PartialEq)]
enum Signal {
    Effect(FileEffect),
    OutputWrite,
    CandidateWrite,
    CandidateRead,
    ArtifactWrite,
    FileViewRead,
    StreamRead,
    StreamWrite,
    StandardOutputWrite,
    FoldStdout,
    UntrackedPublicationRead(FileEffect),
    CheckedSave,
    MissingPublicationCandidate,
    ExternalCall,
    ResourceInvalidation(Id),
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
    pub read_relative: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub write: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pending: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub external_call: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stream_write: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stream_read: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub candidate_write: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub candidate_read: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub artifact_write: Option<EffectWitness>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub file_view_read: Option<EffectWitness>,
}

#[derive(Debug)]
pub(crate) struct EffectIndex {
    witnesses: BTreeMap<(Id, Signal), EffectWitness>,
    callers: BTreeMap<Id, Vec<(Id, Id)>>,
    operations: Vec<Operation>,
    entry_path_checks: BTreeMap<Id, EffectWitness>,
    publication_output: Option<(Id, EffectWitness)>,
    publication_stream: Option<EffectWitness>,
    policy_paths: PolicyPaths,
    paths: OnceLock<PathIndex>,
    assigned: OnceLock<BTreeSet<Id>>,
}

impl EffectIndex {
    pub(crate) fn for_policies<'graph, 'policy>(
        graph: &'graph Graph,
        policies: impl Iterator<Item = &'policy FileEffectPolicy>,
    ) -> Option<&'graph Self> {
        let mut policies = policies.peekable();
        policies.peek()?;
        let include_paths = policies.any(|policy| {
            policy
                .permissions()
                .iter()
                .any(|permission| !matches!(permission, FilePermission::Any(_)))
        });
        Some(Self::of(graph, include_paths))
    }

    pub(crate) fn of(graph: &Graph, include_paths: bool) -> &Self {
        Self::cached(graph, include_paths)
    }

    pub(crate) fn shared(graph: &Graph, include_paths: bool) -> Arc<Self> {
        Arc::clone(Self::cached(graph, include_paths))
    }

    fn cached(graph: &Graph, include_paths: bool) -> &Arc<Self> {
        let index = graph.nodes.effect_index(|| Arc::new(Self::build(graph)));
        if include_paths {
            index.paths.get_or_init(|| {
                PathIndex::build(
                    graph,
                    &index.callers,
                    index.operations.iter().copied(),
                    &index.policy_paths,
                )
            });
        }
        index
    }

    pub(crate) fn paths(&self) -> Option<&PathIndex> {
        self.paths.get()
    }

    /// A structurally validated graph has unique containment and resolved calls.
    /// Reverse propagation visits each call edge once per kind of evidence.
    fn build(graph: &Graph) -> Self {
        let mut callers = BTreeMap::<Id, Vec<(Id, Id)>>::new();
        let mut witnesses = BTreeMap::<_, EffectWitness>::new();
        let mut operations = Vec::new();
        let mut policy_sites = Vec::new();
        for (&function, node) in &graph.nodes {
            if matches!(node, Node::PolicyPath(_)) {
                policy_sites.push(function);
            }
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
                        let invalidates = match node {
                            Node::UnsafeCCall { import, .. } => match graph.nodes.get(import) {
                                Some(Node::CImport { invalidates, .. }) => invalidates.as_slice(),
                                _ => &[],
                            },
                            _ => &[],
                        };
                        let signals = classify(graph, node).chain(
                            invalidates
                                .iter()
                                .map(|&id| (Signal::ResourceInvalidation(id), None)),
                        );
                        for (signal, path) in signals {
                            let witness = EffectWitness {
                                function,
                                operation: id,
                                first_call: None,
                            };
                            let entry = witnesses.entry((function, signal)).or_insert(witness);
                            entry.operation = entry.operation.min(id);
                            if let (Signal::Effect(kind), Some(path)) = (signal, path) {
                                operations.push(Operation {
                                    kind,
                                    path,
                                    witness,
                                    entry_only: false,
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
        let mut entry_path_checks = BTreeMap::new();
        let executable = graph.entry_interface();
        let mut publication_output = None;
        let mut publication_stream = None;
        for (&requirement, node) in &graph.nodes {
            let Node::Requirement { targets, .. } = node else {
                continue;
            };
            let ([function], Some(Ok(publication))) =
                (targets.as_slice(), graph.output_paths(node))
            else {
                continue;
            };
            let witness = EffectWitness {
                function: *function,
                operation: requirement,
                first_call: None,
            };
            let source = executable
                .filter(|entry| entry.entry == *function)
                .and_then(|entry| entry.publication_source(publication.destination));
            if matches!(
                source,
                Some(PublicationSource::Returned | PublicationSource::Streamed)
            ) {
                publication_output = Some((publication.destination, witness));
                if publication.stdout_on_dash {
                    publication_stream = Some(witness);
                }
            }
            if matches!(source, Some(PublicationSource::Streamed))
                || matches!(source, Some(PublicationSource::Path))
                    && publication.verify_candidate.is_some()
            {
                // A staged publication can finish without supplying a required candidate.
                witnesses
                    .entry((*function, Signal::MissingPublicationCandidate))
                    .or_insert(witness);
            }
            if !publication.has_path_checks() {
                continue;
            }
            let inputs = &publication.protect_inputs;
            entry_path_checks.insert(*function, witness);
            // The executable wrapper performs these checks after the entry
            // function returns. Internal calls do not have these effects.
            witnesses
                .entry((*function, Signal::CheckedSave))
                .or_insert(witness);
            if publication.has_unconditional_path_checks() {
                witnesses
                    .entry((*function, Signal::StreamWrite))
                    .or_insert(witness);
            }
            if !inputs.is_empty() {
                witnesses
                    .entry((*function, Signal::Effect(FileEffect::Read)))
                    .or_insert(witness);
            }
            operations.extend(inputs.iter().copied().map(|path| Operation {
                kind: FileEffect::Read,
                path,
                witness,
                entry_only: true,
            }));
        }
        let policy_paths = PolicyPaths::resolve(graph, &operations, policy_sites);
        Self {
            policy_paths,
            witnesses,
            callers,
            operations,
            entry_path_checks,
            publication_output,
            publication_stream,
            paths: OnceLock::new(),
            assigned: OnceLock::new(),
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

    pub(crate) fn resource_invalidation(&self, function: Id, resource: Id) -> Option<Id> {
        self.witnesses
            .get(&(function, Signal::ResourceInvalidation(resource)))
            .map(|witness| witness.operation)
    }

    pub(crate) fn report(&self, function: Id) -> FunctionEffects {
        FunctionEffects {
            read: self.effect(function, FileEffect::Read),
            read_relative: self.effect(function, FileEffect::ReadRelative),
            write: self.effect(function, FileEffect::Write),
            pending: self.witnesses.get(&(function, Signal::Hole)).copied(),
            candidate_write: self.candidate_write(function),
            candidate_read: self
                .witnesses
                .get(&(function, Signal::CandidateRead))
                .copied(),
            artifact_write: self.artifact_write(function),
            file_view_read: self
                .witnesses
                .get(&(function, Signal::FileViewRead))
                .copied(),
            stream_read: self.witnesses.get(&(function, Signal::StreamRead)).copied(),
            stream_write: self
                .witnesses
                .get(&(function, Signal::StreamWrite))
                .copied(),
            external_call: self
                .witnesses
                .get(&(function, Signal::ExternalCall))
                .copied(),
        }
    }

    pub(crate) fn can_route_fold_to_stdout(&self, function: Id) -> bool {
        self.witnesses.contains_key(&(function, Signal::FoldStdout))
    }

    pub(crate) fn writes_standard_output(&self, function: Id) -> bool {
        self.can_route_fold_to_stdout(function)
            || self
                .witnesses
                .contains_key(&(function, Signal::StandardOutputWrite))
    }

    pub(crate) fn checked_save(&self, function: Id) -> Option<EffectWitness> {
        self.witnesses
            .get(&(function, Signal::CheckedSave))
            .copied()
    }

    pub(crate) fn writes_output(&self, function: Id) -> bool {
        self.witnesses
            .contains_key(&(function, Signal::OutputWrite))
    }

    pub(crate) fn candidate_write(&self, function: Id) -> Option<EffectWitness> {
        self.witnesses
            .get(&(function, Signal::CandidateWrite))
            .copied()
    }

    pub(crate) fn artifact_write(&self, function: Id) -> Option<EffectWitness> {
        self.witnesses
            .get(&(function, Signal::ArtifactWrite))
            .copied()
    }

    pub(crate) fn is_pure(&self, function: Id) -> bool {
        let report = self.report(function);
        report.read.is_none()
            && report.read_relative.is_none()
            && report.write.is_none()
            && report.pending.is_none()
            && report.external_call.is_none()
            && report.stream_read.is_none()
            && report.stream_write.is_none()
            && report.candidate_write.is_none()
            && report.candidate_read.is_none()
            && report.artifact_write.is_none()
            && report.file_view_read.is_none()
            && !self.writes_output(function)
    }
}

pub(crate) fn check_policy_paths(graph: &Graph, diagnostics: &mut Vec<Diagnostic>) {
    if graph
        .nodes
        .values()
        .any(|node| matches!(node, Node::PolicyPath(_)))
        && let Some(diagnostic) = EffectIndex::of(graph, false).policy_paths.diagnostic()
    {
        diagnostics.push(diagnostic);
    }
}

/// Fold this path choice over resolved formal parameters for the backend.
pub(crate) fn fold_path_decision<T>(
    graph: &Graph,
    id: Id,
    mut bind: impl FnMut(Id) -> T,
    mut select: impl FnMut(Id, T, T) -> T,
) -> Option<T> {
    let (decision, params) = EffectIndex::of(graph, false)
        .policy_paths
        .decision(graph, id)?;
    Some(decision.fold(params, &mut bind, &mut select))
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct PendingFileEffects {
    pub requirement: Id,
    pub target: Id,
    pub witness: EffectWitness,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub effect: Option<FileEffect>,
}

/// Ensure each content read can report its completed entry path at runtime.
/// The enclosing publication check handles holes and external effects.
pub(crate) fn check_publication_reads(graph: &Graph, requirement: Id) -> Option<Diagnostic> {
    let target = graph.entry.expect("validated publication entry");
    let index = EffectIndex::of(graph, true);
    let unsupported = [FileEffect::Read, FileEffect::ReadRelative]
        .into_iter()
        .find_map(|effect| {
            let signal = Signal::UntrackedPublicationRead(effect);
            index
                .witnesses
                .get(&(target, signal))
                .map(|&witness| (effect, witness))
        });
    let (code, message, effect, witness) = if let Some((effect, witness)) = unsupported {
        (
            "untracked_publication_read",
            "completed-input protection requires a whole-file read or a candidate fold for each input",
            effect,
            witness,
        )
    } else {
        if index.witnesses.contains_key(&(target, Signal::Hole)) {
            return None;
        }
        let site = index
            .paths()
            .expect("publication checks resolve paths")
            .uses(target, FileEffect::Read)
            .find(|site| site.parameter.is_none())?;
        (
            "unknown_publication_input",
            "trace each input file to an executable path parameter",
            FileEffect::Read,
            site.witness,
        )
    };
    let mut diagnostic = Diagnostic::new(code, requirement, message);
    diagnostic.file_effect = Some(FileEffectEvidence {
        target,
        effect,
        witness,
        parameter: None,
    });
    Some(diagnostic)
}

/// Validate a call's file effects while keeping incomplete code pending.
pub(crate) fn assess_call_file_policy(
    graph: &Graph,
    index: &EffectIndex,
    target: Id,
    facts: Vec<(Id, bool)>,
    allowed: &BTreeSet<FilePermission>,
) -> FilePolicyResult {
    let narrowed = !facts.is_empty();
    let actual = assess_file_policy_under(graph, index, target, facts, allowed);
    if !narrowed || !matches!(actual, FilePolicyResult::Satisfied) {
        return actual;
    }
    // An inactive branch may still reference a Hole or bring in a native
    // initializer that runs independently of the call.
    let report = index.report(target);
    match (report.pending, report.external_call) {
        (Some(witness), _) => FilePolicyResult::Unknown {
            witness,
            effect: None,
            reason: "hole",
        },
        (_, Some(witness)) => FilePolicyResult::Unknown {
            witness,
            effect: None,
            reason: "external_call",
        },
        _ => actual,
    }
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
            check_requirement(graph, index, requirement, targets, allowed, diagnostics)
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

fn assess_access<Uses: IntoIterator<Item = FileUse>>(
    target: Id,
    effect: FileEffect,
    witness: EffectWitness,
    allowed: &BTreeSet<FilePermission>,
    uses: impl FnOnce() -> Uses,
) -> FilePolicyResult {
    use FilePolicyResult::*;
    if allowed.contains(&FilePermission::Any(effect)) {
        return Satisfied;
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
    let mut unresolved = None;
    for site in uses() {
        if let Some(parameter) = site.parameter {
            if !allowed.contains(&FilePermission::Parameter { effect, parameter }) {
                return Violated(FileEffectEvidence {
                    target,
                    effect,
                    witness: site.witness,
                    parameter: Some(parameter),
                });
            }
        } else {
            unresolved.get_or_insert(Unknown {
                witness: site.witness,
                effect: Some(effect),
                reason: "path_origin",
            });
        }
    }
    unresolved.unwrap_or(Satisfied)
}

pub(crate) fn assess_file_policy(
    index: &EffectIndex,
    target: Id,
    allowed: &BTreeSet<FilePermission>,
) -> FilePolicyResult {
    use FilePolicyResult::*;
    let mut unresolved = None;
    for effect in FileEffect::ALL {
        let Some(witness) = index.effect(target, effect) else {
            continue;
        };
        let outcome = assess_access(target, effect, witness, allowed, || {
            index
                .paths()
                .expect("some policy scopes an effect by path")
                .uses(target, effect)
        });
        match outcome {
            Satisfied => {}
            outcome @ Violated(_) => return outcome,
            outcome @ Unknown { .. } => {
                unresolved.get_or_insert(outcome);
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

/// The caller supplies distinct, typed Boolean formal parameters.
pub(crate) fn assess_file_policy_under(
    graph: &Graph,
    index: &EffectIndex,
    target: Id,
    facts: Vec<(Id, bool)>,
    allowed: &BTreeSet<FilePermission>,
) -> FilePolicyResult {
    if facts.is_empty() {
        assess_file_policy(index, target, allowed)
    } else {
        conditional::assess(graph, index, target, facts, allowed)
    }
}

pub(crate) fn check_requirement(
    graph: &Graph,
    index: &EffectIndex,
    requirement: Id,
    targets: &[Id],
    policy: &FileEffectPolicy,
    diagnostics: &mut Vec<Diagnostic>,
) -> Option<PendingFileEffects> {
    let scopes = policy::scopes(graph, targets, policy)
        .expect("file policy targets are checked before effect analysis");
    let mut unresolved = None;
    for scope in scopes {
        let target = scope.function;
        let outcome = assess_file_policy_under(
            graph,
            index,
            target,
            scope
                .condition
                .into_iter()
                .map(|condition| (condition.parameter, condition.equals))
                .collect(),
            &scope.allowed,
        );
        match outcome {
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

fn classify(graph: &Graph, node: &Node) -> impl Iterator<Item = (Signal, Option<Id>)> {
    let (protected, regular_destination) = match node {
        Node::SaveBytes {
            path,
            protect_inputs,
            regular_destination,
            ..
        } => (
            protect_inputs.as_slice(),
            regular_destination.then_some(*path),
        ),
        _ => (&[][..], None),
    };
    let candidate = matches!(node, Node::FoldFile { output: Some(output), .. } if output.candidate)
        || matches!(node, Node::FoldLinePair { output: Some(output), .. } if output.candidate)
        || matches!(node, Node::SubmitArtifact { .. });
    let checked = !protected.is_empty() || regular_destination.is_some();
    let checked_contents = matches!(
        node,
        Node::ByteBuffer {
            expected_contents: Some(_),
            ..
        }
    );
    let tracks_publication_read =
        candidate || matches!(node, Node::ByteBuffer { .. } | Node::WithFileBytes { .. });
    let execution = match node {
        Node::FoldFile {
            path,
            stdin_max_bytes,
            output,
            ..
        } => fold_signals(
            *path,
            None,
            stdin_max_bytes.is_some(),
            output
                .as_ref()
                .map(|output| (output.path, output.stdout || output.stdout_on_dash)),
        ),
        Node::FoldLinePair {
            left,
            right,
            output,
            ..
        } => fold_signals(
            Some(left.path),
            Some(right.path),
            left.stdin_max_bytes.is_some() || right.stdin_max_bytes.is_some(),
            output
                .as_ref()
                .map(|output| (output.path, output.stdout_on_dash)),
        ),
        node => [
            match node {
                Node::ByteBuffer {
                    source: Some(path), ..
                }
                | Node::WithFileInput {
                    path: Some(path), ..
                }
                | Node::WithFileBytes { path, .. } => {
                    Some((Signal::Effect(FileEffect::Read), Some(*path)))
                }
                Node::WithFileInput {
                    artifact: Some(source),
                    ..
                }
                | Node::AppendArtifactRange { source, .. }
                    if !matches!(graph.nodes.get(source), Some(Node::ArtifactBorrow { .. })) =>
                {
                    Some((Signal::CandidateRead, None))
                }
                Node::WithDirectoryInput { path, .. } => {
                    Some((Signal::Effect(FileEffect::ReadRelative), Some(*path)))
                }
                Node::WithFileInput { view: Some(_), .. } => Some((Signal::FileViewRead, None)),
                Node::SaveBytes { path, .. } => {
                    Some((Signal::Effect(FileEffect::Write), Some(*path)))
                }
                Node::ViewWriteByte { .. }
                | Node::ViewCopy { .. }
                | Node::PatchBinaryRecord { .. }
                | Node::EncodeBinaryRecord { .. } => Some((Signal::OutputWrite, None)),
                Node::WriteStream { .. } => Some((Signal::StreamWrite, None)),
                Node::UnsafeCCall { .. } | Node::WithCResource { .. } => {
                    Some((Signal::ExternalCall, None))
                }
                Node::Hole { .. } => Some((Signal::Hole, None)),
                _ => None,
            },
            None,
            None,
            None,
            None,
            None,
        ],
    }
    .into_iter()
    .flatten();
    let execution = execution.flat_map(move |item| {
        let untracked = match item.0 {
            Signal::Effect(effect @ (FileEffect::Read | FileEffect::ReadRelative))
                if !tracks_publication_read =>
            {
                Some((Signal::UntrackedPublicationRead(effect), None))
            }
            _ => None,
        };
        std::iter::once(item).chain(untracked)
    });
    // Metadata checks are file effects but do not consume file contents.
    execution
        .chain(
            matches!(
                node,
                Node::WriteStream {
                    stream: StandardStream::Stdout,
                    ..
                }
            )
            .then_some((Signal::StandardOutputWrite, None)),
        )
        .chain(
            protected
                .iter()
                .map(|&input| (Signal::Effect(FileEffect::Read), Some(input))),
        )
        .chain(regular_destination.map(|path| (Signal::Effect(FileEffect::Read), Some(path))))
        .chain(candidate.then_some((Signal::CandidateWrite, None)))
        .chain(
            (matches!(
                node,
                Node::WithArtifact { .. }
                    | Node::AppendArtifact { .. }
                    | Node::AppendArtifactRange { .. }
            ) || matches!(node, Node::FoldFile { output: Some(output), .. } if output.artifact.is_some()))
                .then_some((Signal::ArtifactWrite, None)),
        )
        .chain(checked.then_some((Signal::CheckedSave, None)))
        .chain((checked || checked_contents).then_some((Signal::StreamWrite, None)))
}

fn fold_signals(
    source: Option<Id>,
    second_source: Option<Id>,
    stdin: bool,
    output: Option<(Option<Id>, bool)>,
) -> [Option<(Signal, Option<Id>)>; 6] {
    let stdout = output.is_some_and(|(_, stream)| stream);
    [
        source.map(|id| (Signal::Effect(FileEffect::Read), Some(id))),
        second_source.map(|path| (Signal::Effect(FileEffect::Read), Some(path))),
        output
            .and_then(|(path, _)| path.map(|path| (Signal::Effect(FileEffect::Write), Some(path)))),
        stdin.then_some((Signal::StreamRead, None)),
        stdout.then_some((Signal::StreamWrite, None)),
        stdout.then_some((Signal::FoldStdout, None)),
    ]
}
