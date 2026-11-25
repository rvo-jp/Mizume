//! Three-way integration for branches with unchanged structure and scalar literal edits.
use crate::{
    check::validate,
    diagnostic::{Diagnostic, LiteralConflict},
    kernel::{Outcome, failure},
    model::{Graph, Id, Literal},
    native,
};
use serde::Serialize;

#[derive(Serialize)]
pub(crate) struct Merge {
    base_revision: u32,
    incoming_revision: u32,
    applied: usize,
    already_applied: usize,
}

pub(crate) fn merge(
    draft: &mut Graph,
    base: &Graph,
    incoming: &Graph,
) -> Outcome<(Merge, Vec<Id>)> {
    validate(base)?;
    for graph in [incoming, &*draft] {
        validate(graph)?;
        if graph.revision < base.revision
            || (graph.revision == base.revision && graph != base)
            || graph.next_id != base.next_id
            || graph.entry != base.entry
            || graph.tracked_ids != base.tracked_ids
            || graph.nodes.keys().ne(base.nodes.keys())
        {
            return Err(failure(
                "incompatible_merge_base",
                None,
                "use a common base with matching IDs and entry and a later revision for each changed branch",
            ));
        }
    }
    let mut candidate = draft.clone();
    let mut receipt = Merge {
        base_revision: base.revision,
        incoming_revision: incoming.revision,
        applied: 0,
        already_applied: 0,
    };
    for (&id, original) in &base.nodes {
        let local = &draft.nodes[&id];
        let remote = &incoming.nodes[&id];
        if original == local && original == remote {
            continue;
        }
        let [Some(base_value), Some(current), Some(proposed)] =
            [original, local, remote].map(Literal::from_node)
        else {
            return Err(unsupported(id));
        };
        if current.ty() != base_value.ty() || proposed.ty() != base_value.ty() {
            return Err(unsupported(id));
        }
        if proposed == base_value {
            continue;
        }
        if current == proposed {
            receipt.already_applied += 1;
        } else if current == base_value {
            candidate.nodes.insert(id, remote.clone());
            receipt.applied += 1;
        } else {
            let mut diagnostic = Diagnostic::new(
                "literal_merge_conflict",
                id,
                "both branches changed this literal to different values",
            );
            diagnostic.literal_conflict = Some(LiteralConflict {
                base: base_value,
                current,
                incoming: proposed,
            });
            return Err(vec![diagnostic]);
        }
    }
    validate(&candidate)?;
    let passed = native::verify(&candidate)?.passed_requirements()?;
    *draft = candidate;
    Ok((receipt, passed))
}

fn unsupported(id: Id) -> crate::kernel::Failure {
    failure(
        "unsupported_merge_change",
        id,
        "only same-type i32, bool and size literal edits are supported",
    )
}
