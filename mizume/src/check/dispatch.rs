//! Prove that a direct call takes the same pure branch in two validated graphs.
use super::{bool_parameter_position, forwarding};
use crate::{
    effects::{Effect, EffectIndex},
    model::same_function_slice,
    model::{Delegation, Graph, Id, Input, Node},
};
use std::{collections::BTreeMap, sync::Arc};

struct Branches {
    flag: usize,
    delegates: [Id; 2],
}

pub(crate) struct UnchangedDispatches<'a> {
    before: &'a Graph,
    candidate: &'a Graph,
    dispatches: BTreeMap<Id, Branches>,
    effects: Option<Arc<EffectIndex>>,
    unchanged: BTreeMap<Id, bool>,
}

impl<'a> UnchangedDispatches<'a> {
    pub(crate) fn between(before: &'a Graph, candidate: &'a Graph) -> Self {
        let mut dispatches = preserved_dispatches(before, candidate);
        // An unselected branch can affect process startup through its native
        // imports. Both complete wrappers must be free of them.
        if !dispatches.is_empty() && before.has_native_imports() {
            let index = EffectIndex::of(before, false);
            dispatches.retain(|&id, _| index.witness(id, Effect::ExternalCall).is_none());
        }
        let effects = (!dispatches.is_empty() && candidate.has_native_imports())
            .then(|| EffectIndex::of(candidate, false));
        if let Some(index) = &effects {
            dispatches.retain(|&id, _| index.witness(id, Effect::ExternalCall).is_none());
        }
        Self {
            before,
            candidate,
            dispatches,
            effects,
            unchanged: BTreeMap::new(),
        }
    }

    pub(crate) fn contains(&mut self, function: Id, inputs: &[Input]) -> bool {
        let Some(dispatch) = self.dispatches.get(&function) else {
            return false;
        };
        let Some(Input::Bool(flag)) = inputs.get(dispatch.flag) else {
            return false;
        };
        let delegate = dispatch.delegates[usize::from(*flag)];
        *self.unchanged.entry(delegate).or_insert_with(|| {
            self.effects
                .get_or_insert_with(|| EffectIndex::of(self.candidate, false))
                .is_pure(delegate)
                && same_function_slice(self.before, self.candidate, delegate, None)
        })
    }
}

fn preserved_dispatches(before: &Graph, candidate: &Graph) -> BTreeMap<Id, Branches> {
    let mut dispatches = BTreeMap::new();
    for (&id, node) in &before.nodes {
        let Node::Requirement {
            retained: true,
            targets,
            delegation:
                Some(
                    wiring @ Delegation::Dispatch {
                        flag,
                        when_false,
                        when_true,
                    },
                ),
            ..
        } = node
        else {
            continue;
        };
        if candidate.nodes.get(&id) != Some(node) {
            continue;
        }
        // The flag belongs to exactly one wrapper. A C declaration may also
        // constrain this wrapper, but is not the target of a direct example.
        for &target in targets {
            let Some(Node::Function {
                params, returns, ..
            }) = before.nodes.get(&target)
            else {
                continue;
            };
            let Some(Node::Function {
                params: now,
                returns: new_return,
                ..
            }) = candidate.nodes.get(&target)
            else {
                continue;
            };
            if now != params || new_return != returns {
                continue;
            }
            if let Some(position) = bool_parameter_position(before, params, *flag)
                && forwarding::satisfies(before, target, wiring)
                && forwarding::satisfies(candidate, target, wiring)
            {
                dispatches.insert(
                    target,
                    Branches {
                        flag: position,
                        delegates: [*when_false, *when_true],
                    },
                );
            }
        }
    }
    dispatches
}
