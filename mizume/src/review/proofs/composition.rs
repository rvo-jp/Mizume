//! Derive a shared caller's postcondition from already verified callees.
use super::{CheckContext, Obligation};
use crate::{
    model::{Graph, Id, Node},
    native::equivalence::proves_implication,
};
use std::collections::{BTreeMap, BTreeSet};

const MAX_IMPLICATIONS: usize = 2;

type Approval = (String, Id);
type Goal = ([Id; 2], Approval);

pub(super) struct Composition {
    shared: BTreeSet<Goal>,
    proven: BTreeMap<Id, (Id, Approval)>,
    implications: BTreeMap<[Approval; 3], bool>,
}

impl Composition {
    pub(super) fn new(graph: &Graph, checks: &[Obligation]) -> (Self, BTreeMap<usize, [usize; 2]>) {
        let mut groups = BTreeMap::new();
        for (position, check) in checks.iter().enumerate() {
            if let Some(callees) = direct_composition(graph, check.function) {
                let approval = (check.commit.clone(), check.predicate);
                groups.entry((callees, approval)).or_insert((position, 0)).1 += 1;
            }
        }
        groups.retain(|_, (_, count)| *count > 1);
        let mut first_by_function = BTreeMap::new();
        if !groups.is_empty() {
            for (position, check) in checks.iter().enumerate() {
                first_by_function.entry(check.function).or_insert(position);
            }
        }
        let prerequisites = groups
            .iter()
            .filter_map(|((callees, _), (first, _))| {
                let [source, consumer] =
                    callees.map(|function| first_by_function.get(&function).copied());
                let (source, consumer) = (source?, consumer?);
                (source > *first || consumer > *first).then_some((*first, [source, consumer]))
            })
            .collect::<BTreeMap<_, _>>()
            .into_iter()
            .take(MAX_IMPLICATIONS)
            .collect();
        (
            Self {
                shared: groups.into_keys().collect(),
                proven: BTreeMap::new(),
                implications: BTreeMap::new(),
            },
            prerequisites,
        )
    }

    pub(super) fn record(&mut self, function: Id, requirement: Id, commit: &str, predicate: Id) {
        if !self.shared.is_empty() {
            self.proven
                .entry(function)
                .or_insert_with(|| (requirement, (commit.to_owned(), predicate)));
        }
    }

    pub(super) fn prove(
        &mut self,
        context: &CheckContext<'_>,
        function: Id,
        commit: &str,
        predicate: Id,
    ) -> Option<[Id; 2]> {
        if self.shared.is_empty() {
            return None;
        }
        let callees = direct_composition(context.candidate, function)?;
        let goal = (callees, (commit.to_owned(), predicate));
        if !self.shared.contains(&goal) {
            return None;
        }
        let [producer, consumer] = callees;
        let (producer_requirement, producer) = self.proven.get(&producer)?;
        let (consumer_requirement, consumer) = self.proven.get(&consumer)?;
        let approvals = [producer.clone(), consumer.clone(), goal.1];
        let implied = if let Some(&known) = self.implications.get(&approvals) {
            known
        } else if self.implications.len() == MAX_IMPLICATIONS {
            return None;
        } else {
            let loaded = approvals.each_ref().map(|(commit, predicate)| {
                let baseline = context.baselines.get(commit)?.as_ref().ok()?;
                baseline.approved_predicate(*predicate).ok()
            });
            let [Some(producer), Some(consumer), Some(conclusion)] = loaded else {
                return None;
            };
            let implied = proves_implication([producer, consumer, conclusion]);
            self.implications.insert(approvals, implied);
            implied
        };
        implied.then_some([*producer_requirement, *consumer_requirement])
    }
}

fn direct_composition(graph: &Graph, target: Id) -> Option<[Id; 2]> {
    let Node::Function {
        params,
        body,
        result,
        ..
    } = graph.nodes.get(&target)?
    else {
        return None;
    };
    if !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty()) {
        return None;
    }
    let Node::Call {
        function: consumer,
        args,
    } = graph.nodes.get(result)?
    else {
        return None;
    };
    let [intermediate] = args.as_slice() else {
        return None;
    };
    let Node::Call {
        function: producer,
        args,
    } = graph.nodes.get(intermediate)?
    else {
        return None;
    };
    if args.len() != params.len() || args.iter().zip(params).any(|(argument, parameter)| {
        !matches!(graph.nodes.get(argument), Some(Node::Read { binding }) if binding == parameter)
    }) {
        return None;
    }
    Some([*producer, *consumer])
}
