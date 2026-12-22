//! Derive a shared caller's postcondition from already verified callees.
use super::CheckContext;
use crate::{
    model::{ApprovedPostcondition, Graph, Id, Node},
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
    pub(super) fn new<'a>(
        graph: &Graph,
        checks: impl Iterator<Item = (Id, &'a ApprovedPostcondition)>,
    ) -> Self {
        let mut counts = BTreeMap::new();
        for (function, condition) in checks {
            if let Some(callees) = direct_composition(graph, function) {
                let approval = (condition.commit.to_ascii_lowercase(), condition.predicate);
                *counts.entry((callees, approval)).or_insert(0) += 1;
            }
        }
        Self {
            shared: counts
                .into_iter()
                .filter(|(_, count)| *count > 1)
                .map(|(goal, _)| goal)
                .collect(),
            proven: BTreeMap::new(),
            implications: BTreeMap::new(),
        }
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
                Some((baseline.historical(), *predicate))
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
