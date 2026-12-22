//! Merge validated Git snapshots while preserving the current branch's node IDs.
use super::{
    parameter_flow,
    scope::{self, MergeScopeRepair},
};
use crate::{
    check::{
        delegation_wrapper, forwarding, parameter_flow::CallIndex, validate, validate_transition,
    },
    identity::{self, Identity, TrackedIds},
    kernel::{Failure, Outcome, failure},
    model::{Graph, Id, Node},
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
    #[serde(skip_serializing_if = "Option::is_none")]
    call_scope_replay: Option<MergeScopeRepair>,
    #[serde(skip_serializing_if = "Option::is_none")]
    parameter_flow_replay: Option<parameter_flow::Repair>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    parameter_flow_replays: Vec<parameter_flow::Repair>,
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
    let base_view = Indexed::new(base, base_ids, &keys);
    let current_view = Indexed::new(current, current_ids, &keys);
    let incoming_view = Indexed::new(incoming, incoming_ids, &keys);
    let mut resolved = BTreeMap::new();
    for (&identity, &key) in &keys {
        let label = current_view
            .handle(key)
            .or_else(|| incoming_view.handle(key))
            .or_else(|| base_view.handle(key))
            .expect("union identities have a source");
        if let Some(node) = select(
            label,
            base_view.node(key),
            current_view.node(key),
            incoming_view.node(key),
        )? {
            resolved.insert(key, (identity, node));
        }
    }

    let (mut candidate, mut receipt) = materialize(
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
        candidate = reconcile_call_contracts(
            &base_view,
            [&current_view, &incoming_view],
            &merged,
            diagnostics,
            &mut receipt,
        )?;
        receipt.record_changes(current, &candidate);
    }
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

fn reconcile_call_contracts(
    base: &Indexed<'_>,
    parents: [&Indexed<'_>; 2],
    merged: &Indexed<'_>,
    mut diagnostics: Failure,
    receipt: &mut Receipt,
) -> Outcome<Graph> {
    let current = parents[0].graph;
    let first_generated = Id(merged.graph.next_id);
    let mut candidate = merged.graph.clone();
    if diagnostics.iter().any(scope::is_violation) {
        if diagnostics
            .iter()
            .any(|issue| !scope::is_violation(issue) && issue.parameter_flow_requirement.is_none())
        {
            return Err(diagnostics);
        }
        let violations = diagnostics
            .into_iter()
            .filter(scope::is_violation)
            .collect();
        let plan = scope::plan_merge(&candidate, violations, |restriction, policy, wrapper| {
            parents
                .iter()
                .any(|parent| parent.approved_forwarding(merged, restriction, policy, wrapper))
        })?;
        receipt.call_scope_replay = Some(plan.apply(&mut candidate)?);
        // Retargeting a call can add or remove a path governed by a parameter
        // flow. Discover those violations on the transformed call graph.
        diagnostics = validate_transition(current, &candidate)
            .err()
            .unwrap_or_default();
    }

    if !diagnostics.is_empty() {
        let Some(requirements) = parameter_flow::violated_requirements(&diagnostics) else {
            return Err(diagnostics);
        };
        let base_index = CallIndex::new(base.graph);
        let replay = (|| {
            let known = requirements
                .into_iter()
                .map(|id| {
                    base.approved_parameter_relays(&base_index, merged, id)
                        .map(|relays| (id, relays))
                })
                .collect::<Outcome<BTreeMap<_, _>>>()?;
            parameter_flow::repair_flows(&candidate, known.iter().map(|(&id, relays)| (id, relays)))
        })();
        let (updated, mut reports) = replay.map_err(|reason| {
            diagnostics.extend(reason);
            diagnostics
        })?;
        candidate = updated;
        if reports.len() == 1 {
            receipt.parameter_flow_replay = reports.pop();
        } else {
            receipt.parameter_flow_replays = reports;
        }
    }
    candidate.tracked_ids = identity::after_edits(&candidate, first_generated)?;
    validate_transition(current, &candidate)?;
    Ok(candidate)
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

    fn approved_parameter_relays(
        &self,
        index: &CallIndex,
        merged: &Self,
        requirement: Id,
    ) -> Outcome<BTreeSet<Id>> {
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
        let scope = parameter_flow::approved_relays(self.graph, index, id)?;
        Ok(scope
            .into_iter()
            .filter_map(|old| merged.handle(self.unified[&old]))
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
        let Node::Requirement {
            targets,
            delegation: Some(spec),
            ..
        } = &self.graph.nodes[&policy]
        else {
            return false;
        };
        targets
            .iter()
            .any(|&target| delegation_wrapper(self.graph, target) == wrapper)
            && forwarding::satisfies(self.graph, wrapper, spec)
    }
}

fn select(
    id: Id,
    base: Option<Node>,
    local: Option<Node>,
    incoming: Option<Node>,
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
        return Ok(local);
    }
    if local == base {
        return Ok(incoming);
    }
    if base.is_some() && (local.is_none() || incoming.is_none()) {
        return Err(failure(
            "merge_delete_conflict",
            id,
            "one branch removed the node modified by the other",
        ));
    }
    if let (
        Some(Node::Module {
            name,
            functions: original_functions,
            exports: original_exports,
            opaque_records: original_records,
        }),
        Some(Node::Module {
            name: local_name,
            functions: local_functions,
            exports: local_exports,
            opaque_records: local_records,
        }),
        Some(Node::Module {
            name: remote_name,
            functions: remote_functions,
            exports: remote_exports,
            opaque_records: remote_records,
        }),
    ) = (base, local, incoming)
        && name == local_name
        && name == remote_name
        && let Some(functions) =
            merge_members(&original_functions, &local_functions, &remote_functions)
        && let Some(exports) = merge_members(&original_exports, &local_exports, &remote_exports)
        && let Some(opaque_records) =
            merge_members(&original_records, &local_records, &remote_records)
    {
        return Ok(Some(Node::Module {
            name,
            functions,
            exports,
            opaque_records,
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
) -> Outcome<(Graph, Receipt)> {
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
        call_scope_replay: None,
        parameter_flow_replay: None,
        parameter_flow_replays: Vec::new(),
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
    Ok((candidate, receipt))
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
