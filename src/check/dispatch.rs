//! Prove that a direct call takes the same pure branch in two validated graphs.
use super::{bool_parameter_position, forwarding};
use crate::{
    effects::EffectIndex,
    library::same_function_slice,
    model::{Delegation, Graph, Id, Input, Node},
};
use std::collections::BTreeMap;

struct Branches {
    flag: usize,
    delegates: [Id; 2],
}

pub(crate) struct UnchangedDispatches<'a> {
    before: &'a Graph,
    candidate: &'a Graph,
    dispatches: BTreeMap<Id, Branches>,
    effects: Option<EffectIndex>,
    unchanged: BTreeMap<Id, bool>,
}

impl<'a> UnchangedDispatches<'a> {
    pub(crate) fn between(before: &'a Graph, candidate: &'a Graph) -> Self {
        let dispatches = if before.has_pinned_c_imports() || candidate.has_pinned_c_imports() {
            // Linkage can run initializers from code in an unselected branch.
            BTreeMap::new()
        } else {
            preserved_dispatches(before, candidate)
        };
        Self {
            before,
            candidate,
            dispatches,
            effects: None,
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
                .get_or_insert_with(|| EffectIndex::build(self.candidate, false))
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
