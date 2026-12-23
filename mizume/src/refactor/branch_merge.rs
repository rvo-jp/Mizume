//! Merge validated Git snapshots while preserving the current branch's node IDs.
use super::{
    call_contracts::{self, CallRepairs},
    parameter_flow,
    parameter_order::positional_use,
    scope,
};
use crate::{
    check::{
        parameter_flow::{CallIndex, RelayBindings},
        validate, validate_transition,
    },
    identity::{self, Identity, TrackedIds},
    kernel::{Outcome, failure},
    model::{BinaryLayoutMember, BinaryLayouts, Graph, Id, Node},
    native,
    review::proofs,
    store::{load_snapshot, parent, save_snapshot, snapshot_name},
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
    removed_nodes: usize,
    renumbered_nodes: usize,
    renumbered: Vec<Renumbered>,
    verified_requirements: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_result_equivalence: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_postconditions: Option<usize>,
    #[serde(flatten)]
    call_repairs: CallRepairs,
}

#[derive(Serialize)]
struct Renumbered {
    incoming: Id,
    current: Id,
}

pub(crate) fn driver(
    base: &Path,
    current: &Path,
    incoming: &Path,
    project: Option<&Path>,
) -> Outcome<Receipt> {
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
        project,
    )?;
    save_snapshot(&current_path, &candidate)
        .map_err(|error| failure("save_failed", None, error.to_string()))?;
    Ok(receipt)
}

fn load_failed(error: std::io::Error) -> crate::kernel::Failure {
    failure("load_failed", None, error.to_string())
}

fn merge(
    base: &Graph,
    current: &Graph,
    incoming: &Graph,
    project: Option<&Path>,
) -> Outcome<(Graph, Receipt)> {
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
    let keys = unified_keys([
        (base, base_ids),
        (current, current_ids),
        (incoming, incoming_ids),
    ])?;
    let mut base_view = Indexed::new(base, base_ids, &keys);
    let mut current_view = Indexed::new(current, current_ids, &keys);
    let mut incoming_view = Indexed::new(incoming, incoming_ids, &keys);
    index_reordered_signatures(&mut base_view, &mut current_view, &mut incoming_view);
    let mut resolved = BTreeMap::new();
    let mut changed_current = Vec::new();
    let mut changed_incoming = Vec::new();
    for (&identity, &key) in &keys {
        let label = current_view
            .handle(key)
            .or_else(|| incoming_view.handle(key))
            .or_else(|| base_view.handle(key))
            .expect("union identities have a source");
        let local = current_view.node_for_merge(key);
        let remote = incoming_view.node_for_merge(key);
        let selected = select(label, &base_view.node_for_merge(key), &local, &remote)?;
        if selected != local
            && let Some(id) = current_view.handle(key)
        {
            changed_current.push(id);
        }
        if selected != remote
            && let Some(id) = incoming_view.handle(key)
        {
            changed_incoming.push(id);
        }
        if let Some(node) = selected {
            resolved.insert(key, (identity, node));
        }
    }

    current_view.check_positional_uses(&resolved)?;
    incoming_view.check_positional_uses(&resolved)?;

    let (mut candidate, mut receipt, materialized_ids) = materialize(
        &current_view,
        &incoming_view,
        &base_view,
        revision,
        resolved,
    )?;
    if let Err(diagnostics) = validate_transition(current, &candidate) {
        let merged = Indexed::new(
            &candidate,
            candidate.tracked_ids.as_ref().expect("merged lineage"),
            &keys,
        );
        let first_generated = Id(candidate.next_id);
        (candidate, receipt.call_repairs) = call_contracts::reconcile(
            &candidate,
            current,
            diagnostics,
            |restriction, policy, wrapper| {
                [&current_view, &incoming_view]
                    .iter()
                    .any(|parent| parent.approved_forwarding(&merged, restriction, policy, wrapper))
            },
            |requirements, has_holes| {
                let base_index = CallIndex::new(base);
                requirements
                    .into_iter()
                    .map(|id| {
                        base_view
                            .approved_parameter_relays(&base_index, &merged, id, has_holes)
                            .map(|relays| (id, relays))
                    })
                    .collect()
            },
        )?;
        candidate.tracked_ids = identity::after_edits(&candidate, first_generated)?;
        receipt.record_changes(current, &candidate);
    }
    for (branch, parent, changed) in [
        ("current", &current_view, changed_current),
        ("incoming", &incoming_view, changed_incoming),
    ] {
        let relocate = |id| materialized_ids.get(&parent.unified[&id]).copied();
        if let Some(format) =
            BinaryLayouts::changed_public_format(parent.graph, &candidate, changed, relocate)
        {
            let name = BinaryLayouts::name(&parent.graph.nodes[&format])
                .expect("validated published binary format");
            return Err(failure(
                "merge_binary_format_changed",
                relocate(format),
                format!("preserve the published binary format {name} from the {branch} branch"),
            ));
        }
    }
    drop(materialized_ids);
    proofs::require_portable_postconditions(base, &candidate)?;
    proofs::require_portable_postconditions(current, &candidate)?;
    if proofs::has_checks(&candidate) {
        let (project, name) = project
            .and_then(|path| snapshot_name(path).map(|name| (path, name)))
            .ok_or_else(|| {
                failure(
                    "merge_missing_project_path",
                    None,
                    "configure the Mizume merge driver to pass %P for retained result checks",
                )
            })?;
        let destination = parent(project)
            .canonicalize()
            .map_err(load_failed)?
            .join(name);
        let checked = proofs::verify(&destination, &candidate, None)?;
        if !checked.verified_result_equivalence.is_empty() {
            receipt.verified_result_equivalence = Some(checked.verified_result_equivalence.len());
        }
        if !checked.verified_postconditions.is_empty() {
            receipt.verified_postconditions = Some(checked.verified_postconditions.len());
        }
    }
    let report = native::verify(&candidate)?;
    if !report.pending_delegations.is_empty() || !report.pending_file_effects.is_empty() {
        return Err(failure(
            "merge_pending_contract",
            None,
            "a saved structural contract is unresolved",
        ));
    }
    receipt.verified_requirements = report
        .passed_requirements_with_proofs(
            receipt.verified_result_equivalence.is_some()
                || receipt.verified_postconditions.is_some(),
        )?
        .len();
    Ok((candidate, receipt))
}

/// Compare branches in a common ID space before assigning actual output numbers.
/// Identities of nodes removed by both sides require no output allocation.
fn unified_keys(branches: [(&Graph, &TrackedIds); 3]) -> Outcome<BTreeMap<Identity, Id>> {
    let mut identities = BTreeSet::new();
    for (graph, ids) in branches {
        identities.extend(graph.nodes.keys().map(|&id| ids.of(id)));
    }
    identities
        .into_iter()
        .enumerate()
        .map(|(at, identity)| {
            let id = u32::try_from(at + 1).map_err(|_| exhausted_ids())?;
            Ok((identity, Id(id)))
        })
        .collect()
}

struct Indexed<'a> {
    graph: &'a Graph,
    handles: BTreeMap<Id, Id>,
    unified: BTreeMap<Id, Id>,
    reordered: BTreeMap<Id, Vec<Id>>,
}

impl<'a> Indexed<'a> {
    fn new(graph: &'a Graph, ids: &TrackedIds, keys: &BTreeMap<Identity, Id>) -> Self {
        let unified: BTreeMap<_, _> = graph
            .nodes
            .keys()
            .map(|&id| (id, keys[&ids.of(id)]))
            .collect();
        let handles = unified.iter().map(|(&id, &key)| (key, id)).collect();
        Self {
            graph,
            handles,
            unified,
            reordered: BTreeMap::new(),
        }
    }

    fn handle(&self, key: Id) -> Option<Id> {
        self.handles.get(&key).copied()
    }

    fn node(&self, key: Id) -> Option<Node> {
        let mut node = self.graph.nodes[&self.handle(key)?].clone();
        node.map_ids(|id| self.unified[&id]);
        Some(node)
    }

    fn parameters(&self, key: Id) -> Option<Vec<Id>> {
        let Node::Function { params, .. } = &self.graph.nodes[&self.handle(key)?] else {
            return None;
        };
        Some(params.iter().map(|id| self.unified[id]).collect())
    }

    fn node_for_merge(&self, key: Id) -> Option<Node> {
        let mut node = self.node(key)?;
        if let Node::Call { function, args } = &mut node
            && let Some(parameters) = self.reordered.get(function)
            && let Some(bound) = args.bind_legacy(parameters)
        {
            *args = bound;
        }
        Some(node)
    }

    fn check_positional_uses(&self, resolved: &BTreeMap<Id, (Identity, Node)>) -> Outcome<()> {
        for (&function, authored) in &self.reordered {
            let Some((_, Node::Function { params, .. })) = resolved.get(&function) else {
                continue;
            };
            if authored == params {
                continue;
            }
            let handle = self
                .handle(function)
                .expect("branch defines each ordered signature");
            let moved = |argument: u32| {
                let slot = argument as usize;
                authored.get(slot) != params.get(slot)
            };
            let kept = |id| {
                let key = self.unified[&id];
                match resolved.get(&key) {
                    Some((_, Node::Module { exports, .. })) => exports.contains(&function),
                    Some((_, Node::Function { .. })) => key == function,
                    Some((_, node)) => self.node(key).as_ref() == Some(node),
                    None => false,
                }
            };
            if let Some(position) = positional_use(self.graph, handle, moved, kept) {
                return Err(failure(
                    "merge_positional_signature",
                    position.node(),
                    "resolve the positional contract introduced for the other parameter order",
                ));
            }
        }
        Ok(())
    }

    fn approved_parameter_relays(
        &self,
        index: &CallIndex,
        merged: &Self,
        requirement: Id,
        has_holes: bool,
    ) -> Outcome<RelayBindings> {
        let key = merged.unified[&requirement];
        let approved = || {
            failure(
                "parameter_flow_merge_needs_approval",
                requirement,
                "automatic repair requires the same retained parameter flow in the common ancestor",
            )
        };
        let id = self.handle(key).ok_or_else(approved)?;
        if self.node(key) != merged.node(key) {
            return Err(approved());
        }
        // Node selection already requires both branches to keep the ancestor's retained rules.
        let current_handle = |old| merged.handle(self.unified[&old]);
        let approved = parameter_flow::approved_relays(self.graph, index, id, has_holes)?;
        Ok(approved
            .into_iter()
            .filter_map(|(relay, parameters)| {
                Some((
                    current_handle(relay)?,
                    parameters.into_iter().filter_map(current_handle).collect(),
                ))
            })
            .collect())
    }

    fn approved_forwarding(&self, merged: &Self, restriction: Id, policy: Id, wrapper: Id) -> bool {
        let restriction_key = merged.unified[&restriction];
        let policy_key = merged.unified[&policy];
        if self.node(restriction_key) != merged.node(restriction_key)
            || self.node(policy_key) != merged.node(policy_key)
        {
            return false;
        }
        let (Some(policy), Some(wrapper)) = (
            self.handle(policy_key),
            self.handle(merged.unified[&wrapper]),
        ) else {
            return false;
        };
        scope::verified_forwarding(self.graph, policy, wrapper)
    }
}

/// A positional call belongs to the signature of the branch that authored it.
fn index_reordered_signatures(
    base: &mut Indexed<'_>,
    current: &mut Indexed<'_>,
    incoming: &mut Indexed<'_>,
) {
    let reordered = |a: &[Id], b: &[Id]| {
        a != b
            && a.len() == b.len()
            && a.iter().collect::<BTreeSet<_>>() == b.iter().collect::<BTreeSet<_>>()
    };
    for &key in current.handles.keys() {
        let (Some(left), Some(right)) = (current.parameters(key), incoming.parameters(key)) else {
            continue;
        };
        let previous = base.parameters(key);
        let moved = if left == right {
            previous
                .as_ref()
                .is_some_and(|before| reordered(before, &left))
        } else {
            reordered(&left, &right)
        };
        if moved {
            if let Some(previous) = previous {
                base.reordered.insert(key, previous);
            }
            current.reordered.insert(key, left);
            incoming.reordered.insert(key, right);
        }
    }
}

fn select(
    id: Id,
    base: &Option<Node>,
    local: &Option<Node>,
    incoming: &Option<Node>,
) -> Outcome<Option<Node>> {
    if matches!(base, Some(Node::Requirement { retained: true, .. }))
        && (local != base || incoming != base)
    {
        return Err(failure(
            "merge_retained_requirement",
            id,
            "a retained requirement revision needs an explicit decision",
        ));
    }
    if let Some(original) = base.as_ref()
        && [local.as_ref(), incoming.as_ref()]
            .into_iter()
            .flatten()
            .any(|node| node.role() != original.role())
    {
        return Err(conflict(id));
    }
    if local == incoming || incoming == base {
        return Ok(local.clone());
    }
    if local == base {
        return Ok(incoming.clone());
    }
    if base.is_some() && (local.is_none() || incoming.is_none()) {
        return Err(failure(
            "merge_delete_conflict",
            id,
            "one branch removed the node modified by the other",
        ));
    }
    if let (
        Some(Node::BinaryLayoutFamily {
            name,
            members: original,
        }),
        Some(Node::BinaryLayoutFamily {
            name: local_name,
            members: local,
        }),
        Some(Node::BinaryLayoutFamily {
            name: incoming_name,
            members: incoming,
        }),
    ) = (base, local, incoming)
        && name == local_name
        && name == incoming_name
        && let Some(members) = merge_layout_members(original, local, incoming)
    {
        return Ok(Some(Node::BinaryLayoutFamily {
            name: name.clone(),
            members,
        }));
    }
    if let (
        Some(Node::Module {
            name,
            functions: original_functions,
            exports: original_exports,
            records: original_records,
            opaque_records: original_opaque,
            contracts: original_contracts,
            formats: original_formats,
        }),
        Some(Node::Module {
            name: local_name,
            functions: local_functions,
            exports: local_exports,
            records: local_records,
            opaque_records: local_opaque,
            contracts: local_contracts,
            formats: local_formats,
        }),
        Some(Node::Module {
            name: remote_name,
            functions: remote_functions,
            exports: remote_exports,
            records: remote_records,
            opaque_records: remote_opaque,
            contracts: remote_contracts,
            formats: remote_formats,
        }),
    ) = (base, local, incoming)
        && name == local_name
        && name == remote_name
        && let Some(functions) =
            merge_members(original_functions, local_functions, remote_functions)
        && let Some(exports) = merge_members(original_exports, local_exports, remote_exports)
        && let Some(records) = merge_members(original_records, local_records, remote_records)
        && let Some(opaque_records) = merge_members(original_opaque, local_opaque, remote_opaque)
        && let Some(contracts) =
            merge_members(original_contracts, local_contracts, remote_contracts)
        && let Some(formats) = merge_members(original_formats, local_formats, remote_formats)
    {
        return Ok(Some(Node::Module {
            name: name.clone(),
            functions,
            exports,
            records,
            opaque_records,
            contracts,
            formats,
        }));
    }
    Err(conflict(id))
}

fn materialize(
    local: &Indexed<'_>,
    remote: &Indexed<'_>,
    base: &Indexed<'_>,
    revision: u32,
    resolved: BTreeMap<Id, (Identity, Node)>,
) -> Outcome<(Graph, Receipt, BTreeMap<Id, Id>)> {
    let current = local.graph;
    let mut next_id = current.next_id.max(remote.graph.next_id);
    let mut ids = BTreeMap::new();
    let mut receipt = Receipt {
        revision,
        imported_nodes: 0,
        updated_nodes: 0,
        removed_nodes: 0,
        renumbered_nodes: 0,
        renumbered: Vec::new(),
        verified_requirements: 0,
        verified_result_equivalence: None,
        verified_postconditions: None,
        call_repairs: CallRepairs::default(),
    };
    for &key in resolved.keys() {
        let from = remote.handle(key);
        let id = if let Some(id) = local.handle(key) {
            id
        } else if let Some(id) = from.filter(|id| id.0 >= current.next_id) {
            id
        } else {
            let id = Id(next_id);
            next_id = next_id.checked_add(1).ok_or_else(exhausted_ids)?;
            id
        };
        if let Some(original) = from.filter(|original| *original != id) {
            receipt.renumbered_nodes += 1;
            if receipt.renumbered.len() < 8 {
                receipt.renumbered.push(Renumbered {
                    incoming: original,
                    current: id,
                });
            }
        }
        ids.insert(key, id);
    }
    let mut candidate = Graph {
        format: current.format,
        revision,
        next_id,
        entry: current.entry,
        nodes: Default::default(),
        tracked_ids: current.tracked_ids.clone(),
    };
    let tracked = candidate.tracked_ids.as_mut().expect("lineage was checked");
    tracked.origins.clear();
    for (key, (identity, mut node)) in resolved {
        let handle = ids[&key];
        let mut missing = None;
        node.map_ids(|reference| {
            ids.get(&reference).copied().unwrap_or_else(|| {
                missing.get_or_insert(reference);
                Id(0)
            })
        });
        if let Some(reference) = missing {
            let removed = base
                .handle(reference)
                .or_else(|| local.handle(reference))
                .or_else(|| remote.handle(reference))
                .expect("resolved nodes use a source reference");
            return Err(failure(
                "merge_removed_reference",
                local.handle(key).unwrap_or(handle),
                format!("the merged node still refers to removed node {removed}"),
            ));
        }
        match current.nodes.get(&handle) {
            Some(prior) if prior != &node => receipt.updated_nodes += 1,
            None => receipt.imported_nodes += 1,
            _ => {}
        }
        if let Identity::Allocated(origin) = identity {
            tracked.origins.insert(handle, origin);
        } else if local.handle(key).is_none() {
            return Err(no_lineage());
        }
        candidate.nodes.insert(handle, node);
    }
    receipt.removed_nodes = current.nodes.len() + receipt.imported_nodes - candidate.nodes.len();
    Ok((candidate, receipt, ids))
}

impl Receipt {
    fn record_changes(&mut self, current: &Graph, candidate: &Graph) {
        self.imported_nodes = 0;
        self.updated_nodes = 0;
        for (id, node) in &candidate.nodes {
            match current.nodes.get(id) {
                Some(prior) if prior != node => self.updated_nodes += 1,
                None => self.imported_nodes += 1,
                _ => {}
            }
        }
    }
}

fn merge_members(base: &[Id], local: &[Id], incoming: &[Id]) -> Option<Vec<Id>> {
    let positions: BTreeMap<_, _> = base.iter().enumerate().map(|(at, &id)| (id, at)).collect();
    let preserves_order = |members: &[Id]| {
        members
            .iter()
            .filter_map(|id| positions.get(id))
            .is_sorted()
    };
    if !preserves_order(local) || !preserves_order(incoming) {
        return None;
    }
    let right: BTreeSet<_> = incoming.iter().copied().collect();
    let mut merged: Vec<_> = local
        .iter()
        .copied()
        .filter(|id| !positions.contains_key(id) || right.contains(id))
        .collect();
    let mut seen: BTreeSet<_> = merged.iter().copied().collect();
    merged.extend(
        incoming
            .iter()
            .copied()
            .filter(|id| !positions.contains_key(id) && seen.insert(*id)),
    );
    Some(merged)
}

fn merge_layout_members(
    base: &[BinaryLayoutMember],
    local: &[BinaryLayoutMember],
    incoming: &[BinaryLayoutMember],
) -> Option<Vec<BinaryLayoutMember>> {
    let [base, local, incoming] = [base, local, incoming].map(|members| {
        BTreeMap::from_iter(
            members
                .iter()
                .map(|member| (member.layout, member.writable)),
        )
    });
    let layouts: BTreeSet<_> = base
        .keys()
        .chain(local.keys())
        .chain(incoming.keys())
        .copied()
        .collect();
    let mut members = Vec::new();
    for layout in layouts {
        let (before, left, right) = (base.get(&layout), local.get(&layout), incoming.get(&layout));
        let choice = if left == right || right == before {
            left
        } else if left == before {
            right
        } else {
            return None;
        };
        if let Some(&writable) = choice {
            members.push(BinaryLayoutMember { layout, writable });
        }
    }
    Some(members)
}

fn exhausted_ids() -> crate::kernel::Failure {
    failure("id_exhausted", None, "no more node IDs are available")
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
