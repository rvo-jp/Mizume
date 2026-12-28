mod conditional;
mod entry;
mod paths;
mod policy;
mod policy_path;
mod read_budgets;
pub(crate) mod routing;

pub(crate) use entry::EffectScope;
pub(crate) use policy::FileGrants;
pub(crate) use policy_path::{
    bind as bind_file_paths, check_definition as check_policy_path_definition,
};
pub(crate) use read_budgets::ReadBudgets;

use crate::{
    diagnostic::{Diagnostic, FileEffectEvidence},
    model::{
        FileEffect, FileEffectPolicy, FileInputSource, FoldDestination, FoldSource, Graph, Id,
        Node, PublicationSource, StandardStream,
    },
};
use paths::{FileUse, Operation, PathIndex};
use policy_path::PolicyPaths;
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque, btree_map::Entry},
    ops::Range,
    sync::{Arc, OnceLock},
};

const MAX_GUARDED_WORK: usize = 200_000;

#[derive(Clone, Copy, Debug, Ord, PartialOrd, Eq, PartialEq)]
enum Signal {
    Observed(Effect),
    OutputWrite,
    StandardOutputWrite,
    FoldStdout,
    UntrackedPublicationRead(FileEffect),
    CheckedSave,
    MissingPublicationCandidate,
    ResourceInvalidation(Id),
}

impl Signal {
    fn file(kind: FileEffect) -> Self {
        Self::Observed(Effect::File(kind))
    }
}

/// Effects exposed in program observations. Internal analysis facts are signals only.
#[derive(Clone, Copy, Debug, Ord, PartialOrd, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Effect {
    Pending,
    ExternalCall,
    StreamRead,
    StreamWrite,
    CandidateRead,
    CandidateWrite,
    ArtifactWrite,
    FileViewRead,
    #[serde(untagged)]
    File(FileEffect),
}

#[derive(Clone, Copy, Debug, Serialize)]
pub(crate) struct EffectWitness {
    pub function: Id,
    pub operation: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub first_call: Option<Id>,
}

pub(crate) type FunctionEffects = BTreeMap<Effect, EffectWitness>;

#[derive(Debug)]
pub(crate) struct EffectIndex {
    witnesses: BTreeMap<Id, BTreeMap<Signal, EffectWitness>>,
    callers: BTreeMap<Id, Vec<(Id, Id)>>,
    operations: Vec<Operation>,
    entry_path_checks: BTreeMap<Id, EntryPathChecks>,
    publication_output: Option<(Id, EffectWitness)>,
    publication_stream: Option<EffectWitness>,
    policy_paths: PolicyPaths,
    paths: OnceLock<PathIndex>,
    assigned: OnceLock<BTreeSet<Id>>,
}

#[derive(Debug)]
struct EntryPathChecks {
    witness: EffectWitness,
    unconditional: bool,
    reads: Range<usize>,
}

impl EffectIndex {
    pub(crate) fn for_policies<'policy>(
        graph: &Graph,
        policies: impl Iterator<Item = &'policy FileEffectPolicy>,
    ) -> Option<Arc<Self>> {
        let mut policies = policies.peekable();
        policies.peek()?;
        let include_paths = policies.any(|policy| {
            policy
                .permissions()
                .iter()
                .any(|permission| permission.needs_path_origin())
        });
        Some(Self::of(graph, include_paths))
    }

    pub(crate) fn of(graph: &Graph, include_paths: bool) -> Arc<Self> {
        let index = graph.nodes.effect_index(graph.entry, || Self::build(graph));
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
        let mut witnesses = BTreeMap::<Id, BTreeMap<_, EffectWitness>>::new();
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
                            let entry = witnesses
                                .entry(function)
                                .or_default()
                                .entry(signal)
                                .or_insert(witness);
                            entry.operation = entry.operation.min(id);
                            if let (Signal::Observed(Effect::File(kind)), Some(path)) =
                                (signal, path)
                            {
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

        let mut wave = VecDeque::from_iter(witnesses.iter().flat_map(|(&function, effects)| {
            effects.keys().map(move |&signal| (function, signal))
        }));
        while let Some((callee, signal)) = wave.pop_front() {
            let origin = witnesses[&callee][&signal];
            for &(caller, call) in callers.get(&callee).into_iter().flatten() {
                if let Entry::Vacant(slot) = witnesses.entry(caller).or_default().entry(signal) {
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
                Some(PublicationSource::Returned(_) | PublicationSource::Streamed)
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
                    .entry(*function)
                    .or_default()
                    .entry(Signal::MissingPublicationCandidate)
                    .or_insert(witness);
            }
            if !publication.has_path_checks() {
                continue;
            }
            let inputs = &publication.protect_inputs;
            let unconditional = publication.has_unconditional_path_checks();
            let first_read = operations.len();
            // The executable wrapper performs these checks after the entry
            // function returns. Internal calls do not have these effects.
            let entry = witnesses.entry(*function).or_default();
            entry.entry(Signal::CheckedSave).or_insert(witness);
            if unconditional {
                entry
                    .entry(Signal::Observed(Effect::StreamWrite))
                    .or_insert(witness);
            }
            if !inputs.is_empty() {
                entry
                    .entry(Signal::file(FileEffect::Read))
                    .or_insert(witness);
            }
            operations.extend(inputs.iter().copied().map(|path| Operation {
                kind: FileEffect::Read,
                path,
                witness,
                entry_only: true,
            }));
            entry_path_checks.insert(
                *function,
                EntryPathChecks {
                    witness,
                    unconditional,
                    reads: first_read..operations.len(),
                },
            );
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

    fn signal(&self, function: Id, signal: Signal) -> Option<EffectWitness> {
        self.witnesses.get(&function)?.get(&signal).copied()
    }

    pub(crate) fn witness(&self, function: Id, effect: Effect) -> Option<EffectWitness> {
        self.signal(function, Signal::Observed(effect))
    }

    pub(crate) fn effect(&self, function: Id, kind: FileEffect) -> Option<EffectWitness> {
        self.witness(function, Effect::File(kind))
    }

    pub(crate) fn has_any(&self, function: Id, effects: &[Effect]) -> bool {
        self.witnesses.get(&function).is_some_and(|witnesses| {
            effects
                .iter()
                .any(|&effect| witnesses.contains_key(&Signal::Observed(effect)))
        })
    }

    pub(crate) fn resource_invalidation(&self, function: Id, resource: Id) -> Option<Id> {
        self.signal(function, Signal::ResourceInvalidation(resource))
            .map(|witness| witness.operation)
    }

    fn observed(&self, function: Id) -> impl Iterator<Item = (Effect, EffectWitness)> + '_ {
        self.witnesses
            .get(&function)
            .into_iter()
            .flatten()
            .filter_map(|(&signal, &witness)| match signal {
                Signal::Observed(effect) => Some((effect, witness)),
                _ => None,
            })
    }

    pub(crate) fn report(&self, function: Id) -> FunctionEffects {
        self.observed(function).collect()
    }

    pub(crate) fn can_route_fold_to_stdout(&self, function: Id) -> bool {
        self.signal(function, Signal::FoldStdout).is_some()
    }

    pub(crate) fn writes_standard_output(&self, function: Id) -> bool {
        self.can_route_fold_to_stdout(function)
            || self.signal(function, Signal::StandardOutputWrite).is_some()
    }

    pub(crate) fn checked_save(&self, function: Id) -> Option<EffectWitness> {
        self.signal(function, Signal::CheckedSave)
    }

    pub(crate) fn writes_output(&self, function: Id) -> bool {
        self.signal(function, Signal::OutputWrite).is_some()
    }

    pub(crate) fn is_pure(&self, function: Id) -> bool {
        self.observed(function).next().is_none() && !self.writes_output(function)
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
    let effects = EffectIndex::of(graph, false);
    let (decision, params) = effects.policy_paths.decision(graph, id)?;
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
                .signal(target, signal)
                .map(|witness| (effect, witness))
        });
    let (code, message, effect, witness) = if let Some((effect, witness)) = unsupported {
        (
            "untracked_publication_read",
            "completed-input protection requires a whole-file read or a candidate fold for each input",
            effect,
            witness,
        )
    } else {
        if index.witness(target, Effect::Pending).is_some() {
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
    allowed: &FileGrants<'_>,
) -> FilePolicyResult {
    let narrowed = !facts.is_empty();
    let actual = assess_file_policy_under(graph, index, target, facts, allowed);
    if !narrowed || !matches!(actual, FilePolicyResult::Satisfied) {
        return actual;
    }
    // An inactive branch may still reference a Hole or bring in a native
    // initializer that runs independently of the call.
    match (
        index.witness(target, Effect::Pending),
        index.witness(target, Effect::ExternalCall),
    ) {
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
    policies: &[PreparedFilePolicy<'_>],
    diagnostics: &mut Vec<Diagnostic>,
) -> Vec<PendingFileEffects> {
    if policies.is_empty() {
        return Vec::new();
    }
    let needs_paths = policies
        .iter()
        .flat_map(|policy| &policy.scopes)
        .any(|scope| scope.allowed.has_paths(None));
    let index = EffectIndex::of(graph, needs_paths);
    policies
        .iter()
        .filter_map(|policy| policy.check(graph, &index, diagnostics))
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
    allowed: &FileGrants<'_>,
    uses: impl FnOnce() -> Uses,
) -> FilePolicyResult {
    use FilePolicyResult::*;
    if allowed.allows_effect(effect) {
        return Satisfied;
    }
    if !allowed.has_paths(Some(effect)) {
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
            if !allowed.allows_path(effect, parameter) {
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
    allowed: &FileGrants<'_>,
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
    unresolved
        .or_else(|| {
            index
                .witness(target, Effect::ExternalCall)
                .map(|witness| (witness, "external_call"))
                .or_else(|| {
                    index
                        .witness(target, Effect::Pending)
                        .map(|witness| (witness, "hole"))
                })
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
    allowed: &FileGrants<'_>,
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
    PreparedFilePolicy::new(graph, requirement, targets, policy)
        .expect("file policy targets are checked before effect analysis")
        .check(graph, index, diagnostics)
}

/// Resolved targets and grants from the current validation pass.
pub(crate) struct PreparedFilePolicy<'a> {
    requirement: Id,
    scopes: Vec<policy::ScopedPolicy<'a>>,
}

impl<'a> PreparedFilePolicy<'a> {
    pub(crate) fn new(
        graph: &Graph,
        requirement: Id,
        targets: &[Id],
        policy: &'a FileEffectPolicy,
    ) -> Result<Self, String> {
        Ok(Self {
            requirement,
            scopes: policy::scopes(graph, targets, policy)?,
        })
    }

    pub(crate) fn check(
        &self,
        graph: &Graph,
        index: &EffectIndex,
        diagnostics: &mut Vec<Diagnostic>,
    ) -> Option<PendingFileEffects> {
        let mut unresolved = None;
        for scope in &self.scopes {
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
                        requirement: self.requirement,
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
                    let mut diagnostic = Diagnostic::new(code, self.requirement, message);
                    diagnostic.file_effect = Some(evidence);
                    diagnostics.push(diagnostic);
                    return None;
                }
            }
        }
        unresolved
    }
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
    let destination = match node {
        Node::FoldFile {
            output: Some(output),
            ..
        } => output.destination(),
        Node::FoldLinePair {
            output: Some(output),
            ..
        } => output.destination(),
        _ => None,
    };
    let candidate = matches!(destination, Some(FoldDestination::Candidate))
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
    let candidate_read = |source| {
        (!matches!(graph.nodes.get(source), Some(Node::ArtifactBorrow { .. })))
            .then_some((Signal::Observed(Effect::CandidateRead), None))
    };
    let execution = match node {
        Node::FoldFile { .. } => {
            let (path, stdin) = match FoldSource::selected(node) {
                Some(FoldSource::Path {
                    path,
                    stdin_max_bytes,
                }) => (Some(path), stdin_max_bytes.is_some()),
                Some(FoldSource::Range(_)) | None => (None, false),
            };
            fold_signals(path, None, stdin, destination)
        }
        Node::FoldLinePair { left, right, .. } => fold_signals(
            Some(left.path),
            Some(right.path),
            left.stdin_max_bytes.is_some() || right.stdin_max_bytes.is_some(),
            destination,
        ),
        node => [
            match node {
                Node::ByteBuffer {
                    source: Some(path), ..
                }
                | Node::WithFileBytes { path, .. } => {
                    Some((Signal::file(FileEffect::Read), Some(*path)))
                }
                Node::WithFileInput { .. } => match FileInputSource::selected(node) {
                    Some(FileInputSource::Named(path)) => {
                        Some((Signal::file(FileEffect::Read), Some(*path)))
                    }
                    Some(FileInputSource::Artifact(source)) => candidate_read(source),
                    Some(FileInputSource::View(_)) => {
                        Some((Signal::Observed(Effect::FileViewRead), None))
                    }
                    Some(FileInputSource::Relative(_) | FileInputSource::Section(_)) | None => None,
                },
                Node::AppendArtifactRange { source, .. } => candidate_read(source),
                Node::WithDirectoryInput { path, .. } => {
                    Some((Signal::file(FileEffect::ReadRelative), Some(*path)))
                }
                Node::SaveBytes { path, .. } => {
                    Some((Signal::file(FileEffect::Write), Some(*path)))
                }
                Node::ViewWriteByte { .. }
                | Node::ViewCopy { .. }
                | Node::PatchBinaryRecord { .. }
                | Node::EncodeBinaryRecord { .. } => Some((Signal::OutputWrite, None)),
                Node::WriteStream { .. } => Some((Signal::Observed(Effect::StreamWrite), None)),
                Node::UnsafeCCall { .. } | Node::WithCResource { .. } => {
                    Some((Signal::Observed(Effect::ExternalCall), None))
                }
                Node::Hole { .. } => Some((Signal::Observed(Effect::Pending), None)),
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
            Signal::Observed(Effect::File(
                effect @ (FileEffect::Read | FileEffect::ReadRelative),
            )) if !tracks_publication_read => {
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
                .map(|&input| (Signal::file(FileEffect::Read), Some(input))),
        )
        .chain(regular_destination.map(|path| (Signal::file(FileEffect::Read), Some(path))))
        .chain(candidate.then_some((Signal::Observed(Effect::CandidateWrite), None)))
        .chain(
            (matches!(
                node,
                Node::WithArtifact { .. }
                    | Node::BuildArtifact { .. }
                    | Node::AppendArtifact { .. }
                    | Node::AppendArtifactRange { .. }
            ) || matches!(destination, Some(FoldDestination::Artifact(_))))
            .then_some((Signal::Observed(Effect::ArtifactWrite), None)),
        )
        .chain(checked.then_some((Signal::CheckedSave, None)))
        .chain(
            (checked || checked_contents).then_some((Signal::Observed(Effect::StreamWrite), None)),
        )
}

fn fold_signals(
    source: Option<Id>,
    second_source: Option<Id>,
    stdin: bool,
    destination: Option<FoldDestination>,
) -> [Option<(Signal, Option<Id>)>; 6] {
    let (path, stdout) = match destination {
        Some(FoldDestination::Path {
            expression,
            stdout_on_dash,
        }) => (Some(expression), stdout_on_dash),
        Some(FoldDestination::Stdout) => (None, true),
        _ => (None, false),
    };
    [
        source.map(|id| (Signal::file(FileEffect::Read), Some(id))),
        second_source.map(|path| (Signal::file(FileEffect::Read), Some(path))),
        path.map(|path| (Signal::file(FileEffect::Write), Some(path))),
        stdin.then_some((Signal::Observed(Effect::StreamRead), None)),
        stdout.then_some((Signal::Observed(Effect::StreamWrite), None)),
        stdout.then_some((Signal::FoldStdout, None)),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_entry_edit_cannot_reuse_effects_from_a_graph_without_an_entry() {
        let graph: Graph = serde_json::from_value(serde_json::json!({
            "format":1, "revision":1, "next_id":8, "entry":4,
            "nodes": {
                "1":{"kind":"byte_buffer","name":"bytes"},
                "2":{"kind":"block","statements":[1]},
                "3":{"kind":"seal_bytes","buffer":1},
                "4":{"kind":"function","name":"render","params":[],"body":2,"result":3,"returns":"owned_bytes"},
                "5":{"kind":"parameter","name":"destination","ty":"path"},
                "6":{"kind":"command_line","entry":4,"output":5,"help":"render DESTINATION\n"},
                "7":{"kind":"requirement","targets":[4],"statement":"Publish the finished value",
                     "publish_output_on_success":5}
            }
        }))
        .unwrap();
        let mut draft = graph.clone();
        draft.entry = None;
        let without_entry = EffectIndex::of(&draft, false);
        assert!(
            !without_entry
                .executable_scope(Id(4))
                .report()
                .contains_key(&Effect::File(FileEffect::Write))
        );

        crate::check::validate(&graph).expect("the publication graph is valid");
        let executable = EffectIndex::of(&graph, true);
        let scope = executable.executable_scope(Id(4));
        assert!(
            scope
                .report()
                .contains_key(&Effect::File(FileEffect::Write))
        );
        let paths = scope
            .file_uses(FileEffect::Write)
            .expect("path origins were resolved");
        assert_eq!(paths.count, 1);
        assert_eq!(paths.origins[0].parameter, Some(Id(5)));
        assert_eq!(paths.origins[0].witness.operation, Id(7));
        assert!(Arc::ptr_eq(
            &executable,
            &EffectIndex::of(&graph.clone(), false)
        ));
    }
}
