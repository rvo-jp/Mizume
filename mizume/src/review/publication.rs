//! Compare retained publication bindings and the executable verifier they select.
use crate::{
    diagnostic::Diagnostic,
    model::{
        EntryInterface, Graph, Id, Node, OutputPaths, OutputVerification, PublicationSource, Type,
        same_function_slice,
    },
};
use std::{
    collections::BTreeSet,
    mem::{Discriminant, discriminant},
};

#[derive(PartialEq, Eq)]
struct PublishedOutput {
    destination: usize,
    protected: BTreeSet<usize>,
    protect_completed_input_reads: bool,
    regular_destination: bool,
    stdout_on_dash: bool,
    source: Discriminant<PublicationSource>,
    verification: Option<(OutputVerification, Vec<Option<usize>>)>,
}

impl PublishedOutput {
    fn at_entry(graph: &Graph) -> Option<Self> {
        let (_, publication) = graph.entry_publication()?;
        Self::from_paths(graph.entry_interface()?, publication)
    }

    fn from_paths(entry: EntryInterface<'_>, publication: OutputPaths) -> Option<Self> {
        let path_index = |id| {
            entry
                .positional_index(id)
                .filter(|_| matches!(entry.parameter(id), Some((_, Type::Path))))
        };
        let verification = publication.verify_candidate.map(|verify| {
            let positions = verify
                .arguments
                .iter()
                .map(|&argument| entry.positional_index(argument))
                .collect();
            (verify, positions)
        });
        Some(Self {
            destination: path_index(publication.destination)?,
            protected: publication
                .protect_inputs
                .into_iter()
                .map(path_index)
                .collect::<Option<_>>()?,
            protect_completed_input_reads: publication.protect_completed_input_reads,
            regular_destination: publication.regular_destination,
            stdout_on_dash: publication.stdout_on_dash,
            source: discriminant(&entry.publication_source(publication.destination)?),
            verification,
        })
    }
}

pub(super) struct RetainedPublication {
    before: Option<PublishedOutput>,
    after: Option<PublishedOutput>,
    entry: Option<Id>,
}

impl RetainedPublication {
    pub(super) fn compare(baseline: &Graph, candidate: &Graph, prior: OutputPaths) -> Self {
        Self {
            before: baseline
                .entry_interface()
                .and_then(|entry| PublishedOutput::from_paths(entry, prior)),
            after: PublishedOutput::at_entry(candidate),
            entry: candidate.entry,
        }
    }

    pub(super) fn violation(
        &self,
        requirement: Id,
        targets: &[Id],
        approved_verifier: bool,
    ) -> Option<Diagnostic> {
        let same_entry = self.entry.is_some_and(|entry| targets == [entry]);
        let (code, message) = match (same_entry, &self.before, &self.after) {
            (true, Some(before), Some(after)) if before.destination != after.destination => (
                "output_commit_moved",
                "keep the protected output at the same executable argument position",
            ),
            (true, Some(before), Some(after)) if before.stdout_on_dash != after.stdout_on_dash => (
                "output_delivery_changed",
                "retain the approved destination modes of the executable output",
            ),
            (true, Some(before), Some(after))
                if before.source != discriminant(&PublicationSource::Path)
                    && before.source != after.source =>
            {
                (
                    "output_source_changed",
                    "retain the approved way the executable entry produces its artifact",
                )
            }
            (true, Some(before), Some(after))
                if !before.protected.is_subset(&after.protected)
                    || (before.protect_completed_input_reads
                        && !after.protect_completed_input_reads)
                    || (before.regular_destination && !after.regular_destination) =>
            {
                (
                    "output_path_checks_weakened",
                    "retain the approved input positions and publication path conditions",
                )
            }
            (true, Some(before), Some(after))
                if before.verification.is_some()
                    && before.verification != after.verification
                    && !approved_verifier =>
            {
                (
                    "output_verification_changed",
                    "retain the approved verifier and its executable arguments",
                )
            }
            (true, Some(_), Some(_)) => return None,
            _ => (
                "output_commit_removed",
                "retain successful publication for this output parameter",
            ),
        };
        Some(Diagnostic::new(code, requirement, message))
    }
}

#[derive(Clone, Copy)]
pub(super) struct VerifierChange {
    pub(super) requirement: Id,
    pub(super) candidate_requirement: Id,
    pub(super) verifier: Id,
}

impl VerifierChange {
    pub(super) fn between(baseline: &Graph, candidate: &Graph) -> Option<Self> {
        let (requirement, prior) = baseline.entry_publication()?;
        let (candidate_requirement, current) = candidate.entry_publication()?;
        if !matches!(
            baseline.nodes.get(&requirement),
            Some(Node::Requirement { retained: true, .. })
        ) {
            return None;
        }
        let previous = prior.verify_candidate?;
        let current = current.verify_candidate?;
        (!same_verifier(baseline, candidate, &previous, &current)).then_some(Self {
            requirement,
            candidate_requirement,
            verifier: current.function,
        })
    }
}

pub(super) fn verifier_approved_in_plan(plan: &Graph, candidate: &Graph) -> Option<Id> {
    let (requirement, publication) = plan.entry_publication()?;
    let (candidate_requirement, current) = candidate.entry_publication()?;
    (requirement == candidate_requirement
        && matches!(
            plan.nodes.get(&requirement),
            Some(Node::Requirement { retained: true, .. })
        )
        && matches!((PublishedOutput::at_entry(plan), PublishedOutput::at_entry(candidate)),
            (Some(before), Some(after)) if before == after)
        && same_verifier(
            plan,
            candidate,
            &publication.verify_candidate?,
            &current.verify_candidate?,
        ))
    .then_some(requirement)
}

fn same_verifier(
    before: &Graph,
    after: &Graph,
    prior: &OutputVerification,
    current: &OutputVerification,
) -> bool {
    prior == current
        && same_function_slice(before, after, prior.function, None)
        && prior
            .arguments
            .iter()
            .all(|&argument| same_argument_binding(before, after, argument))
}

fn same_argument_binding(before: &Graph, after: &Graph, argument: Id) -> bool {
    let slot = |graph: &Graph| graph.entry_interface()?.positional_index(argument);
    if slot(before) != slot(after) {
        return false;
    }
    let prior = before.command_line();
    let current = after.command_line();
    let prior_parser = prior.and_then(|cli| cli.parser(argument));
    let current_parser = current.and_then(|cli| cli.parser(argument));
    if prior_parser != current_parser
        || prior_parser
            .is_some_and(|parser| !same_function_slice(before, after, parser.function, None))
    {
        return false;
    }
    let prior_choice = prior
        .and_then(|cli| cli.choice)
        .filter(|choice| choice.parameter() == argument);
    let current_choice = current
        .and_then(|cli| cli.choice)
        .filter(|choice| choice.parameter() == argument);
    prior_choice == current_choice
        && prior_choice.is_none_or(|choice| {
            let (previous, previous_default) = choice.values(before);
            let (current, current_default) = choice.values(after);
            previous_default == current_default
                && previous
                    .iter()
                    .map(|value| (value.label, value.code))
                    .eq(current.iter().map(|value| (value.label, value.code)))
        })
}
