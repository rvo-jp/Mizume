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
    pub(super) fn new(graph: &Graph, checks: &[Obligation]) -> (Self, BTreeMap<usize, [usize; 2]>) {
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
        for ((_, caller), positions) in shared.into_iter().take(MAX_SHARED_CALLER_PROOFS) {
            let callees = caller.callees();
            let dependencies = callees.map(|id| first_by_function[&id]);
            let first = positions[0];
            if dependencies.iter().any(|&dependency| dependency > first) {
                prerequisites.insert(first, dependencies);
            }
            needed.extend(callees);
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
    ) -> Option<[Id; 2]> {
        let group = &mut self.groups[*self.group_by_position.get(&position)?];
        let [source, sink] = group.caller.callees();
        let (source_requirement, (source_commit, source_predicate)) = self.proven.get(&source)?;
        let (sink_requirement, (sink_commit, sink_predicate)) = self.proven.get(&sink)?;
        let proved = if let Some(proved) = group.proved {
            proved
        } else {
            let approvals = [
                (source_commit.as_str(), *source_predicate),
                (sink_commit.as_str(), *sink_predicate),
                (obligation.commit.as_str(), obligation.predicate),
            ]
            .map(|(commit, predicate)| {
                let baseline = context.baselines.get(commit)?.as_ref().ok()?;
                baseline.approved_predicate(predicate).ok()
            });
            let [Some(source), Some(sink), Some(goal)] = approvals else {
                return None;
            };
            let proved =
                group
                    .caller
                    .proves(context.candidate, obligation.function, [source, sink, goal]);
            group.proved = Some(proved);
            proved
        };
        proved.then_some([*source_requirement, *sink_requirement])
    }
}
