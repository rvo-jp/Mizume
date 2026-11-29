use crate::{
    check::{signature_matches, validate},
    kernel::{Outcome, failure},
    model::{DeclarationKind, Graph, Id, Node, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ModuleSnapshot {
    pub(crate) snapshot: String,
    #[schemars(regex(pattern = crate::digest::SHA256_PATTERN))]
    pub(crate) sha256: String,
}

#[derive(Serialize)]
pub(crate) struct ImportedModule {
    module: Id,
    exports: BTreeMap<String, Id>,
    nodes: usize,
}

impl ImportedModule {
    pub(crate) fn export(&self, name: &str) -> Option<Id> {
        self.exports.get(name).copied()
    }
}

#[derive(Serialize)]
pub(crate) struct UpdatedModule {
    #[serde(flatten)]
    imported: ImportedModule,
    reused_nodes: usize,
    removed_nodes: usize,
}

pub(crate) fn copy(source: &Graph, name: &str, draft: &mut Graph) -> Outcome<ImportedModule> {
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

pub(crate) fn link(source: &Graph, name: &str, draft: &mut Graph) -> Outcome<ImportedModule> {
    let source = Module::from_snapshot(source, name)?;
    if named(draft, name).is_empty() {
        return source.import_into(draft);
    }
    let local = lookup(draft, name)?;
    Ok(source.receipt(&source.pinned_copy(draft, local)?))
}

pub(crate) fn update(
    from: &Graph,
    to: &Graph,
    name: &str,
    draft: &mut Graph,
) -> Outcome<UpdatedModule> {
    let from = Module::from_snapshot(from, name)?;
    let to = Module::from_snapshot(to, name)?;
    let local = lookup(draft, name)?;
    let current = from.pinned_copy(draft, local)?;
    from.require_compatible(&to, &current)?;

    let surviving: BTreeMap<_, _> = current
        .iter()
        .filter(|(source, _)| {
            to.nodes.contains(source)
                && from.graph.nodes[source].role() == to.graph.nodes[source].role()
        })
        .map(|(&source, &target)| (source, target))
        .collect();
    let reused_nodes = surviving.len();
    let removed: Vec<_> = current
        .iter()
        .filter_map(|(source, &target)| (!surviving.contains_key(source)).then_some(target))
        .collect();
    let (ids, next) = to.assign(draft.next_id, surviving)?;
    for id in &removed {
        draft.nodes.remove(id);
    }
    to.install(draft, &ids, next);
    Ok(UpdatedModule {
        imported: to.receipt(&ids),
        reused_nodes,
        removed_nodes: removed.len(),
    })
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

struct Module<'a> {
    graph: &'a Graph,
    id: Id,
    exports: &'a [Id],
    nodes: BTreeSet<Id>,
}

impl<'a> Module<'a> {
    fn from_snapshot(graph: &'a Graph, name: &str) -> Outcome<Self> {
        validate(graph)?;
        let id = lookup(graph, name)?;
        let Node::Module {
            functions, exports, ..
        } = &graph.nodes[&id]
        else {
            unreachable!("selected a module");
        };
        let owned: BTreeSet<_> = functions.iter().copied().collect();
        let mut nodes = BTreeSet::new();
        let mut pending = vec![id];
        while let Some(target) = pending.pop() {
            if !nodes.insert(target) {
                continue;
            }
            let node = &graph.nodes[&target];
            let supported = match node {
                Node::Module { .. } => target == id,
                Node::Function { .. } => owned.contains(&target),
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
                    "use a complete module whose functions and foreign dependencies are self-contained",
                ));
            }
            node.dependencies(|dependent| pending.push(dependent));
        }
        Ok(Self {
            graph,
            id,
            exports,
            nodes,
        })
    }

    fn import_into(&self, draft: &mut Graph) -> Outcome<ImportedModule> {
        let (ids, next) = self.assign(draft.next_id, BTreeMap::new())?;
        self.install(draft, &ids, next);
        Ok(self.receipt(&ids))
    }

    fn pinned_copy(&self, draft: &Graph, local: Id) -> Outcome<BTreeMap<Id, Id>> {
        self.match_copy(draft, local).ok_or_else(|| {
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
        let mut node = self.graph.nodes[&id].clone();
        node.map_ids(|reference| ids[&reference]);
        node
    }

    fn install(&self, draft: &mut Graph, ids: &BTreeMap<Id, Id>, next: u32) {
        for (&original, &id) in ids {
            let node = self.materialize(original, ids);
            if draft.nodes.get(&id) != Some(&node) {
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
        ImportedModule {
            module: ids[&self.id],
            exports,
            nodes: ids.len(),
        }
    }

    fn match_copy(&self, draft: &Graph, local: Id) -> Option<BTreeMap<Id, Id>> {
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
            let original = &self.graph.nodes[&source];
            let local = draft.nodes.get(&target)?;
            if original.role() != local.role() || !assigned.insert(target) {
                return None;
            }
            ids.insert(source, target);

            let dependencies = |node: &Node| {
                let mut ids = Vec::new();
                node.dependencies(|id| ids.push(id));
                ids
            };
            let source_edges = dependencies(original);
            let target_edges = dependencies(local);
            if source_edges.len() != target_edges.len() {
                return None;
            }
            pending.extend(source_edges.into_iter().zip(target_edges));
        }
        ids.iter()
            .all(|(&source, target)| self.materialize(source, &ids) == draft.nodes[target])
            .then_some(ids)
    }

    fn require_compatible(&self, to: &Self, local: &BTreeMap<Id, Id>) -> Outcome<()> {
        let incompatible = |id| {
            failure(
                "module_api_changed",
                local[&id],
                "preserve the module, existing exports, their signatures and public record layouts",
            )
        };
        if self.id != to.id {
            return Err(incompatible(self.id));
        }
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
            if !to.exports.contains(&id)
                || !matches!(to.graph.nodes.get(&id), Some(Node::Function { name: next, .. }) if next == name)
                || !signature_matches(to.graph, id, *returns, types.clone())
            {
                return Err(incompatible(id));
            }
            for ty in types.chain([*returns]) {
                match ty {
                    Type::Record(record) if !self.same_layout(to, record) => {
                        return Err(incompatible(record));
                    }
                    Type::Choice(choice) if !self.same_choice(to, choice) => {
                        return Err(incompatible(choice));
                    }
                    _ => {}
                }
            }
        }
        Ok(())
    }

    fn same_layout(&self, to: &Self, record: Id) -> bool {
        if self.graph.opaque_record_owner(record) == Some(self.id)
            && to.graph.opaque_record_owner(record) == Some(to.id)
        {
            return matches!((&self.graph.nodes[&record], to.graph.nodes.get(&record)),
                (Node::RecordType { name, .. }, Some(Node::RecordType { name: next, .. })) if name == next);
        }
        self.graph.nodes.get(&record) == to.graph.nodes.get(&record)
            && self.graph.record_fields(record).is_some_and(|fields| {
                fields.iter().all(|id| {
                    self.graph.nodes.get(id) == to.graph.nodes.get(id)
                        && match self.graph.nodes.get(id) {
                            Some(Node::RecordField {
                                ty: Type::Choice(choice),
                                ..
                            }) => self.same_choice(to, *choice),
                            _ => true,
                        }
                })
            })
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
