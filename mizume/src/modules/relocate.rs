use super::component::ComponentSnapshot;
use crate::{
    check::{signature_matches, validate},
    digest::{Sha256Io, encode_sha256},
    kernel::{Outcome, failure},
    model::{
        ApprovedPostcondition, BinaryLayouts, CallArguments, DeclarationKind, EdgeKind,
        FileEffectPolicy, FilePermission, Graph, Id, Node, Type,
    },
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ModuleSnapshot {
    pub(crate) snapshot: String,
    #[schemars(regex(pattern = crate::digest::SHA256_PATTERN))]
    pub(crate) sha256: String,
    #[serde(default)]
    pub(crate) scope: PinScope,
}

#[derive(Clone, Copy, Default, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(crate) enum PinScope {
    #[default]
    Snapshot,
    Module,
}

pub(crate) fn fingerprint(graph: &Graph, name: &str) -> Outcome<String> {
    let module = Module::from_snapshot(graph, name)?;
    let nodes: Vec<_> = module
        .nodes
        .iter()
        .map(|id| (id, module.node(*id)))
        .collect();
    let mut digest = Sha256Io::new(std::io::sink());
    serde_json::to_writer(&mut digest, &("mizume.module.v1", module.id, nodes))
        .map_err(|error| failure("module_fingerprint_failed", module.id, error.to_string()))?;
    Ok(encode_sha256(digest.finish()))
}

#[derive(Serialize)]
pub(crate) struct ImportedModule {
    module: Id,
    exports: BTreeMap<String, Id>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    records: BTreeMap<String, Id>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    formats: BTreeMap<String, Id>,
    nodes: usize,
}

impl ImportedModule {
    pub(super) fn export(&self, name: &str) -> Option<Id> {
        self.exports.get(name).copied()
    }

    pub(super) fn record(&self, name: &str) -> Option<Id> {
        self.records.get(name).copied()
    }

    pub(super) fn format(&self, name: &str) -> Option<Id> {
        self.formats.get(name).copied()
    }
}

#[derive(Serialize)]
pub(crate) struct UpdatedModule {
    #[serde(flatten)]
    imported: ImportedModule,
    reused_nodes: usize,
    removed_nodes: usize,
}

pub(super) fn copy(source: &Graph, name: &str, draft: &mut Graph) -> Outcome<ImportedModule> {
    let source = Module::from_snapshot(source, name)?;
    if !named(draft, name).is_empty() {
        return Err(failure(
            "module_already_present",
            None,
            "the project already has a module of that name",
        ));
    }
    source.import_into(draft)
}

pub(super) fn link(source: &Graph, name: &str, draft: &mut Graph) -> Outcome<ImportedModule> {
    let source = Module::from_snapshot(source, name)?;
    if named(draft, name).is_empty() {
        return source.import_into(draft);
    }
    let local = lookup(draft, name)?;
    Ok(source.receipt(&source.pinned_copy(draft, local, &BTreeSet::new(), &BTreeMap::new())?))
}

pub(super) fn update(
    from: &Graph,
    to: &Graph,
    name: &str,
    draft: &mut Graph,
) -> Outcome<UpdatedModule> {
    let from = Module::from_snapshot(from, name)?;
    let to = Module::from_snapshot(to, name)?;
    update_selected(from, to, draft, false)
}

pub(super) fn update_component(
    from: &ComponentSnapshot,
    to: &ComponentSnapshot,
    name: &str,
    draft: &mut Graph,
) -> Outcome<UpdatedModule> {
    let previous = Module::from_snapshot(&from.graph, name)?;
    let next = Module::from_snapshot(&to.graph, name)?;
    for (source, id) in [(from, previous.id), (to, next.id)] {
        if !source.declarations.values().any(|&declared| declared == id) {
            return Err(failure(
                "component_module_not_declared",
                None,
                format!("declare {name} in both component versions"),
            ));
        }
    }
    // Keep the old graph's IDs for authored declarations and unchanged shared
    // dependency closures. Allocation into either temporary graph is incidental.
    let mut copies = Copies::default();
    let next_owned = next.owned_nodes();
    let old_shared = previous.dependency_nodes(&previous.owned_nodes());
    let new_shared = next.dependency_nodes(&next_owned);
    for (symbol, &old) in &from.declarations {
        if let Some(&new) = to.declarations.get(symbol)
            && previous.nodes.contains(&old)
            && next.nodes.contains(&new)
            && (next_owned.contains(&new) || !old_shared.contains(&old))
            && !new_shared.contains(&new)
            && same_declaration(&from.graph.nodes[&old], &to.graph.nodes[&new])
        {
            copies.insert(new, old)?;
        }
    }
    next.reuse_dependencies(&from.graph, &mut copies, &next_owned)?;
    let mut rebased = Graph::default();
    let (ids, available) = next.assign(from.graph.next_id, copies.ids)?;
    next.install(&mut rebased, &ids, available);
    let next = Module::from_root(&rebased, ids[&next.id])?;
    update_selected(previous, next, draft, true)
}

fn update_selected(
    from: Module<'_>,
    to: Module<'_>,
    draft: &mut Graph,
    preserve_parameter_order: bool,
) -> Outcome<UpdatedModule> {
    let Node::Module { name, .. } = &from.graph.nodes[&from.id] else {
        unreachable!("selected module");
    };
    let local = lookup(draft, name)?;
    let current = from.pinned_copy(draft, local, &BTreeSet::new(), &BTreeMap::new())?;
    let mut retained = Copies::default();
    for (&source, &target) in &current {
        if to.nodes.contains(&source)
            && same_declaration(&from.graph.nodes[&source], &to.graph.nodes[&source])
        {
            retained.insert(source, target)?;
        }
    }
    to.reuse_dependencies(draft, &mut retained, &to.owned_nodes())?;
    to.reuse_unchanged_policies(&from, &current, draft, &mut retained)?;
    let reused_nodes = retained.ids.len();
    let (ids, next) = to.assign(draft.next_id, retained.ids)?;
    let shared: BTreeSet<_> = from
        .dependency_nodes(&from.owned_nodes())
        .into_iter()
        .map(|source| current[&source])
        .collect();
    for (&source, &target) in &ids {
        if shared.contains(&target)
            && !copy_matches(&to.materialize(source, &ids), &draft.nodes[&target])
        {
            return Err(failure(
                "module_dependency_conflict",
                target,
                "updating this module would change a shared dependency",
            ));
        }
    }
    let used: BTreeSet<_> = ids.values().copied().collect();
    let mut removed: BTreeSet<_> = current.iter()
        .filter_map(|(&source, &target)| {
            let retained = matches!(&draft.nodes[&target], Node::Requirement { retained: true, .. })
                && matches!(to.graph.nodes.get(&source),
                    Some(Node::Requirement { allowed_file_effects: Some(_), retained: true, targets, .. })
                    if targets.iter().any(|id| to.nodes.contains(id)));
            // Roles are shared project declarations after import. A module
            // cannot tell whether the same key was already declared locally.
            let role = matches!(&draft.nodes[&target], Node::ParameterRole { .. });
            (!used.contains(&target) && !shared.contains(&target) && !retained && !role)
                .then_some(target)
        })
        .collect();
    let mut retired_roles = BTreeSet::new();
    let mut live_role = None;
    let incoming = draft.incoming();
    for &record in &removed {
        for edge in incoming.to(record) {
            let role = edge.source;
            if !matches!(&draft.nodes[&role], Node::ParameterRole { ty: Type::Record(ty), .. } if *ty == record)
            {
                continue;
            }
            let still_used = incoming.to(role).iter().any(|reference| {
                !removed.contains(&reference.source) && !used.contains(&reference.source)
            });
            if used.contains(&role) || still_used {
                live_role.get_or_insert(role);
            } else {
                retired_roles.insert(role);
            }
        }
    }
    let public_slots = from.require_compatible(
        &to,
        draft,
        &current,
        &retired_roles,
        preserve_parameter_order,
    )?;
    if let Some(role) = live_role {
        return Err(failure(
            "module_dependency_conflict",
            role,
            "an installed reference still needs the role of a record this update removes",
        ));
    }
    removed.extend(retired_roles);
    let updates = external_bindings(&public_slots, draft, &current, &ids, &used);
    let mut revised = draft.clone();
    for id in &removed {
        revised.nodes.remove(id);
    }
    to.install(&mut revised, &ids, next);
    for (call, node) in updates {
        if revised.nodes.contains_key(&call) {
            revised.nodes.insert(call, node);
        }
    }
    let touched = removed
        .iter()
        .copied()
        .chain(ids.values().copied().filter(|id| {
            draft
                .nodes
                .get(id)
                .is_some_and(|old| old != &revised.nodes[id])
        }));
    if let Some(format) = BinaryLayouts::changed_public_format(draft, &revised, touched, Some) {
        return Err(failure(
            "module_format_changed",
            format,
            "preserve each affected published binary layout, its existing stamps and their write permissions",
        ));
    }
    *draft = revised;
    Ok(UpdatedModule {
        imported: to.receipt(&ids),
        reused_nodes,
        removed_nodes: removed.len(),
    })
}

struct ExportSlots {
    function: Id,
    positions: Vec<(Id, Id)>,
}

/// Existing clients use the compatible public slots even when the new module
/// implements them with different formal IDs. Expression order travels with
/// the client; only the formal references are relocated.
fn external_bindings(
    exports: &[ExportSlots],
    draft: &Graph,
    current: &BTreeMap<Id, Id>,
    next: &BTreeMap<Id, Id>,
    installed: &BTreeSet<Id>,
) -> Vec<(Id, Node)> {
    let mut updates = Vec::new();
    for export in exports {
        let replacements: BTreeMap<_, _> = export
            .positions
            .iter()
            .map(|(before, after)| (current[before], next[after]))
            .filter(|(before, after)| before != after)
            .collect();
        if replacements.is_empty() {
            continue;
        }
        for edge in draft.incoming().to(current[&export.function]) {
            if edge.kind != EdgeKind::Call || installed.contains(&edge.source) {
                continue;
            }
            if let Node::Call {
                function,
                args: args @ CallArguments::Bound(_),
            } = &draft.nodes[&edge.source]
            {
                let mut args = args.clone();
                args.remap_formals(&replacements);
                updates.push((
                    edge.source,
                    Node::Call {
                        function: *function,
                        args,
                    },
                ));
            }
        }
    }
    updates
}

fn same_declaration(before: &Node, after: &Node) -> bool {
    match (before, after) {
        (Node::ParameterRole { key, .. }, Node::ParameterRole { key: other, .. }) => key == other,
        _ => before.role() == after.role(),
    }
}

// Numeric IDs and display names are local. The key identifies the role
// declaration when an independently edited module reaches the same one.
fn copy_matches(expected: &Node, existing: &Node) -> bool {
    match (expected, existing) {
        (
            Node::ParameterRole { key, ty, .. },
            Node::ParameterRole {
                key: local,
                ty: actual,
                ..
            },
        ) => key == local && ty == actual,
        _ => expected == existing,
    }
}

fn named<'a>(graph: &'a Graph, name: &str) -> &'a [Id] {
    graph.nodes.named(DeclarationKind::Module, name)
}

fn lookup(graph: &Graph, name: &str) -> Outcome<Id> {
    match named(graph, name) {
        [id] => Ok(*id),
        [] => Err(failure(
            "missing_module",
            None,
            "no module has the requested name",
        )),
        _ => Err(failure(
            "ambiguous_module",
            None,
            "multiple modules have the requested name",
        )),
    }
}

#[derive(Default)]
struct Copies {
    ids: BTreeMap<Id, Id>,
    assigned: BTreeSet<Id>,
}

impl Copies {
    fn insert(&mut self, source: Id, target: Id) -> Outcome<()> {
        match self.ids.get(&source) {
            Some(previous) if *previous == target => return Ok(()),
            None if self.assigned.insert(target) => {
                self.ids.insert(source, target);
                return Ok(());
            }
            _ => {}
        }
        Err(failure(
            "module_dependency_conflict",
            target,
            "the module dependencies disagree on an existing node identity",
        ))
    }
}

// Copying closes over module ownership. Compilation has narrower reachability
// and uses the ordinary node dependencies. Requirements carry selected
// declarations into a module without extending the module's code closure.
fn dependencies(graph: &Graph, id: Id, node: &Node, mut visit: impl FnMut(Id)) {
    node.implementation_dependencies(&mut visit);
    let owner = match node {
        Node::Function { .. } => graph
            .function_memberships()
            .get(&id)
            .map(|owner| owner.module),
        Node::RecordType { .. } => graph.record_owner(id),
        Node::BinaryRecordLayout { .. } | Node::BinaryLayoutFamily { .. } => {
            graph.nodes.format_owner(id)
        }
        _ => None,
    };
    if let Some(owner) = owner {
        visit(owner);
    }
    if let Node::Module { contracts, .. } = node {
        for contract in contracts {
            if let Some(Node::Requirement {
                postcondition: Some(condition),
                ..
            }) = graph.nodes.get(contract)
                && let ApprovedPostcondition::Pinned {
                    pinned_predicate, ..
                } = condition.as_ref()
            {
                visit(pinned_predicate.function);
            }
        }
    }
}

#[derive(Default)]
struct PortableChecks {
    contract: bool,
    file_policy: bool,
}

fn portable_requirement(
    node: &Node,
    included: &BTreeSet<Id>,
    checks: PortableChecks,
) -> Option<Node> {
    let Node::Requirement {
        allowed_file_effects,
        postcondition,
        retained,
        statement,
        targets,
        ..
    } = node
    else {
        return None;
    };
    let postcondition = if checks.contract {
        postcondition.clone()
    } else {
        None
    };
    let allowed_file_effects = allowed_file_effects.as_ref().filter(|_| checks.file_policy);
    if allowed_file_effects.is_none() && postcondition.is_none() {
        return None;
    }
    let allowed_file_effects = allowed_file_effects.cloned().map(|mut policy| {
        let permissions = match &mut policy {
            FileEffectPolicy::Always(permissions) => permissions,
            FileEffectPolicy::Conditional(condition) => &mut condition.allow,
        };
        permissions.retain(|permission| match permission {
            FilePermission::Parameter { parameter, .. } => included.contains(parameter),
            _ => true,
        });
        policy
    });
    Some(Node::Requirement {
        retained: *retained,
        statement: statement.clone(),
        targets: targets
            .iter()
            .copied()
            .filter(|target| included.contains(target))
            .collect(),
        allowed_file_effects,
        preserve_reference: false,
        preserve_result_from: None,
        postcondition,
        delegation: None,
        file_read_limits: None,
        publish_output_on_success: None,
        forbid_calls: None,
        parameter_flow: None,
        expected_result: None,
        substitute: None,
        exit_code: None,
        inputs: Vec::new(),
        files: None,
        streams: None,
        argv: None,
        arguments: None,
    })
}

struct Module<'a> {
    graph: &'a Graph,
    id: Id,
    exports: &'a [Id],
    records: &'a [Id],
    contracts: &'a [Id],
    formats: &'a [Id],
    nodes: BTreeSet<Id>,
    requirements: BTreeMap<Id, Node>,
}

impl<'a> Module<'a> {
    fn from_snapshot(graph: &'a Graph, name: &str) -> Outcome<Self> {
        validate(graph)?;
        Self::from_root(graph, lookup(graph, name)?)
    }

    fn from_root(graph: &'a Graph, id: Id) -> Outcome<Self> {
        let Node::Module {
            exports,
            records,
            contracts,
            formats,
            ..
        } = &graph.nodes[&id]
        else {
            unreachable!("selected a module");
        };
        let mut nodes = BTreeSet::new();
        let mut pending = vec![id];
        while let Some(target) = pending.pop() {
            if !nodes.insert(target) {
                continue;
            }
            let node = &graph.nodes[&target];
            let supported = match node {
                Node::Function { .. } => graph.function_memberships().contains_key(&target),
                Node::NativeArchive { .. }
                | Node::CImport { .. }
                | Node::CExport { .. }
                | Node::CResource { .. }
                | Node::Hole { .. } => false,
                _ => true,
            };
            if !supported {
                return Err(failure(
                    "module_dependency_unavailable",
                    target,
                    "use complete modules with owned functions and without foreign dependencies",
                ));
            }
            dependencies(graph, target, node, |dependent| pending.push(dependent));
        }
        let incoming = graph.incoming();
        let requirements = nodes
            .iter()
            .filter_map(|&id| {
                let node = &graph.nodes[&id];
                if !matches!(node, Node::Requirement { .. }) {
                    return None;
                }
                let mut checks = PortableChecks::default();
                for edge in incoming
                    .to(id)
                    .iter()
                    .filter(|edge| nodes.contains(&edge.source))
                {
                    match edge.kind {
                        EdgeKind::ModuleContract => checks.contract = true,
                        EdgeKind::FilePolicy => checks.file_policy = true,
                        _ => {}
                    }
                }
                portable_requirement(node, &nodes, checks).map(|node| (id, node))
            })
            .collect();
        Ok(Self {
            graph,
            id,
            exports,
            records,
            contracts,
            formats,
            nodes,
            requirements,
        })
    }

    fn node(&self, id: Id) -> &Node {
        self.requirements
            .get(&id)
            .unwrap_or_else(|| &self.graph.nodes[&id])
    }

    fn import_into(&self, draft: &mut Graph) -> Outcome<ImportedModule> {
        let mut copies = Copies::default();
        self.reuse_dependencies(draft, &mut copies, &BTreeSet::new())?;
        let (ids, next) = self.assign(draft.next_id, copies.ids)?;
        // A policy may have had a narrower scope when a dependency was
        // imported on its own. Preserve that dependency's saved definition.
        for &source in self.requirements.keys() {
            let target = ids[&source];
            if let Some(existing) = draft.nodes.get(&target)
                && self.materialize(source, &ids) != *existing
            {
                return Err(failure(
                    "module_dependency_conflict",
                    target,
                    "this import would change a requirement of an existing shared dependency",
                ));
            }
        }
        self.install(draft, &ids, next);
        Ok(self.receipt(&ids))
    }

    fn modules(&self) -> impl Iterator<Item = (Id, &str)> {
        self.nodes
            .iter()
            .copied()
            .filter_map(|id| match &self.graph.nodes[&id] {
                Node::Module { name, .. } if id != self.id => Some((id, name.as_str())),
                _ => None,
            })
    }

    fn owned_nodes(&self) -> BTreeSet<Id> {
        let Node::Module { opaque_records, .. } = &self.graph.nodes[&self.id] else {
            unreachable!("selected a module");
        };
        let mut pending = vec![self.id];
        pending.extend(
            self.records
                .iter()
                .chain(opaque_records)
                .chain(self.contracts)
                .chain(self.formats),
        );
        let mut nodes = BTreeSet::new();
        while let Some(id) = pending.pop() {
            if nodes.insert(id) {
                self.node(id).children(|child, _| pending.push(child));
            }
        }
        nodes
    }

    fn dependency_nodes(&self, owned: &BTreeSet<Id>) -> BTreeSet<Id> {
        let mut pending: Vec<_> = self.modules().map(|(id, _)| id).collect();
        let mut nodes = BTreeSet::new();
        while let Some(id) = pending.pop() {
            if !owned.contains(&id) && nodes.insert(id) {
                dependencies(self.graph, id, self.node(id), |next| pending.push(next));
            }
        }
        nodes
    }

    fn reuse_dependencies(
        &self,
        draft: &Graph,
        copies: &mut Copies,
        revised: &BTreeSet<Id>,
    ) -> Outcome<()> {
        for (id, name) in self.modules() {
            if named(draft, name).is_empty() {
                continue;
            }
            let local = lookup(draft, name)?;
            let dependency = Self::from_root(self.graph, id)?;
            for (source, target) in dependency.pinned_copy(draft, local, revised, &copies.ids)? {
                copies.insert(source, target)?;
            }
        }
        for &source in &self.nodes {
            let Node::ParameterRole { key, .. } = self.node(source) else {
                continue;
            };
            let declarations = draft.nodes.role_declarations(key);
            let &[target, ..] = declarations else {
                continue;
            };
            let mut expected = self.node(source).clone();
            let mut unresolved_type = false;
            expected.map_ids(|id| {
                copies.ids.get(&id).copied().unwrap_or_else(|| {
                    unresolved_type = true;
                    id
                })
            });
            if declarations.len() != 1
                || unresolved_type
                || !copy_matches(&expected, &draft.nodes[&target])
            {
                return Err(failure(
                    "module_dependency_conflict",
                    target,
                    format!("installed parameter role {key} must have the same type"),
                ));
            }
            copies.insert(source, target)?;
        }
        Ok(())
    }

    /// Recover an unchanged policy that was kept locally when a previous
    /// version stopped using it in its path definitions.
    fn reuse_unchanged_policies(
        &self,
        previous: &Self,
        current: &BTreeMap<Id, Id>,
        draft: &Graph,
        copies: &mut Copies,
    ) -> Outcome<()> {
        for (&source, next) in &self.requirements {
            if !matches!(
                next,
                Node::Requirement {
                    allowed_file_effects: Some(_),
                    ..
                }
            ) || copies.ids.contains_key(&source)
                || previous.nodes.contains(&source)
            {
                continue;
            }
            let Some(mut prior) = previous.graph.nodes.get(&source).and_then(|node| {
                portable_requirement(
                    node,
                    &previous.nodes,
                    PortableChecks {
                        file_policy: true,
                        ..PortableChecks::default()
                    },
                )
            }) else {
                continue;
            };
            if &prior != next
                || !matches!(&prior, Node::Requirement { retained: true, targets, .. } if !targets.is_empty())
            {
                continue;
            }
            let mut all_mapped = true;
            prior.dependencies(|id| all_mapped &= current.contains_key(&id));
            if !all_mapped {
                continue;
            }
            prior.map_ids(|id| current[&id]);
            let mut candidates = draft.nodes.iter().filter_map(|(&id, rule)| {
                (rule == &prior && !copies.assigned.contains(&id)).then_some(id)
            });
            if let Some(target) = candidates.next() {
                if candidates.next().is_some() {
                    return Err(failure(
                        "module_dependency_conflict",
                        target,
                        "more than one installed requirement matches the retained file policy",
                    ));
                }
                copies.insert(source, target)?;
            }
        }
        Ok(())
    }

    fn pinned_copy(
        &self,
        draft: &Graph,
        local: Id,
        revised: &BTreeSet<Id>,
        known: &BTreeMap<Id, Id>,
    ) -> Outcome<BTreeMap<Id, Id>> {
        self.match_copy(draft, local, revised, known)
            .ok_or_else(|| {
                failure(
                    "module_base_mismatch",
                    local,
                    "the local module must match the pinned snapshot",
                )
            })
    }

    fn assign(&self, next: u32, mut ids: BTreeMap<Id, Id>) -> Outcome<(BTreeMap<Id, Id>, u32)> {
        let available = u32::try_from(self.nodes.len() - ids.len())
            .ok()
            .and_then(|count| next.checked_add(count))
            .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
        let mut fresh = (next..available).map(Id);
        for &source in &self.nodes {
            ids.entry(source)
                .or_insert_with(|| fresh.next().expect("allocated IDs for all unmapped nodes"));
        }
        Ok((ids, available))
    }

    fn materialize(&self, id: Id, ids: &BTreeMap<Id, Id>) -> Node {
        let mut node = self.node(id).clone();
        node.map_ids(|reference| ids[&reference]);
        node
    }

    fn install(&self, draft: &mut Graph, ids: &BTreeMap<Id, Id>, next: u32) {
        for (&original, &id) in ids {
            let node = self.materialize(original, ids);
            if draft
                .nodes
                .get(&id)
                .is_none_or(|existing| !copy_matches(&node, existing))
            {
                draft.nodes.insert(id, node);
            }
        }
        draft.next_id = next;
    }

    fn receipt(&self, ids: &BTreeMap<Id, Id>) -> ImportedModule {
        let exports = self
            .exports
            .iter()
            .map(|original| {
                let Node::Function { name, .. } = &self.graph.nodes[original] else {
                    unreachable!("validated module export");
                };
                (name.clone(), ids[original])
            })
            .collect();
        let records = self
            .records
            .iter()
            .map(|original| {
                let Node::RecordType { name, .. } = &self.graph.nodes[original] else {
                    unreachable!("validated public record");
                };
                (name.clone(), ids[original])
            })
            .collect();
        let formats = self
            .formats
            .iter()
            .map(|original| {
                let name = BinaryLayouts::name(&self.graph.nodes[original])
                    .expect("validated published binary format");
                (name.to_owned(), ids[original])
            })
            .collect();
        ImportedModule {
            module: ids[&self.id],
            exports,
            records,
            formats,
            nodes: ids.len(),
        }
    }

    fn match_copy(
        &self,
        draft: &Graph,
        local: Id,
        revised: &BTreeSet<Id>,
        known: &BTreeMap<Id, Id>,
    ) -> Option<BTreeMap<Id, Id>> {
        let mut pending = vec![(self.id, local)];
        let mut ids = BTreeMap::new();
        let mut assigned = BTreeSet::new();
        while let Some((source, target)) = pending.pop() {
            if let Some(&previous) = ids.get(&source) {
                if previous != target {
                    return None;
                }
                continue;
            }
            let original = self.node(source);
            let local = draft.nodes.get(&target)?;
            if original.role() != local.role() || !assigned.insert(target) {
                return None;
            }
            ids.insert(source, target);

            // A shared dependency may refer back to an owned declaration of
            // the module being updated. Preserve its binding while comparing
            // the dependency, without comparing the revised declaration body.
            if revised.contains(&source) {
                if known.get(&source) != Some(&target) {
                    return None;
                }
                continue;
            }

            let mut source_edges = Vec::new();
            let mut target_edges = Vec::new();
            dependencies(self.graph, source, original, |id| source_edges.push(id));
            dependencies(draft, target, local, |id| target_edges.push(id));
            if source_edges.len() != target_edges.len() {
                return None;
            }
            pending.extend(source_edges.into_iter().zip(target_edges));
        }
        ids.iter()
            .all(|(&source, target)| {
                revised.contains(&source)
                    || copy_matches(&self.materialize(source, &ids), &draft.nodes[target])
            })
            .then_some(ids)
    }

    fn require_compatible(
        &self,
        to: &Self,
        draft: &Graph,
        local: &BTreeMap<Id, Id>,
        retired_roles: &BTreeSet<Id>,
        preserve_parameter_order: bool,
    ) -> Outcome<Vec<ExportSlots>> {
        let incompatible = |id| {
            failure(
                "module_api_changed",
                local[&id],
                "preserve the module, existing exports, their signatures and parameter roles, and public value definitions",
            )
        };
        if self.id != to.id {
            return Err(incompatible(self.id));
        }
        for &record in self.records {
            if !to.records.contains(&record) || !self.preserves_layout(to, record, Layout::Public) {
                return Err(incompatible(record));
            }
        }
        for &id in self.contracts {
            let Node::Requirement {
                postcondition,
                targets,
                ..
            } = self.node(id)
            else {
                unreachable!("validated module contract");
            };
            let unchanged = to.contracts.contains(&id)
                && matches!(to.node(id), Node::Requirement {
                postcondition: next, targets: next_targets, ..
            } if next == postcondition && next_targets == targets);
            if !unchanged {
                return Err(failure(
                    "module_contract_changed",
                    local[&id],
                    "keep the existing exported contract and its target, inputs, and result field",
                ));
            }
        }
        let imported: BTreeSet<_> = local.values().copied().collect();
        let incoming = draft.incoming();
        let used_by_client = |id| {
            incoming.to(local[&id]).iter().any(|edge| {
                !imported.contains(&edge.source) && !retired_roles.contains(&edge.source)
            })
        };
        for &id in &self.nodes {
            if let Some(fields) = self.graph.record_fields(id)
                && (used_by_client(id) || fields.iter().copied().any(used_by_client))
                && (!to.nodes.contains(&id) || !self.preserves_layout(to, id, Layout::Public))
            {
                return Err(incompatible(id));
            }
        }
        let mut slots = Vec::new();
        for &id in self.exports {
            let Node::Function {
                name,
                params,
                returns,
                ..
            } = &self.graph.nodes[&id]
            else {
                unreachable!("validated module export");
            };
            let types = params.iter().map(|param| {
                let Node::Parameter { ty, .. } = self.graph.nodes[param] else {
                    unreachable!("validated parameter");
                };
                ty
            });
            let Some(Node::Function {
                name: next,
                params: next_params,
                ..
            }) = to.graph.nodes.get(&id)
            else {
                return Err(incompatible(id));
            };
            if !to.exports.contains(&id)
                || next != name
                || (preserve_parameter_order && next_params != params)
                || params
                    .iter()
                    .zip(next_params)
                    .any(|(&before, &after)| !self.preserves_role(to, before, after))
                || !signature_matches(to.graph, id, *returns, types.clone())
                || self.graph.result_borrow_parameter(id) != to.graph.result_borrow_parameter(id)
            {
                return Err(incompatible(id));
            }
            slots.push(ExportSlots {
                function: id,
                positions: params
                    .iter()
                    .copied()
                    .zip(next_params.iter().copied())
                    .collect(),
            });
            for ty in types.chain([*returns]) {
                if let Some(changed) = self.changed_type(to, ty, Layout::Public) {
                    return Err(incompatible(changed));
                }
            }
        }
        Ok(slots)
    }

    fn changed_type(&self, to: &Self, ty: Type, layout: Layout) -> Option<Id> {
        match ty {
            Type::Record(record) | Type::BorrowedRecord(record) => {
                (!self.preserves_layout(to, record, layout)).then_some(record)
            }
            Type::Sum(sum) => (!self.same_sum(to, sum, layout)).then_some(sum),
            Type::Choice(choice) => (!self.same_choice(to, choice)).then_some(choice),
            Type::ArrayView(view) => {
                if self.graph.nodes.get(&view) != to.graph.nodes.get(&view) {
                    Some(view)
                } else {
                    let element = self
                        .graph
                        .array_view_element(view)
                        .expect("checked array view");
                    self.changed_type(to, element, layout)
                }
            }
            _ => None,
        }
    }

    fn preserves_role(&self, to: &Self, before: Id, after: Id) -> bool {
        let Node::Parameter {
            role: Some(role), ..
        } = self.graph.nodes[&before]
        else {
            return true;
        };
        matches!(to.graph.nodes.get(&after),
            Some(Node::Parameter { role: Some(next), .. })
                if copy_matches(&self.graph.nodes[&role], &to.graph.nodes[next]))
    }

    fn preserves_layout(&self, to: &Self, record: Id, mut layout: Layout) -> bool {
        let owner = self.graph.opaque_record_owner(record);
        let next_owner = to.graph.opaque_record_owner(record);
        if owner.is_none() && next_owner == Some(to.id) {
            // Taking an existing representation private may not change it at
            // the same time. The updated graph still checks client access.
            layout = Layout::Exact;
        } else if owner != next_owner {
            return false;
        }
        if layout == Layout::Public && owner == Some(self.id) {
            return matches!((&self.graph.nodes[&record], to.graph.nodes.get(&record)),
                (Node::RecordType { name, .. }, Some(Node::RecordType { name: next, .. })) if name == next);
        }
        let (
            Some(Node::RecordType { name, fields }),
            Some(Node::RecordType {
                name: next_name,
                fields: next_fields,
            }),
        ) = (self.graph.nodes.get(&record), to.graph.nodes.get(&record))
        else {
            return false;
        };
        name == next_name
            && next_fields.starts_with(fields)
            && match layout {
                Layout::Public => next_fields[fields.len()..]
                    .iter()
                    .all(|&field| to.graph.record_default(field).is_some()),
                Layout::Exact => next_fields.len() == fields.len(),
            }
            && fields.iter().all(|id| {
                self.graph.nodes.get(id) == to.graph.nodes.get(id)
                    && match self.graph.nodes.get(id) {
                        Some(Node::RecordField { ty, .. }) => {
                            self.changed_type(to, *ty, layout).is_none()
                        }
                        _ => false,
                    }
            })
    }

    fn same_sum(&self, to: &Self, sum: Id, layout: Layout) -> bool {
        self.graph.nodes.get(&sum) == to.graph.nodes.get(&sum)
            && self.graph.sum_variants(sum).is_some_and(|variants| {
                variants
                    .iter()
                    .all(|variant| self.graph.nodes.get(variant) == to.graph.nodes.get(variant))
            })
            && self
                .graph
                .sum_payloads(sum)
                .all(|(_, ty)| self.changed_type(to, ty, layout).is_none())
    }

    fn same_choice(&self, to: &Self, choice: Id) -> bool {
        let (
            Some(Node::ChoiceType { name, variants }),
            Some(Node::ChoiceType {
                name: next,
                variants: next_variants,
            }),
        ) = (self.graph.nodes.get(&choice), to.graph.nodes.get(&choice))
        else {
            return false;
        };
        let next_variants: BTreeSet<_> = next_variants.iter().copied().collect();
        name == next
            && variants.len() == next_variants.len()
            && variants.iter().all(|id| {
                next_variants.contains(id) && self.graph.nodes.get(id) == to.graph.nodes.get(id)
            })
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Layout {
    Public,
    Exact,
}
