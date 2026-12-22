mod conditional;
mod entry;
mod paths;
mod read_budgets;
pub(crate) mod routing;

pub(crate) use entry::EffectScope;
pub(crate) use read_budgets::ReadBudgets;

use crate::{
    diagnostic::{Diagnostic, FileEffectEvidence},
    model::{
        FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Node, PublicationSource,
        StandardStream, Type,
    },
};
use paths::{FileUse, Operation, PathIndex};
use serde::Serialize;
use std::{
    borrow::Cow,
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
}

#[derive(Debug)]
pub(crate) struct EffectIndex {
    witnesses: BTreeMap<(Id, Signal), EffectWitness>,
    callers: BTreeMap<Id, Vec<(Id, Id)>>,
    operations: Vec<Operation>,
    entry_path_checks: BTreeMap<Id, EffectWitness>,
    publication_output: Option<(Id, EffectWitness)>,
    publication_stream: Option<EffectWitness>,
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
                PathIndex::build(graph, &index.callers, index.operations.iter().copied())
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
                        let invalidates = match node {
                            Node::UnsafeCCall { import, .. } => match graph.nodes.get(import) {
                                Some(Node::CImport { invalidates, .. }) => invalidates.as_slice(),
                                _ => &[],
                            },
                            _ => &[],
                        };
                        let signals = classify(node).chain(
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
            let ([function], Some(Ok(publication))) = (targets.as_slice(), node.output_paths())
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
        Self {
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
            && !self.writes_output(function)
    }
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

type PermissionSet<'a> = Cow<'a, BTreeSet<FilePermission>>;

/// Expand a policy over each public function of a targeted module. Positions
/// become stable parameter references for this validated snapshot.
pub(crate) fn scoped_permissions<'a>(
    graph: &Graph,
    targets: &[Id],
    allowed: &'a BTreeSet<FilePermission>,
) -> Result<Vec<(Id, PermissionSet<'a>)>, String> {
    if targets.is_empty() {
        return Err("a file policy needs at least one function or module target".into());
    }
    let mut functions = Vec::new();
    let mut seen = BTreeSet::new();
    let mut by_module = false;
    for &target in targets {
        let entries = match graph.nodes.get(&target) {
            Some(Node::Function { .. }) => std::slice::from_ref(&target),
            Some(Node::Module { exports, .. }) => {
                by_module = true;
                exports.as_slice()
            }
            _ => {
                return Err(format!(
                    "file policy target {target} must be a function or module"
                ));
            }
        };
        functions.extend(entries.iter().copied().filter(|id| seen.insert(*id)));
    }
    for permission in allowed {
        if let FilePermission::Parameter { parameter, .. } = permission {
            if by_module {
                return Err(
                    "module file policies use argument positions or whole-effect permissions"
                        .into(),
                );
            }
            if !matches!(graph.nodes.get(parameter), Some(Node::Parameter { ty: Type::Path, .. }))
                || !functions.iter().any(|target| {
                    matches!(&graph.nodes[target], Node::Function { params, .. } if params.contains(parameter))
                })
            {
                return Err(format!("file policy parameter {parameter} must be a path parameter of a selected function"));
            }
        }
    }
    let positional = allowed
        .iter()
        .any(|permission| matches!(permission, FilePermission::Argument { .. }));
    functions
        .into_iter()
        .map(|function| {
            let Some(Node::Function { params, .. }) = graph.nodes.get(&function) else {
                return Err(format!("file-policy export {function} must be a function"));
            };
            if !positional {
                return Ok((function, Cow::Borrowed(allowed)));
            }
            let mut permissions = BTreeSet::new();
            for &permission in allowed {
                if let FilePermission::Argument { argument, .. } = permission
                    && !params.get(argument as usize).is_some_and(|parameter| {
                        matches!(graph.nodes.get(parameter), Some(Node::Parameter { ty: Type::Path, .. }))
                    })
                {
                    return Err(format!("argument {argument} of function {function} must be a path for this file policy"));
                }
                permissions.insert(permission.for_parameters(params));
            }
            Ok((function, Cow::Owned(permissions)))
        })
        .collect()
}

pub(crate) fn validate_policy(
    graph: &Graph,
    targets: &[Id],
    policy: &FileEffectPolicy,
) -> Result<(), String> {
    if let FileEffectPolicy::Conditional(rule) = policy
        && !conditional::valid_target(graph, targets, rule.when)
    {
        return Err("a conditional file policy needs one function and one Boolean parameter of that function".into());
    }
    scoped_permissions(graph, targets, policy.permissions()).map(|_| ())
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

pub(crate) fn check_requirement(
    graph: &Graph,
    index: &EffectIndex,
    requirement: Id,
    targets: &[Id],
    policy: &FileEffectPolicy,
    diagnostics: &mut Vec<Diagnostic>,
) -> Option<PendingFileEffects> {
    let permissions = scoped_permissions(graph, targets, policy.permissions())
        .expect("file policy targets are checked before effect analysis");
    let mut unresolved = None;
    for (target, allowed) in permissions {
        let outcome = match policy {
            FileEffectPolicy::Always(_) => assess_file_policy(index, target, &allowed),
            FileEffectPolicy::Conditional(rule) => {
                conditional::assess(graph, index, target, rule.when, &allowed)
            }
        };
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

fn classify(node: &Node) -> impl Iterator<Item = (Signal, Option<Id>)> {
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
    let candidate = matches!(node, Node::FoldFile { output: Some(output), .. } if output.candidate);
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
            left.path,
            Some(right.path),
            left.stdin_max_bytes.is_some() || right.stdin_max_bytes.is_some(),
            output
                .as_ref()
                .map(|output| (Some(output.path), output.stdout_on_dash)),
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
                    artifact: Some(_), ..
                } => Some((Signal::CandidateRead, None)),
                Node::WithDirectoryInput { path, .. } => {
                    Some((Signal::Effect(FileEffect::ReadRelative), Some(*path)))
                }
                Node::SaveBytes { path, .. } => {
                    Some((Signal::Effect(FileEffect::Write), Some(*path)))
                }
                Node::ViewWriteByte { .. } | Node::ViewCopy { .. } => {
                    Some((Signal::OutputWrite, None))
                }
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
        .chain(checked.then_some((Signal::CheckedSave, None)))
        .chain((checked || checked_contents).then_some((Signal::StreamWrite, None)))
}

fn fold_signals(
    source: Id,
    second_source: Option<Id>,
    stdin: bool,
    output: Option<(Option<Id>, bool)>,
) -> [Option<(Signal, Option<Id>)>; 6] {
    let stdout = output.is_some_and(|(_, stream)| stream);
    [
        Some((Signal::Effect(FileEffect::Read), Some(source))),
        second_source.map(|path| (Signal::Effect(FileEffect::Read), Some(path))),
        output
            .and_then(|(path, _)| path.map(|path| (Signal::Effect(FileEffect::Write), Some(path)))),
        stdin.then_some((Signal::StreamRead, None)),
        stdout.then_some((Signal::StreamWrite, None)),
        stdout.then_some((Signal::FoldStdout, None)),
    ]
}
