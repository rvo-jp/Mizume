//! Compare the executable verifier separately from the retained rule that selects it.
use super::rules;
use crate::model::{Graph, Id, Node, OutputVerification, same_function_slice};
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
        && rules::same_publication(plan, candidate)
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
            .all(|&argument| same_argument_decoder(before, after, argument))
}

fn same_argument_decoder(before: &Graph, after: &Graph, argument: Id) -> bool {
    let slot = |graph: &Graph| {
        graph
            .entry_interface()?
            .positionals()
            .position(|id| id == argument)
    };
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
