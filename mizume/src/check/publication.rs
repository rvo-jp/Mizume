//! Validate the executable's choice of candidate, destination and publication checks.
use super::{Analysis, can_call, signature_matches};
use crate::{
    diagnostic::{Diagnostic, PendingCondition},
    effects::{self, Effect, EffectIndex, FilePolicyResult, PendingFileEffects},
    model::{
        EntryInterface, FileEffect, FilePermission, Graph, Id, MAX_PROTECTED_INPUTS, Membership,
        Node, OutputPaths, PublicationSource, PublicationSuccess, Type,
    },
};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Debug)]
pub(crate) struct CheckedPublication {
    requirement: Id,
    paths: OutputPaths,
    pub(crate) source: PublicationSource,
    pub(crate) destination_slot: usize,
    pub(crate) protected_input_slots: Vec<usize>,
    pub(crate) verification: Option<CheckedVerifier>,
}

#[derive(Clone, Debug)]
pub(crate) struct CheckedVerifier {
    pub(crate) function: Id,
    pub(crate) candidate_type: Type,
    pub(crate) argument_slots: Vec<usize>,
    pub(crate) success: Option<PublicationSuccess>,
}

impl CheckedPublication {
    pub(crate) fn protect_completed_input_reads(&self) -> bool {
        self.paths.protect_completed_input_reads
    }

    pub(crate) fn regular_destination(&self) -> bool {
        self.paths.regular_destination
    }

    pub(crate) fn stdout_on_dash(&self) -> bool {
        self.paths.stdout_on_dash
    }

    pub(super) fn file_permissions(&self) -> BTreeSet<FilePermission> {
        let mut allowed = BTreeSet::from([
            FilePermission::Any(FileEffect::Read),
            FilePermission::Any(FileEffect::ReadRelative),
        ]);
        if matches!(self.source, PublicationSource::Path) {
            allowed.insert(FilePermission::Parameter {
                effect: FileEffect::Write,
                parameter: self.paths.destination,
            });
        }
        allowed
    }
}

pub(super) fn check_effects(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    analysis: &mut Analysis,
) {
    if let Some(entry) = graph.entry {
        let staged = analysis
            .output_commit
            .as_ref()
            .filter(|publication| matches!(publication.source, PublicationSource::Streamed));
        match (
            EffectIndex::of(graph, false).witness(entry, Effect::CandidateWrite),
            staged,
        ) {
            (Some(witness), None) => analysis.error(
                "invalid_candidate_output",
                witness.operation,
                "connect the candidate stream to a separate CLI output",
            ),
            (None, Some(publication)) => analysis.error(
                "invalid_candidate_output",
                publication.requirement,
                "produce a candidate stream for the CLI output",
            ),
            _ => {}
        }
    }
    if let Some(mut publication) = analysis.output_commit.take() {
        check_output_commit(graph, &publication, analysis);
        if publication.paths.protect_completed_input_reads
            && let Some(diagnostic) =
                effects::check_publication_reads(graph, publication.requirement)
        {
            analysis.diagnostics.push(diagnostic);
        }
        check_publication_verifier(graph, memberships, &mut publication, analysis);
        analysis.output_commit = Some(publication);
    }
}

pub(super) fn check_requirement(
    graph: &Graph,
    requirement: Id,
    targets: &[Id],
    node: &Node,
    analysis: &mut Analysis,
) {
    let Some(resolved) = graph.output_paths(node) else {
        return;
    };
    let paths = match resolved {
        Ok(paths) => paths,
        Err(message) => {
            analysis.error("invalid_output_path_checks", requirement, message);
            return;
        }
    };
    let interface = graph
        .entry_interface()
        .filter(|entry| targets == [entry.entry]);
    let Some((entry, source)) =
        interface.and_then(|entry| Some((entry, entry.publication_source(paths.destination)?)))
    else {
        analysis.error(
            "invalid_output_commit",
            requirement,
            "select a path parameter of the executable entry",
        );
        return;
    };
    let named_output = matches!(source, PublicationSource::Path);
    if paths.stdout_on_dash && named_output {
        analysis.error(
            "invalid_stdout_publication",
            requirement,
            "bind stdout delivery to the separate CLI output",
        );
        return;
    }
    let Some(protected_input_slots) = protected_input_slots(entry, &paths) else {
        analysis.error(
            "invalid_output_path_checks",
            requirement,
            "protect distinct input path parameters other than the destination",
        );
        return;
    };
    let destination_slot = if named_output {
        parameter_slot(entry, paths.destination)
            .expect("a named output is an entry path parameter")
            .0
    } else {
        entry.params.len()
    };
    if analysis
        .output_commit
        .replace(CheckedPublication {
            requirement,
            paths,
            source,
            destination_slot,
            protected_input_slots,
            verification: None,
        })
        .is_some()
    {
        analysis.error(
            "duplicate_output_commit",
            requirement,
            "only one output may be published on success",
        );
    }
}

fn protected_input_slots(entry: EntryInterface<'_>, paths: &OutputPaths) -> Option<Vec<usize>> {
    if paths.protect_inputs.len() > MAX_PROTECTED_INPUTS {
        return None;
    }
    let mut occupied = BTreeSet::new();
    paths
        .protect_inputs
        .iter()
        .map(|&path| {
            let (slot, ty) = parameter_slot(entry, path)?;
            (ty == Type::Path && path != paths.destination && occupied.insert(slot)).then_some(slot)
        })
        .collect()
}

fn parameter_slot(entry: EntryInterface<'_>, id: Id) -> Option<(usize, Type)> {
    let slot = entry.params.iter().position(|&parameter| parameter == id)?;
    let (_, ty) = entry.parameter(id)?;
    Some((slot, ty))
}

fn check_publication_verifier(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    publication: &mut CheckedPublication,
    analysis: &mut Analysis,
) {
    let requirement = publication.requirement;
    let output = &publication.paths;
    let Some(verify) = &output.verify_candidate else {
        return;
    };
    let entry = graph
        .entry_interface()
        .expect("validated publication entry");
    let success = verify.success(graph, entry.entry);
    if verify.success_variant.is_some() && success.is_none() {
        analysis.error(
            "invalid_publication_outcome",
            requirement,
            "select a variant with evidence in the executable entry's return sum",
        );
        return;
    }
    let arguments = verify
        .arguments
        .iter()
        .map(|&argument| {
            let (slot, ty) = parameter_slot(entry, argument)?;
            (ty != Type::Path || output.protect_inputs.contains(&argument)).then_some((slot, ty))
        })
        .collect::<Option<Vec<_>>>();
    let candidate_type = verify.candidate_type(graph, publication.source);
    if output.stdout_on_dash && candidate_type == Type::Path {
        analysis.error(
            "invalid_stdout_publication",
            requirement,
            "verify the candidate through a read-only artifact view before stdout delivery",
        );
        return;
    }
    let module = memberships.get(&entry.entry).map(|member| member.module);
    let Some(arguments) = arguments.filter(|arguments| {
        let types = std::iter::once(candidate_type)
            .chain(success.iter().map(|outcome| outcome.evidence))
            .chain(arguments.iter().map(|&(_, ty)| ty))
            .collect::<Vec<_>>();
        can_call(memberships, module, verify.function)
            && signature_matches(graph, verify.function, Type::Bool, types.into_iter())
    }) else {
        let signature = if matches!(publication.source, PublicationSource::Returned(_)) {
            "select a Boolean verifier receiving the returned read-only bytes, then any selected entry arguments"
        } else {
            "select a Boolean verifier that receives the candidate path or permitted artifact view, any returned evidence, then the selected entry arguments"
        };
        analysis.error(
            "invalid_output_verifier",
            requirement,
            format!("{signature}. Path arguments must be protected inputs"),
        );
        return;
    };
    publication.verification = Some(CheckedVerifier {
        function: verify.function,
        candidate_type,
        argument_slots: arguments.into_iter().map(|(slot, _)| slot).collect(),
        success,
    });
    let Node::Function { params, .. } = &graph.nodes[&verify.function] else {
        unreachable!("the verifier signature was checked")
    };
    let allowed = params
        .iter()
        .copied()
        .filter_map(|parameter| {
            matches!(
                graph.nodes[&parameter],
                Node::Parameter { ty: Type::Path, .. }
            )
            .then_some(FilePermission::Parameter {
                effect: FileEffect::Read,
                parameter,
            })
        })
        .collect();
    let index = EffectIndex::of(graph, true);
    let mut diagnostic = Diagnostic::new(
        "output_verifier_effects",
        requirement,
        "a publication verifier may read the candidate and protected inputs and report diagnostics to standard error",
    );
    if !index.writes_standard_output(verify.function)
        && !index.has_any(
            verify.function,
            &[Effect::StreamRead, Effect::CandidateWrite],
        )
    {
        match effects::assess_file_policy(index, verify.function, &allowed) {
            FilePolicyResult::Satisfied => return,
            FilePolicyResult::Unknown {
                witness,
                effect,
                reason: "hole",
            } => {
                pending_output_effect(
                    analysis,
                    PendingFileEffects {
                        requirement,
                        target: verify.function,
                        witness,
                        effect,
                    },
                );
                return;
            }
            FilePolicyResult::Unknown {
                witness,
                effect: Some(effect),
                ..
            } => {
                diagnostic.pending_condition = Some(PendingCondition::FileEffect {
                    target: verify.function,
                    witness,
                    effect: Some(effect),
                });
            }
            FilePolicyResult::Violated(evidence) => diagnostic.file_effect = Some(evidence),
            _ => {}
        }
    }
    analysis.diagnostics.push(diagnostic);
}

fn check_output_commit(graph: &Graph, publication: &CheckedPublication, analysis: &mut Analysis) {
    let requirement = publication.requirement;
    let target = graph
        .entry
        .expect("a validated output condition has an entry");
    let effects = EffectIndex::of(graph, false);
    if publication.paths.stdout_on_dash && effects.writes_standard_output(target) {
        analysis.error(
            "incompatible_output_commit",
            requirement,
            "reserve stdout for the verified artifact",
        );
        return;
    }
    if effects.can_route_fold_to_stdout(target) {
        analysis.error(
            "incompatible_output_commit",
            requirement,
            "an entry output condition needs a file destination without a standard-output route",
        );
        return;
    }
    let allowed = publication.file_permissions();
    let index = EffectIndex::of(graph, true);
    match effects::assess_file_policy(index, target, &allowed) {
        FilePolicyResult::Satisfied => {}
        FilePolicyResult::Violated(evidence) => {
            let mut diagnostic = Diagnostic::new(
                "output_commit_invalid_path",
                requirement,
                if !matches!(publication.source, PublicationSource::Path) {
                    "produce the artifact without directly writing to a named file"
                } else {
                    "each write must use the output passed by the selected entry parameter"
                },
            );
            diagnostic.file_effect = Some(evidence);
            analysis.diagnostics.push(diagnostic);
        }
        FilePolicyResult::Unknown {
            witness,
            effect,
            reason: "hole",
        } => pending_output_effect(
            analysis,
            PendingFileEffects {
                requirement,
                target,
                witness,
                effect,
            },
        ),
        FilePolicyResult::Unknown {
            witness, effect, ..
        } => {
            let mut diagnostic = Diagnostic::new(
                "output_commit_unknown_effect",
                requirement,
                "a deferred output requires known local file effects",
            );
            diagnostic.pending_condition = Some(PendingCondition::FileEffect {
                target,
                witness,
                effect,
            });
            analysis.diagnostics.push(diagnostic);
        }
    }
}

fn pending_output_effect(analysis: &mut Analysis, pending: PendingFileEffects) {
    if let Err(index) = analysis
        .pending_file_effects
        .binary_search_by_key(&pending.requirement, |row| row.requirement)
    {
        analysis.pending_file_effects.insert(index, pending);
    }
}
