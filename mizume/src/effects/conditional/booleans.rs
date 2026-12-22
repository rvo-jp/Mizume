//! Local facts and cached Boolean evaluation for one effect check.
use crate::{
    check::MAX_DEPTH,
    effects::MAX_GUARDED_WORK,
    model::{Graph, Id, Node, Operator},
};
use std::{
    collections::{BTreeMap, BTreeSet},
    rc::Rc,
};

#[derive(Clone, Copy, Default, Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct Known(usize);

type Bindings = Rc<[(Id, bool)]>;

#[derive(Default)]
pub(super) struct BooleanFacts {
    bindings: Vec<Bindings>,
    contexts: BTreeMap<Bindings, Known>,
    constants: BTreeMap<(Known, Id), Option<bool>>,
}

impl BooleanFacts {
    /// Share a compact identity for equal facts. Comparing a memo key never
    /// compares all forwarded Boolean values again.
    pub(super) fn intern(&mut self, mut facts: Vec<(Id, bool)>) -> Known {
        if facts.is_empty() {
            return Known::default();
        }
        facts.sort_unstable_by_key(|&(parameter, _)| parameter);
        if let Some(&known) = self.contexts.get(facts.as_slice()) {
            return known;
        }
        let known = Known(self.bindings.len() + 1);
        let bindings = Rc::from(facts);
        self.bindings.push(Rc::clone(&bindings));
        self.contexts.insert(bindings, known);
        known
    }

    fn bindings_for(bindings: &[Bindings], known: Known) -> &[(Id, bool)] {
        known
            .0
            .checked_sub(1)
            .map_or(&[], |position| &bindings[position])
    }

    pub(super) fn value(&self, known: Known, binding: Id) -> Option<bool> {
        binding_value(Self::bindings_for(&self.bindings, known), binding)
    }

    pub(super) fn evaluate(
        &mut self,
        graph: &Graph,
        assigned: &BTreeSet<Id>,
        known: Known,
        node: Id,
    ) -> Option<bool> {
        let bindings = Self::bindings_for(&self.bindings, known);
        known_boolean(
            graph,
            assigned,
            &mut self.constants,
            known,
            bindings,
            node,
            0,
        )
    }
}

fn binding_value(bindings: &[(Id, bool)], binding: Id) -> Option<bool> {
    bindings
        .binary_search_by_key(&binding, |&(parameter, _)| parameter)
        .ok()
        .map(|at| bindings[at].1)
}

fn known_boolean(
    graph: &Graph,
    assigned: &BTreeSet<Id>,
    constants: &mut BTreeMap<(Known, Id), Option<bool>>,
    known: Known,
    bindings: &[(Id, bool)],
    node: Id,
    depth: usize,
) -> Option<bool> {
    let key = (known, node);
    if let Some(value) = constants.get(&key) {
        return *value;
    }
    if depth >= MAX_DEPTH || constants.len() >= MAX_GUARDED_WORK {
        return None;
    }
    let mut value = |id| known_boolean(graph, assigned, constants, known, bindings, id, depth + 1);
    let result = match graph.nodes[&node] {
        Node::Bool { value } => Some(value),
        Node::IfValue {
            condition,
            when_true,
            when_false,
            ..
        } => {
            let chosen = if value(condition)? {
                when_true
            } else {
                when_false
            };
            value(chosen)
        }

        Node::Read { binding } => {
            if let Some(value) = binding_value(bindings, binding) {
                return Some(value);
            }
            if assigned.contains(&binding) {
                return None;
            }
            match graph.nodes[&binding] {
                Node::Let { value: initial, .. } => value(initial),
                _ => None,
            }
        }
        Node::Binary {
            op: Operator::And,
            left,
            right,
        } => match (value(left), value(right)) {
            (Some(false), _) | (_, Some(false)) => Some(false),
            (Some(true), other) | (other, Some(true)) => other,
            _ => None,
        },
        Node::Binary {
            op: Operator::Or,
            left,
            right,
        } => match (value(left), value(right)) {
            (Some(true), _) | (_, Some(true)) => Some(true),
            (Some(false), other) | (other, Some(false)) => other,
            _ => None,
        },
        _ => None,
    };
    constants.insert(key, result);
    result
}
