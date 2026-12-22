//! Schedule shared caller proofs and retain evidence from the current check.
use super::{CheckContext, Obligation};
use crate::{
    model::{Graph, Id},
    native::equivalence::AbstractCaller,
};
use serde::Serialize;
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BTreeSet},
};

const MAX_SHARED_CALLER_PROOFS: usize = 2;
const MAX_STRICT_LOOKAHEAD: usize = 2;

type Approval = (String, Id);

#[derive(Clone, Serialize)]
pub(super) struct Evidence {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(super) composed_from: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(super) inferred_total: Vec<Id>,
}

enum Attempt {
    Pending,
    Rejected,
    Proved(Evidence),
}

struct Group {
    caller: AbstractCaller,
    attempt: Attempt,
}

pub(super) struct Composition {
    groups: Vec<Group>,
    group_by_position: BTreeMap<usize, usize>,
    needed: BTreeSet<Id>,
    proven: BTreeMap<Id, (Id, Approval)>,
}

impl Composition {
    pub(super) fn new(
        graph: &Graph,
        checks: &[Obligation],
        strict: bool,
    ) -> (Self, BTreeMap<usize, Vec<usize>>) {
        let mut first_by_function = BTreeMap::new();
        for (position, check) in checks.iter().enumerate() {
            if check.predicate().is_some() {
                first_by_function.entry(check.function).or_insert(position);
            }
        }
        let mut candidates = BTreeMap::new();
        for (position, check) in checks.iter().enumerate() {
            let Some((commit, predicate)) = check.predicate() else {
                continue;
            };
            let Some(caller) = AbstractCaller::prepare(graph, check.function) else {
                continue;
            };
            if !caller.callees().contains(&check.function)
                && caller
                    .callees()
                    .iter()
                    .any(|id| first_by_function.contains_key(id) || caller.repeats(*id))
            {
                let approval = (commit.to_owned(), predicate);
                candidates
                    .entry((approval, caller))
                    .or_insert_with(Vec::new)
                    .push(position);
            }
        }
        let mut shared: Vec<_> = candidates
            .into_iter()
            .filter(|(_, positions)| {
                let first = checks[positions[0]].function;
                positions
                    .iter()
                    .any(|&position| checks[position].function != first)
            })
            .collect();
        // Reserve the existing budget for complete sets of declared premises.
        // Groups with unknown results are more likely to need concrete checks.
        shared.sort_by_key(|((_, caller), positions)| {
            let has_unknown_calls = caller
                .callees()
                .iter()
                .any(|id| !first_by_function.contains_key(id));
            (has_unknown_calls, Reverse(positions.len()), positions[0])
        });

        let mut groups = Vec::new();
        let mut group_by_position = BTreeMap::new();
        let mut needed = BTreeSet::new();
        let mut prerequisites = BTreeMap::new();
        let mut early = BTreeSet::new();
        for ((_, caller), positions) in shared.into_iter().take(MAX_SHARED_CALLER_PROOFS) {
            let callees = caller.callees();
            let first = positions[0];
            let later: Vec<_> = callees
                .iter()
                .filter_map(|id| first_by_function.get(id).copied())
                .filter(|&position| position > first)
                .collect();
            let extra = later
                .iter()
                .filter(|position| !early.contains(*position))
                .count();
            if !later.is_empty()
                && (!strict
                    || (extra < positions.len() && early.len() + extra <= MAX_STRICT_LOOKAHEAD))
            {
                early.extend(later.iter().copied());
                prerequisites.insert(first, later);
            }
            needed.extend(
                callees
                    .iter()
                    .copied()
                    .filter(|id| first_by_function.contains_key(id)),
            );
            for position in positions {
                group_by_position.insert(position, groups.len());
            }
            groups.push(Group {
                caller,
                attempt: Attempt::Pending,
            });
        }
        (
            Self {
                groups,
                group_by_position,
                needed,
                proven: BTreeMap::new(),
            },
            prerequisites,
        )
    }

    pub(super) fn scheduled_between(&self, range: std::ops::Range<usize>) -> bool {
        self.group_by_position.range(range).next().is_some()
    }

    pub(super) fn record(&mut self, function: Id, requirement: Id, commit: &str, predicate: Id) {
        if self.needed.contains(&function) {
            self.proven
                .entry(function)
                .or_insert_with(|| (requirement, (commit.to_owned(), predicate)));
        }
    }

    pub(super) fn prove(
        &mut self,
        context: &CheckContext<'_>,
        position: usize,
        obligation: &Obligation,
    ) -> Option<&Evidence> {
        let group = &mut self.groups[*self.group_by_position.get(&position)?];
        if matches!(group.attempt, Attempt::Pending) {
            let load = |commit: &str, predicate| {
                let baseline = context.baselines.get(commit)?.as_ref().ok()?;
                baseline.approved_predicate(predicate).ok()
            };
            let (commit, predicate) = obligation.predicate()?;
            let goal = load(commit, predicate)?;
            let mut premises = Vec::new();
            let mut evidence = Evidence {
                composed_from: Vec::new(),
                inferred_total: Vec::new(),
            };
            for &id in group.caller.callees() {
                if self.needed.contains(&id) {
                    let (requirement, (commit, predicate)) = self.proven.get(&id)?;
                    premises.push(Some(load(commit, *predicate)?));
                    evidence.composed_from.push(*requirement);
                } else {
                    premises.push(None);
                    evidence.inferred_total.push(id);
                }
            }
            group.attempt =
                if group
                    .caller
                    .proves(context.candidate, obligation.function, &premises, goal)
                {
                    Attempt::Proved(evidence)
                } else {
                    Attempt::Rejected
                };
        }
        match &group.attempt {
            Attempt::Proved(evidence) => Some(evidence),
            _ => None,
        }
    }
}
