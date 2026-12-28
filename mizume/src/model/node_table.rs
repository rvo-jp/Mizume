//! Keep immutable node pages shared when a draft changes only part of a graph.

use super::{
    CallArguments, CallInvocation, Graph, Id, Membership, Node, StructuralInputs,
    binary_layout::BinaryFormats, incoming::Incoming,
};
use crate::{check::Analysis, effects::EffectIndex};
use serde::{Deserialize, Deserializer, Serialize, Serializer, ser::SerializeMap};
use std::{
    collections::{BTreeMap, BTreeSet, btree_map},
    fmt,
    iter::{FlatMap, Map},
    ops::{Bound, Index},
    slice,
    sync::{Arc, Mutex, OnceLock},
};

const PAGE_BITS: u32 = 10;
type Row = (Id, Node);
type Page = Vec<Row>;
type PageIter<'a> = slice::Iter<'a, Row>;
type Pages<'a> = btree_map::Values<'a, u32, Arc<Page>>;
type Rows<'a> = FlatMap<Pages<'a>, PageIter<'a>, fn(&'a Arc<Page>) -> PageIter<'a>>;
type Iter<'a> = Map<Rows<'a>, fn(&'a Row) -> (&'a Id, &'a Node)>;

#[derive(Clone, Debug, Default)]
pub(crate) struct NodeTable(Arc<Storage>);

#[derive(Debug, Default)]
struct Storage {
    pages: BTreeMap<u32, Arc<Page>>,
    len: usize,
    indexes: Indexes,
}

#[derive(Debug, Default)]
struct Indexes {
    incoming: OnceLock<Incoming>,
    executable_declarations: OnceLock<ExecutableDeclarations>,
    declared_requirements: OnceLock<Vec<(Id, Id)>>,
    bound_calls: OnceLock<BTreeMap<Id, CallInvocation<'static>>>,
    analysis: OnceLock<(StructuralInputs, Arc<Analysis>)>,
    effects: Mutex<Option<CachedEffects>>,
    memberships: OnceLock<Memberships>,
    names: OnceLock<DeclarationNames>,
    binary_formats: OnceLock<BinaryFormats>,
}

#[derive(Debug, Default)]
struct ExecutableDeclarations {
    command_line: Option<Id>,
    publications: Vec<Id>,
}

#[derive(Debug)]
struct CachedEffects {
    entry: Option<Id>,
    index: Arc<EffectIndex>,
}

#[derive(Debug)]
struct Memberships {
    functions: Arc<BTreeMap<Id, Membership>>,
    records: BTreeMap<Id, Membership>,
    formats: BTreeMap<Id, Id>,
}

#[derive(Clone, Copy)]
pub(crate) enum DeclarationKind {
    Function,
    CExport,
    Module,
}

#[derive(Clone, Copy)]
pub(crate) enum RequirementSelection {
    All,
    DirectReturnExamples,
}

impl RequirementSelection {
    fn includes(self, node: &Node) -> bool {
        match self {
            Self::All => true,
            Self::DirectReturnExamples => matches!(node, Node::Requirement {
                targets, expected_result: Some(_), substitute: None, ..
            } if targets.len() == 1),
        }
    }
}

#[derive(Debug, Default)]
struct DeclarationNames {
    functions: BTreeMap<String, Vec<Id>>,
    c_exports: BTreeMap<String, Vec<Id>>,
    modules: BTreeMap<String, Vec<Id>>,
    role_keys: BTreeMap<String, Vec<Id>>,
}

impl DeclarationNames {
    fn collect(nodes: &NodeTable) -> Self {
        let mut names = Self::default();
        for (&id, node) in nodes {
            let (index, name) = match node {
                Node::Function { name, .. } => (&mut names.functions, name),
                Node::CExport { symbol, .. } => (&mut names.c_exports, symbol),
                Node::Module { name, .. } => (&mut names.modules, name),
                Node::ParameterRole { key, .. } => (&mut names.role_keys, key),
                _ => continue,
            };
            if let Some(ids) = index.get_mut(name) {
                ids.push(id);
            } else {
                index.insert(name.clone(), vec![id]);
            }
        }
        names
    }
}

impl Clone for Storage {
    fn clone(&self) -> Self {
        Self {
            pages: self.pages.clone(),
            len: self.len,
            ..Self::default()
        }
    }
}

impl Graph {
    pub(super) fn binary_formats(&self) -> &BinaryFormats {
        self.nodes
            .0
            .indexes
            .binary_formats
            .get_or_init(|| BinaryFormats::collect(self))
    }
}

impl NodeTable {
    fn page_number(id: Id) -> u32 {
        id.0 >> PAGE_BITS
    }

    fn storage_mut(&mut self) -> &mut Storage {
        let storage = Arc::make_mut(&mut self.0);
        storage.indexes = Indexes::default();
        storage
    }

    pub(crate) fn role_declarations(&self, key: &str) -> &[Id] {
        let names = self
            .0
            .indexes
            .names
            .get_or_init(|| DeclarationNames::collect(self));
        names.role_keys.get(key).map_or(&[], Vec::as_slice)
    }

    pub(crate) fn named(&self, kind: DeclarationKind, name: &str) -> &[Id] {
        let names = self
            .0
            .indexes
            .names
            .get_or_init(|| DeclarationNames::collect(self));
        let index = match kind {
            DeclarationKind::Function => &names.functions,
            DeclarationKind::CExport => &names.c_exports,
            DeclarationKind::Module => &names.modules,
        };
        index.get(name).map_or(&[], Vec::as_slice)
    }

    fn memberships(&self) -> &Memberships {
        self.0.indexes.memberships.get_or_init(|| {
            let mut function_memberships = BTreeMap::new();
            let mut record_owners = BTreeMap::new();
            let mut format_owners = BTreeMap::new();
            for (&module, node) in self {
                if let Node::Module {
                    functions,
                    exports,
                    records,
                    opaque_records,
                    formats,
                    ..
                } = node
                {
                    let exports: BTreeSet<_> = exports.iter().collect();
                    for function in functions {
                        function_memberships.insert(
                            *function,
                            Membership {
                                module,
                                exported: exports.contains(function),
                            },
                        );
                    }
                    for (records, exported) in [(records, true), (opaque_records, false)] {
                        record_owners.extend(
                            records
                                .iter()
                                .map(|&record| (record, Membership { module, exported })),
                        );
                    }
                    format_owners.extend(formats.iter().map(|&format| (format, module)));
                }
            }
            Memberships {
                functions: Arc::new(function_memberships),
                records: record_owners,
                formats: format_owners,
            }
        })
    }

    pub(super) fn opaque_record_owner(&self, record: Id) -> Option<Id> {
        self.memberships()
            .records
            .get(&record)
            .filter(|owner| !owner.exported)
            .map(|owner| owner.module)
    }

    pub(super) fn record_owner(&self, record: Id) -> Option<Id> {
        self.memberships()
            .records
            .get(&record)
            .map(|owner| owner.module)
    }

    pub(crate) fn function_memberships(&self) -> Arc<BTreeMap<Id, Membership>> {
        Arc::clone(&self.memberships().functions)
    }

    pub(crate) fn format_owner(&self, format: Id) -> Option<Id> {
        self.memberships().formats.get(&format).copied()
    }

    pub(crate) fn published_formats(&self) -> impl Iterator<Item = Id> {
        self.memberships().formats.keys().copied()
    }

    pub(crate) fn effect_index(
        &self,
        entry: Option<Id>,
        build: impl FnOnce() -> EffectIndex,
    ) -> Arc<EffectIndex> {
        let cache = &self.0.indexes.effects;
        if let Some(cached) = cache
            .lock()
            .expect("lock protects only the effect index handle")
            .as_ref()
            .filter(|cached| cached.entry == entry)
        {
            return Arc::clone(&cached.index);
        }
        // Build outside the lock. A sibling graph can share the nodes but use another entry.
        let index = Arc::new(build());
        let mut slot = cache
            .lock()
            .expect("lock protects only the effect index handle");
        if let Some(cached) = slot.as_ref().filter(|cached| cached.entry == entry) {
            return Arc::clone(&cached.index);
        }
        let previous = slot.replace(CachedEffects {
            entry,
            index: Arc::clone(&index),
        });
        drop(slot);
        drop(previous);
        index
    }

    pub(super) fn bound_invocation(&self, call: Id) -> Option<&CallInvocation<'static>> {
        self.0
            .indexes
            .bound_calls
            .get_or_init(|| {
                self.iter()
                    .filter_map(|(&id, node)| {
                        let Node::Call {
                            function,
                            args: args @ CallArguments::Bound(_),
                        } = node
                        else {
                            return None;
                        };
                        let Node::Function { params, .. } = self.get(function)? else {
                            return None;
                        };
                        Some((id, args.bound_invocation(params)?))
                    })
                    .collect()
            })
            .get(&call)
    }

    pub(crate) fn len(&self) -> usize {
        self.0.len
    }

    #[cfg(test)]
    pub(crate) fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub(crate) fn get(&self, id: &Id) -> Option<&Node> {
        let page = self.0.pages.get(&Self::page_number(*id))?;
        let index = page.binary_search_by_key(id, |(key, _)| *key).ok()?;
        Some(&page[index].1)
    }

    pub(crate) fn contains_key(&self, id: &Id) -> bool {
        self.get(id).is_some()
    }

    pub(crate) fn get_mut(&mut self, id: &Id) -> Option<&mut Node> {
        let storage = self.storage_mut();
        let page = storage.pages.get_mut(&Self::page_number(*id))?;
        let index = page.binary_search_by_key(id, |(key, _)| *key).ok()?;
        Some(&mut Arc::make_mut(page)[index].1)
    }

    pub(crate) fn insert(&mut self, id: Id, node: Node) -> Option<Node> {
        let storage = self.storage_mut();
        let page = storage
            .pages
            .entry(Self::page_number(id))
            .or_insert_with(|| Arc::new(Vec::with_capacity(1)));
        let page = Arc::make_mut(page);
        match page.binary_search_by_key(&id, |(key, _)| *key) {
            Ok(index) => Some(std::mem::replace(&mut page[index].1, node)),
            Err(index) => {
                page.insert(index, (id, node));
                storage.len += 1;
                None
            }
        }
    }

    pub(crate) fn remove(&mut self, id: &Id) -> Option<Node> {
        let number = Self::page_number(*id);
        let storage = self.storage_mut();
        let page = storage.pages.get_mut(&number)?;
        let index = page.binary_search_by_key(id, |(key, _)| *key).ok()?;
        let (_, node) = Arc::make_mut(page).remove(index);
        if page.is_empty() {
            storage.pages.remove(&number);
        }
        storage.len -= 1;
        Some(node)
    }

    pub(crate) fn iter(&self) -> Iter<'_> {
        self.into_iter()
    }

    /// Rows that still need comparing because their page has a separate allocation.
    pub(crate) fn in_unshared_pages<'a>(
        &'a self,
        other: &'a Self,
    ) -> impl Iterator<Item = (&'a Id, &'a Node)> {
        self.0
            .pages
            .iter()
            .filter(move |&(number, page)| {
                other
                    .0
                    .pages
                    .get(number)
                    .is_none_or(|other| !Arc::ptr_eq(page, other))
            })
            .flat_map(|(_, page)| page.iter())
            .map(|(id, node)| (id, node))
    }

    pub(crate) fn keys(&self) -> impl Iterator<Item = &Id> {
        self.iter().map(|(id, _)| id)
    }

    pub(crate) fn values(&self) -> impl Iterator<Item = &Node> {
        self.iter().map(|(_, node)| node)
    }

    pub(crate) fn range_from(&self, bound: Bound<Id>) -> impl Iterator<Item = (&Id, &Node)> {
        let page = match bound {
            Bound::Included(id) | Bound::Excluded(id) => Self::page_number(id),
            Bound::Unbounded => 0,
        };
        self.0.pages.range(page..).flat_map(move |(_, page)| {
            let start = match bound {
                Bound::Included(id) => page.partition_point(|(key, _)| *key < id),
                Bound::Excluded(id) => page.partition_point(|(key, _)| *key <= id),
                Bound::Unbounded => 0,
            };
            page[start..].iter().map(|(key, node)| (key, node))
        })
    }

    pub(crate) fn last_key_value(&self) -> Option<(&Id, &Node)> {
        let (id, node) = self.0.pages.last_key_value()?.1.last()?;
        Some((id, node))
    }

    pub(crate) fn extend(&mut self, nodes: impl IntoIterator<Item = Row>) {
        for (id, node) in nodes {
            self.insert(id, node);
        }
    }

    pub(crate) fn append_from(&mut self, other: Self) {
        for page in Arc::unwrap_or_clone(other.0).pages.into_values() {
            self.extend(Arc::unwrap_or_clone(page));
        }
    }

    // Cache raw declarations. Graph projections bind them to the selected entry.
    fn executable_declarations(&self) -> &ExecutableDeclarations {
        self.0.indexes.executable_declarations.get_or_init(|| {
            let mut declarations = ExecutableDeclarations::default();
            for (&id, node) in self {
                match node {
                    Node::CommandLine { .. } => {
                        declarations.command_line.get_or_insert(id);
                    }
                    Node::Requirement {
                        publish_output_on_success: Some(_),
                        ..
                    } => declarations.publications.push(id),
                    _ => {}
                }
            }
            declarations
        })
    }

    pub(super) fn command_line_node(&self) -> Option<(Id, &Node)> {
        let id = self.executable_declarations().command_line?;
        Some((id, &self[&id]))
    }

    pub(super) fn publication_nodes(&self) -> impl Iterator<Item = (Id, &Node)> + '_ {
        self.executable_declarations()
            .publications
            .iter()
            .map(|id| (*id, &self[id]))
    }

    pub(super) fn incoming(&self) -> &Incoming {
        self.0.indexes.incoming.get_or_init(|| Incoming::new(self))
    }

    pub(super) fn cached_analysis(&self, inputs: &StructuralInputs) -> Option<Arc<Analysis>> {
        let (cached, analysis) = self.0.indexes.analysis.get()?;
        (cached == inputs).then(|| Arc::clone(analysis))
    }

    pub(super) fn cache_analysis(&self, inputs: StructuralInputs, analysis: &Arc<Analysis>) {
        let _ = self.0.indexes.analysis.set((inputs, Arc::clone(analysis)));
    }
}

impl Graph {
    /// Visit requirements declared on any selected target once, in node ID order.
    /// Other references, including references inside saved checks, do not count.
    pub(crate) fn requirements_declared_for<'a, 's>(
        &'a self,
        targets: &'s BTreeSet<Id>,
        selection: RequirementSelection,
    ) -> impl Iterator<Item = (Id, &'a Node)> + use<'a, 's> {
        let nodes = &self.nodes;
        let mut selected = BTreeSet::new();
        let mut scan = None;
        let mut dense_ranges = None;
        if !targets.is_empty() {
            let by_target = nodes.0.indexes.declared_requirements.get_or_init(|| {
                let mut rows = Vec::new();
                for (&requirement, node) in nodes {
                    if let Node::Requirement { targets, .. } = node {
                        rows.extend(targets.iter().map(|&target| (target, requirement)));
                    }
                }
                rows.sort_unstable();
                rows.dedup();
                rows
            });
            let ranges: Vec<_> = targets
                .iter()
                .map(|&target| {
                    let start = by_target.partition_point(|&(id, _)| id < target);
                    let rest = &by_target[start..];
                    &rest[..rest.partition_point(|&(id, _)| id == target)]
                })
                .filter(|range| !range.is_empty())
                .collect();
            // Avoid a fresh set and random reads when many rows would match.
            if ranges.iter().map(|range| range.len()).sum::<usize>() >= nodes.len().div_ceil(8) {
                scan = Some(nodes.iter());
                // For one or two targets, advance their sorted index cursors
                // in the ordered scan instead of testing target membership.
                if ranges.len() <= 2 {
                    dense_ranges = Some(ranges);
                }
            } else {
                selected.extend(ranges.into_iter().flatten().map(|&(_, id)| id));
            }
        }
        selected
            .into_iter()
            .filter_map(move |id| {
                let node = &nodes[&id];
                selection.includes(node).then_some((id, node))
            })
            .chain(scan.into_iter().flatten().filter_map(move |(&id, node)| {
                if let Some(ranges) = &mut dense_ranges {
                    let mut matched = false;
                    for range in ranges {
                        if let Some((&(_, next), rest)) = range.split_first()
                            && id == next
                        {
                            *range = rest;
                            matched = true;
                        }
                    }
                    return (matched && selection.includes(node)).then_some((id, node));
                }
                let Node::Requirement {
                    targets: declared, ..
                } = node
                else {
                    return None;
                };
                (selection.includes(node) && declared.iter().any(|target| targets.contains(target)))
                    .then_some((id, node))
            }))
    }
}

impl<'a> IntoIterator for &'a NodeTable {
    type Item = (&'a Id, &'a Node);
    type IntoIter = Iter<'a>;

    fn into_iter(self) -> Self::IntoIter {
        let records: fn(&'a Arc<Page>) -> PageIter<'a> = |page| page.iter();
        let parts: fn(&'a Row) -> (&'a Id, &'a Node) = |(id, node)| (id, node);
        self.0.pages.values().flat_map(records).map(parts)
    }
}

impl Index<&Id> for NodeTable {
    type Output = Node;

    fn index(&self, id: &Id) -> &Self::Output {
        self.get(id).expect("node ID is present")
    }
}

impl PartialEq for NodeTable {
    fn eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
            || (self.len() == other.len() && self.0.pages == other.0.pages)
    }
}

impl Eq for NodeTable {}

impl From<BTreeMap<Id, Node>> for NodeTable {
    fn from(nodes: BTreeMap<Id, Node>) -> Self {
        let mut contents = Self::default();
        contents.extend(nodes);
        contents
    }
}

impl Serialize for NodeTable {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.len()))?;
        for (key, node) in self {
            map.serialize_entry(key, node)?;
        }
        map.end()
    }
}

impl<'de> Deserialize<'de> for NodeTable {
    fn deserialize<D: Deserializer<'de>>(input: D) -> Result<Self, D::Error> {
        struct Nodes;

        impl<'de> serde::de::Visitor<'de> for Nodes {
            type Value = NodeTable;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("an object with unique node IDs")
            }

            fn visit_map<M: serde::de::MapAccess<'de>>(
                self,
                mut map: M,
            ) -> Result<NodeTable, M::Error> {
                let mut nodes = NodeTable::default();
                while let Some((id, node)) = map.next_entry()? {
                    if nodes.insert(id, node).is_some() {
                        return Err(serde::de::Error::custom("duplicate object key"));
                    }
                }
                Ok(nodes)
            }
        }

        input.deserialize_map(Nodes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn page_edits_and_ranges_preserve_snapshot_isolation() {
        let last_in_page = Id((1 << PAGE_BITS) - 1);
        let first_in_next = Id(1 << PAGE_BITS);
        let distant = Id(u32::MAX - 1);
        let mut base = NodeTable::default();
        for id in [distant, last_in_page, first_in_next] {
            base.insert(id, Node::I32 { value: 17 });
        }
        let mut next = base.clone();
        let first_page = &base.0.pages[&NodeTable::page_number(last_in_page)];
        assert_eq!(next.remove(&first_in_next), Some(Node::I32 { value: 17 }));
        assert_eq!(
            next.insert(distant, Node::I32 { value: 31 }),
            Some(Node::I32 { value: 17 })
        );
        assert!(Arc::ptr_eq(
            first_page,
            &next.0.pages[&NodeTable::page_number(last_in_page)]
        ));
        assert_eq!(base.len(), 3);
        assert_eq!(next.len(), 2);
        assert_eq!(base[&distant], Node::I32 { value: 17 });
        assert_eq!(next[&distant], Node::I32 { value: 31 });
        assert!(
            next.in_unshared_pages(&base)
                .map(|(&id, _)| id)
                .eq([distant])
        );
        assert!(
            base.in_unshared_pages(&next)
                .map(|(&id, _)| id)
                .eq([first_in_next, distant])
        );
        assert_eq!(
            base.range_from(Bound::Excluded(last_in_page))
                .map(|(&id, _)| id)
                .collect::<Vec<_>>(),
            [first_in_next, distant]
        );
        assert_eq!(
            next.range_from(Bound::Included(first_in_next))
                .map(|(&id, _)| id)
                .next(),
            Some(distant)
        );
        assert!(next.range_from(Bound::Excluded(distant)).next().is_none());
        let json = serde_json::to_vec(&next).unwrap();
        assert_eq!(serde_json::from_slice::<NodeTable>(&json).unwrap(), next);
    }

    #[test]
    fn opacity_is_recomputed_after_editing_module_membership() {
        let mut nodes = NodeTable::default();
        let module = Id(1);
        let record = Id(2);
        nodes.insert(
            module,
            Node::Module {
                name: "owner".into(),
                functions: Vec::new(),
                exports: Vec::new(),
                records: Vec::new(),
                opaque_records: Vec::new(),
                contracts: Vec::new(),
                formats: Vec::new(),
            },
        );
        assert_eq!(nodes.opaque_record_owner(record), None);
        let Some(Node::Module { opaque_records, .. }) = nodes.get_mut(&module) else {
            panic!("module exists");
        };
        opaque_records.push(record);
        assert_eq!(nodes.opaque_record_owner(record), Some(module));
        let original = nodes.clone();
        nodes.remove(&module);
        assert_eq!(nodes.opaque_record_owner(record), None);
        assert_eq!(original.opaque_record_owner(record), Some(module));
    }
}
