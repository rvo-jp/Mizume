//! Merge validated Git snapshots while preserving the current branch's node IDs.
use crate::{
    check::{validate, validate_transition},
    identity::Identity,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    native,
    store::{load_snapshot, save_snapshot},
};
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
};

#[derive(Serialize)]
pub(crate) struct Receipt {
    revision: u32,
    imported_nodes: usize,
    updated_nodes: usize,
    renumbered_nodes: usize,
    renumbered: Vec<Renumbered>,
    verified_requirements: usize,
}

#[derive(Serialize)]
struct Renumbered {
    incoming: Id,
    current: Id,
}

pub(crate) fn driver(base: &Path, current: &Path, incoming: &Path) -> Outcome<Receipt> {
    let current_path = fs::canonicalize(current).map_err(load_failed)?;
    if fs::canonicalize(base).map_err(load_failed)? == current_path
        || fs::canonicalize(incoming).map_err(load_failed)? == current_path
    {
        return Err(failure(
            "invalid_merge_paths",
            None,
            "Git must supply a separate current file for the merge result",
        ));
    }
    let (candidate, receipt) = merge(
        &load_snapshot(base).map_err(load_failed)?,
        &load_snapshot(current).map_err(load_failed)?,
        &load_snapshot(incoming).map_err(load_failed)?,
    )?;
    save_snapshot(&current_path, &candidate)
        .map_err(|error| failure("save_failed", None, error.to_string()))?;
    Ok(receipt)
}

fn load_failed(error: std::io::Error) -> crate::kernel::Failure {
    failure("load_failed", None, error.to_string())
}

fn merge(base: &Graph, current: &Graph, incoming: &Graph) -> Outcome<(Graph, Receipt)> {
    let [Some(base_ids), Some(current_ids), Some(incoming_ids)] =
        [base, current, incoming].map(|graph| graph.tracked_ids.as_ref())
    else {
        return Err(no_lineage());
    };
    for (graph, ids) in [(current, current_ids), (incoming, incoming_ids)] {
        if !base_ids.same_lineage(ids)
            || graph.revision < base.revision
            || (graph.revision == base.revision && graph != base)
            || graph.next_id < base.next_id
        {
            return Err(no_lineage());
        }
    }
    for graph in [base, current, incoming] {
        validate(graph)?;
    }

    let current_by_key: BTreeMap<Identity, Id> = current
        .nodes
        .keys()
        .map(|&id| (current_ids.of(id), id))
        .collect();
    let incoming_keys: BTreeSet<_> = incoming
        .nodes
        .keys()
        .map(|&id| incoming_ids.of(id))
        .collect();
    let mut base_to_current = BTreeMap::new();
    for &id in base.nodes.keys() {
        let key = base_ids.of(id);
        let Some(&local) = current_by_key
            .get(&key)
            .filter(|_| incoming_keys.contains(&key))
        else {
            return Err(failure(
                "merge_deleted_node",
                id,
                "automatic branch merge requires the nodes of the common base on both sides",
            ));
        };
        base_to_current.insert(id, local);
    }
    let base_entry = base.entry.map(|id| base_ids.of(id));
    if current.entry.map(|id| current_ids.of(id)) != base_entry
        || incoming.entry.map(|id| incoming_ids.of(id)) != base_entry
    {
        return Err(failure(
            "merge_entry_changed",
            base.entry,
            "automatic branch merge requires the same executable entry",
        ));
    }

    let revision = current
        .revision
        .max(incoming.revision)
        .checked_add(1)
        .ok_or_else(|| {
            failure(
                "revision_exhausted",
                None,
                "no more revisions are available",
            )
        })?;
    let mut candidate = current.clone();
    candidate.revision = revision;
    candidate.next_id = current.next_id.max(incoming.next_id);
    let mut receipt = Receipt {
        revision,
        imported_nodes: 0,
        updated_nodes: 0,
        renumbered_nodes: 0,
        renumbered: Vec::new(),
        verified_requirements: 0,
    };
    let mut incoming_to_current = BTreeMap::new();
    for &id in incoming.nodes.keys() {
        let key = incoming_ids.of(id);
        let local = if let Some(&known) = current_by_key.get(&key) {
            known
        } else if id.0 >= current.next_id {
            id
        } else {
            let allocated = Id(candidate.next_id);
            candidate.next_id = candidate
                .next_id
                .checked_add(1)
                .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
            allocated
        };
        if local != id {
            receipt.renumbered_nodes += 1;
            if receipt.renumbered.len() < 8 {
                receipt.renumbered.push(Renumbered {
                    incoming: id,
                    current: local,
                });
            }
        }
        incoming_to_current.insert(id, local);
    }

    let mut originals = translate(base, &base_to_current);
    for (&id, node) in &incoming.nodes {
        let local_id = incoming_to_current[&id];
        let mut remote = node.clone();
        remote.map_ids(|other| incoming_to_current[&other]);
        match (originals.remove(&local_id), current.nodes.get(&local_id)) {
            (Some(original), Some(local)) => {
                if matches!(original, Node::Requirement { retained: true, .. })
                    && (local != &original || remote != original)
                {
                    return Err(failure(
                        "merge_retained_requirement",
                        local_id,
                        "a retained requirement revision needs an explicit decision",
                    ));
                }
                if let Some(merged) = combine(local_id, original, local, remote)? {
                    candidate.nodes.insert(local_id, merged);
                    receipt.updated_nodes += 1;
                }
            }
            (None, Some(local)) if *local == remote => {}
            (None, Some(_)) => return Err(conflict(local_id)),
            (None, None) => {
                let Identity::Allocated(origin) = incoming_ids.of(id) else {
                    return Err(no_lineage());
                };
                candidate.nodes.insert(local_id, remote);
                candidate
                    .tracked_ids
                    .as_mut()
                    .expect("lineage was checked")
                    .origins
                    .insert(local_id, origin);
                receipt.imported_nodes += 1;
            }
            (Some(_), None) => unreachable!("all base nodes have a local counterpart"),
        }
    }
    validate_transition(current, &candidate)?;
    let report = native::verify(&candidate)?;
    if !report.pending_delegations.is_empty() || !report.pending_file_effects.is_empty() {
        return Err(failure(
            "merge_pending_contract",
            None,
            "a retained structural contract is unresolved",
        ));
    }
    receipt.verified_requirements = report.passed_requirements()?.len();
    Ok((candidate, receipt))
}

fn translate(graph: &Graph, mapping: &BTreeMap<Id, Id>) -> BTreeMap<Id, Node> {
    graph
        .nodes
        .iter()
        .map(|(&id, node)| {
            let mut translated = node.clone();
            translated.map_ids(|other| mapping[&other]);
            (mapping[&id], translated)
        })
        .collect()
}

fn combine(id: Id, base: Node, local: &Node, remote: Node) -> Outcome<Option<Node>> {
    if local.role() != base.role() || remote.role() != base.role() {
        return Err(conflict(id));
    }
    if *local == remote || base == remote {
        return Ok(None);
    }
    if *local == base {
        return Ok(Some(remote));
    }
    if let (
        Node::Module {
            name,
            functions: original_functions,
            exports: original_exports,
        },
        Node::Module {
            name: local_name,
            functions: local_functions,
            exports: local_exports,
        },
        Node::Module {
            name: remote_name,
            functions: remote_functions,
            exports: remote_exports,
        },
    ) = (base, local, remote)
        && name == *local_name
        && name == remote_name
        && let Some(functions) =
            merge_members(&original_functions, local_functions, &remote_functions)
        && let Some(exports) = merge_members(&original_exports, local_exports, &remote_exports)
    {
        return Ok(Some(Node::Module {
            name,
            functions,
            exports,
        }));
    }
    Err(conflict(id))
}

fn merge_members(base: &[Id], local: &[Id], incoming: &[Id]) -> Option<Vec<Id>> {
    let preserves_order = |members: &[Id]| {
        let mut remaining = base.iter().peekable();
        for member in members {
            if remaining.peek() == Some(&member) {
                remaining.next();
            }
        }
        remaining.peek().is_none()
    };
    if !preserves_order(local) || !preserves_order(incoming) {
        return None;
    }
    let mut seen: BTreeSet<_> = local.iter().copied().collect();
    let mut merged = local.to_vec();
    merged.extend(incoming.iter().copied().filter(|&id| seen.insert(id)));
    Some(merged)
}

fn no_lineage() -> crate::kernel::Failure {
    failure(
        "incompatible_merge_lineage",
        None,
        "start identity tracking in a shared Git snapshot before changing the branches",
    )
}

fn conflict(id: Id) -> crate::kernel::Failure {
    failure(
        "branch_merge_conflict",
        id,
        "both branches changed the same node differently",
    )
}
