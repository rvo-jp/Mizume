//! Refine native example impact using retained, validated dispatch contracts.
use super::{Change, Item, Requirement, alignment::AlignedBase};
use crate::{
    check::bool_parameter_position,
    effects::EffectIndex,
    library::same_function_slice,
    model::{Delegation, Graph, Id, Input, Node},
};
use std::collections::{BTreeMap, BTreeSet};

struct Dispatch {
    flag: usize,
    delegates: [Id; 2],
}

pub(super) fn unchanged(
    baseline: &AlignedBase,
    candidate: &Graph,
    requirements: &BTreeMap<Id, Item<Requirement>>,
    baseline_pending: &BTreeSet<Id>,
    candidate_pending: &BTreeSet<Id>,
) -> BTreeSet<Id> {
    let before = &baseline.graph;
    let dispatches: BTreeMap<_, _> = before.nodes.iter().filter_map(|(&id, node)| {
        let Node::Requirement {
            retained: true, targets, delegation: Some(Delegation::Dispatch { flag, when_false, when_true }), ..
        } = node else { return None; };
        if baseline_pending.contains(&baseline.source_id(id)) || candidate_pending.contains(&id)
            || candidate.nodes.get(&id) != Some(node) {
            return None;
        }
        let wiring = |target| {
            let Some(Node::Function { params, returns, .. }) = before.nodes.get(&target) else { return None; };
            if !matches!(candidate.nodes.get(&target), Some(Node::Function {params: now, returns: ty, ..})
                if now == params && ty == returns) {
                return None;
            }
            let flag = bool_parameter_position(before, params, *flag)?;
            Some((target, Dispatch { flag, delegates: [*when_false, *when_true] }))
        };
        // Only a direct example can read the Boolean flag without evaluating a caller.
        targets.iter().copied().find_map(wiring)
    }).collect();
    if dispatches.is_empty() {
        return BTreeSet::new();
    }
    let effects = EffectIndex::build(candidate, false);
    let mut unchanged = BTreeMap::new();
    requirements
        .values()
        .filter_map(|row| {
            if row.change != Change::Affected
                || !row
                    .before
                    .is_some_and(|requirement| requirement.retained && requirement.native_example)
            {
                return None;
            }
            let Node::Requirement {
                targets,
                inputs,
                expected_result: Some(_),
                substitute: None,
                ..
            } = &before.nodes[&row.id]
            else {
                return None;
            };
            let [target] = targets.as_slice() else {
                return None;
            };
            let dispatch = dispatches.get(target)?;
            let Input::Bool(value) = inputs[dispatch.flag] else {
                return None;
            };
            let delegate = dispatch.delegates[usize::from(value)];
            let equal = *unchanged.entry(delegate).or_insert_with(|| {
                effects.is_pure(delegate) && same_function_slice(before, candidate, delegate, None)
            });
            equal.then_some(row.id)
        })
        .collect()
}
