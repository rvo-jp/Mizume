//! Discharge compatible members of the same module requirement together.
use super::{CheckContext, Composition, Obligation};
use crate::{
    model::Id,
    native::equivalence::{proof_receipt, proves_postcondition_group},
};

const MIN_GROUP: usize = 4;
const MAX_GROUP: usize = 64;

#[derive(Default)]
pub(super) struct ModuleGroups {
    proved_until: usize,
    failed_requirement: Option<Id>,
}

impl ModuleGroups {
    pub(super) fn for_verification() -> Option<Self> {
        // Preserve evidence for unchanged members across receipt replays.
        (!proof_receipt::is_active()).then(Self::default)
    }

    // Only use group results on the ordered pass. Strict lookahead can arrive
    // out of order to satisfy the prerequisites for a compositional proof.
    pub(super) fn prove(
        &mut self,
        context: &mut CheckContext<'_>,
        obligations: &[Obligation],
        position: usize,
        composition: &Composition,
    ) -> bool {
        if position < self.proved_until {
            return true;
        }
        let obligation = &obligations[position];
        if obligation.module.is_none() || self.failed_requirement == Some(obligation.requirement) {
            return false;
        }
        let functions: Vec<_> = obligations[position..]
            .iter()
            .take(MAX_GROUP)
            .take_while(|peer| peer.requirement == obligation.requirement)
            .map(|peer| peer.function)
            .collect();
        let end = position + functions.len();
        if functions.len() < MIN_GROUP || composition.scheduled_between(position..end) {
            return false;
        }
        let candidate = context.candidate;
        let Some((commit, predicate)) = obligation.predicate() else {
            return false;
        };
        let proved = context
            .baseline(commit)
            .as_ref()
            .ok()
            .and_then(|base| base.approved_predicate(predicate).ok())
            .is_some_and(|(approved, predicate)| {
                proves_postcondition_group(approved, predicate, candidate, &functions)
            });
        if proved {
            self.proved_until = end;
        } else {
            // Failed or unknown groups do not replace checked individual witnesses.
            self.failed_requirement = Some(obligation.requirement);
        }
        proved
    }
}
