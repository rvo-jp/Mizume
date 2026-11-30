//! Relocate an application graph independently of its dependency allocations.
use crate::{
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Node, Type, deserialize_unique_keys},
    module_import::{self, ImportedModule, ModuleSnapshot},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, btree_map::Entry};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Component {
    format: u32,
    #[serde(default)]
    dependencies: Vec<Dependency>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    nodes: BTreeMap<Id, Node>,
    entry: Option<Id>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Dependency {
    module: String,
    source: ModuleSnapshot,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    bindings: BTreeMap<Id, Binding>,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Binding {
    Function {
        name: String,
    },
    ReturnRecord {
        function: String,
    },
    ReturnSum {
        function: String,
    },
    ReturnChoice {
        function: String,
        field: Option<String>,
    },
    ReturnVariant {
        function: String,
        name: String,
        field: Option<String>,
    },
    ReturnField {
        function: String,
        name: String,
    },
}

impl Binding {
    fn resolve(&self, graph: &Graph, module: &ImportedModule) -> Option<Id> {
        let function = match self {
            Self::Function { name } => return module.export(name),
            Self::ReturnRecord { function }
            | Self::ReturnSum { function }
            | Self::ReturnField { function, .. }
            | Self::ReturnChoice { function, .. }
            | Self::ReturnVariant { function, .. } => module.export(function)?,
        };
        let Node::Function { returns, .. } = graph.nodes.get(&function)? else {
            return None;
        };
        match self {
            Self::ReturnRecord { .. } => match returns {
                Type::Record(record) => Some(*record),
                _ => None,
            },
            Self::ReturnSum { .. } => match returns {
                Type::Sum(sum) => Some(*sum),
                _ => None,
            },
            Self::ReturnField { name, .. } => return_field(graph, *returns, name),
            Self::ReturnChoice { field, .. } => return_choice(graph, *returns, field.as_deref()),
            Self::ReturnVariant { field, name, .. } => {
                if let (Type::Sum(sum), None) = (returns, field) {
                    return graph.sum_variants(*sum)?.iter().copied().find(|id| {
                        matches!(graph.nodes.get(id), Some(Node::SumVariant { name: actual, .. }) if actual == name)
                    });
                }
                let choice = return_choice(graph, *returns, field.as_deref())?;
                graph.choice_variants(choice)?.iter().copied().find(|id| {
                    matches!(graph.nodes.get(id), Some(Node::ChoiceVariant { name: actual, .. }) if actual == name)
                })
            }
            Self::Function { .. } => unreachable!("function bindings resolve before type lookup"),
        }
    }
}

fn return_field(graph: &Graph, returns: Type, name: &str) -> Option<Id> {
    let Type::Record(record) = returns else {
        return None;
    };
    if graph.opaque_record_owner(record).is_some() {
        return None;
    }
    graph.record_fields(record)?.iter().copied().find(|id| {
        matches!(graph.nodes.get(id), Some(Node::RecordField { name: actual, .. }) if actual == name)
    })
}

fn return_choice(graph: &Graph, returns: Type, field: Option<&str>) -> Option<Id> {
    let selected = if let Some(field) = field {
        let field = return_field(graph, returns, field)?;
        let Node::RecordField { ty, .. } = graph.nodes.get(&field)? else {
            return None;
        };
        *ty
    } else {
        returns
    };
    match selected {
        Type::Choice(choice) => Some(choice),
        _ => None,
    }
}

#[derive(Serialize)]
pub(crate) struct Assembly {
    entry: Option<Id>,
    nodes: usize,
    dependencies: usize,
    source_nodes: BTreeMap<Id, Id>,
    dependency_nodes: BTreeMap<String, BTreeMap<Id, Id>>,
}

impl Component {
    pub(crate) fn install(
        self,
        draft: &mut Graph,
        load: impl Fn(&ModuleSnapshot, &str) -> Outcome<Graph>,
    ) -> Outcome<Assembly> {
        if self.format != 1 {
            return Err(failure(
                "invalid_component_format",
                None,
                "expected component format 1",
            ));
        }
        let mut ids = BTreeMap::new();
        let mut dependency_nodes: BTreeMap<String, BTreeMap<Id, Id>> = BTreeMap::new();
        let dependencies = self.dependencies.len();
        for dependency in self.dependencies {
            let source = load(&dependency.source, &dependency.module)?;
            let module = module_import::link(&source, &dependency.module, draft)?;
            let copies = dependency_nodes
                .entry(dependency.source.snapshot)
                .or_default();
            for (&symbol, &target) in &module.copies {
                if copies
                    .insert(symbol, target)
                    .is_some_and(|previous| previous != target)
                {
                    return Err(failure(
                        "conflicting_component_provenance",
                        target,
                        "the same dependency node has multiple copies",
                    ));
                }
            }
            for (symbol, binding) in dependency.bindings {
                let target = binding.resolve(draft, &module).ok_or_else(|| {
                    failure(
                        "unresolved_component_binding",
                        None,
                        format!("binding {symbol} must select an exported function or an accessible declaration in its return type"),
                    )
                })?;
                bind(&mut ids, symbol, target)?;
            }
        }
        let nodes = self.nodes.len();
        let next_id = draft.next_id;
        let end = u32::try_from(nodes)
            .ok()
            .and_then(|count| next_id.checked_add(count))
            .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
        for (&symbol, target) in self.nodes.keys().zip(next_id..end) {
            bind(&mut ids, symbol, Id(target))?;
        }
        let entry = if let Some(symbol) = self.entry {
            Some(resolve(&ids, symbol)?)
        } else {
            None
        };
        for (symbol, mut node) in self.nodes {
            let mut missing = None;
            node.map_ids(|id| {
                if let Some(target) = ids.get(&id) {
                    *target
                } else {
                    missing.get_or_insert(id);
                    id
                }
            });
            if let Some(id) = missing {
                return Err(failure(
                    "unresolved_component_reference",
                    None,
                    format!("node {symbol} refers to undeclared component ID {id}"),
                ));
            }
            insert_node(draft, node)?;
        }
        if let Some(entry) = entry {
            draft.entry = Some(entry);
        }
        let source_nodes = ids
            .into_iter()
            .filter(|(_, target)| target.0 >= next_id)
            .collect();
        Ok(Assembly {
            entry,
            nodes,
            dependencies,
            source_nodes,
            dependency_nodes,
        })
    }
}

fn bind(ids: &mut BTreeMap<Id, Id>, symbol: Id, target: Id) -> Outcome<()> {
    if symbol.0 != 0
        && let Entry::Vacant(entry) = ids.entry(symbol)
    {
        entry.insert(target);
        Ok(())
    } else {
        Err(failure(
            "duplicate_component_id",
            None,
            format!("assign a distinct nonzero ID to component declaration {symbol}"),
        ))
    }
}

fn resolve(ids: &BTreeMap<Id, Id>, symbol: Id) -> Outcome<Id> {
    ids.get(&symbol).copied().ok_or_else(|| {
        failure(
            "unresolved_component_reference",
            None,
            format!("component entry {symbol} is undeclared"),
        )
    })
}
