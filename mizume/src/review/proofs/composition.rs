//! Schedule shared caller proofs and retain evidence from the current check.
use super::{CheckContext, Obligation};
use crate::{
    model::{Graph, Id},
    native::equivalence::AbstractCaller,
};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BTreeSet},
};

const MAX_SHARED_CALLER_PROOFS: usize = 2;
const MAX_STRICT_LOOKAHEAD: usize = 2;

type Approval = (String, Id);

struct Group {
    caller: AbstractCaller,
    proved: Option<bool>,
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
            first_by_function.entry(check.function).or_insert(position);
        }
        let mut candidates = BTreeMap::new();
        for (position, check) in checks.iter().enumerate() {
            let Some(caller) = AbstractCaller::prepare(graph, check.function) else {
                continue;
            };
            if caller
                .callees()
                .iter()
                .all(|id| *id != check.function && first_by_function.contains_key(id))
            {
                let approval = (check.commit.clone(), check.predicate);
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
        // Spend the solver budget where a successful proof discharges the most obligations.
        shared.sort_by_key(|(_, positions)| (Reverse(positions.len()), positions[0]));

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
                .map(|id| first_by_function[id])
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
            needed.extend(callees.iter().copied());
            for position in positions {
                group_by_position.insert(position, groups.len());
            }
            groups.push(Group {
                caller,
                proved: None,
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
    ) -> Option<Vec<Id>> {
        let group = &mut self.groups[*self.group_by_position.get(&position)?];
        let verified = group
            .caller
            .callees()
            .iter()
            .map(|id| self.proven.get(id))
            .collect::<Option<Vec<_>>>()?;
        let proved = if let Some(proved) = group.proved {
            proved
        } else {
            let load = |commit: &str, predicate| {
                let baseline = context.baselines.get(commit)?.as_ref().ok()?;
                baseline.approved_predicate(predicate).ok()
            };
            let premises: Vec<_> = verified
                .iter()
                .map(|(_, (commit, predicate))| load(commit, *predicate))
                .collect::<Option<_>>()?;
            let goal = load(&obligation.commit, obligation.predicate)?;
            let proved =
                group
                    .caller
                    .proves(context.candidate, obligation.function, &premises, goal);
            group.proved = Some(proved);
            proved
        };
        proved.then(|| {
            verified
                .iter()
                .map(|(requirement, _)| *requirement)
                .collect()
        })
    }
}
