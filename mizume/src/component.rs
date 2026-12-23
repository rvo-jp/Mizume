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
    source: ModuleSource,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    bindings: BTreeMap<Id, Binding>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(crate) enum ModuleSource {
    Snapshot(ModuleSnapshot),
    Component(ComponentPin),
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ComponentPin {
    pub(crate) component: String,
    #[schemars(regex(pattern = crate::digest::SHA256_PATTERN))]
    pub(crate) sha256: String,
}

pub(crate) struct ComponentSnapshot {
    pub(crate) graph: Graph,
    pub(crate) declarations: BTreeMap<Id, Id>,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Binding {
    Function {
        name: String,
    },
    Record {
        name: String,
    },
    RecordField {
        record: String,
        name: String,
    },
    RecordFieldType {
        record: String,
        field: String,
    },
    RecordFieldVariant {
        record: String,
        field: String,
        name: String,
    },
    ParameterRole {
        function: String,
        key: String,
    },
    ParameterType {
        function: String,
        index: usize,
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
            Self::Record { name } => return module.record(name),
            Self::RecordField { record, name } => {
                return record_field(graph, module.record(record)?, name);
            }
            Self::RecordFieldType { record, field } => {
                return type_declaration(record_field_type(graph, module.record(record)?, field)?);
            }
            Self::RecordFieldVariant {
                record,
                field,
                name,
            } => {
                return variant(
                    graph,
                    record_field_type(graph, module.record(record)?, field)?,
                    name,
                );
            }
            Self::ParameterRole { function, .. }
            | Self::ParameterType { function, .. }
            | Self::ReturnRecord { function }
            | Self::ReturnSum { function }
            | Self::ReturnField { function, .. }
            | Self::ReturnChoice { function, .. }
            | Self::ReturnVariant { function, .. } => module.export(function)?,
        };
        let Node::Function {
            params, returns, ..
        } = graph.nodes.get(&function)?
        else {
            return None;
        };
        match self {
            Self::ParameterRole { key, .. } => {
                params.iter().find_map(|parameter| {
                    let Node::Parameter { role: Some(role), .. } = &graph.nodes[parameter] else {
                        return None;
                    };
                    matches!(&graph.nodes[role], Node::ParameterRole { key: declared, .. } if declared == key)
                        .then_some(*role)
                })
            }
            Self::ParameterType { index, .. } => {
                let Node::Parameter { ty, .. } = graph.nodes.get(params.get(*index)?)? else {
                    return None;
                };
                type_declaration(*ty)
            }
            Self::ReturnRecord { .. } => returns.record_id(),
            Self::ReturnSum { .. } => match returns {
                Type::Sum(sum) => Some(*sum),
                _ => None,
            },
            Self::ReturnField { name, .. } => record_field(graph, returns.record_id()?, name),
            Self::ReturnChoice { field, .. } => match result_type(graph, *returns, field.as_deref())? {
                Type::Choice(choice) => Some(choice),
                _ => None,
            },
            Self::ReturnVariant { field, name, .. } => {
                variant(graph, result_type(graph, *returns, field.as_deref())?, name)
            }
            Self::Function { .. }
            | Self::Record { .. }
            | Self::RecordField { .. }
            | Self::RecordFieldType { .. }
            | Self::RecordFieldVariant { .. } => {
                unreachable!("named declarations resolve before signature lookup")
            }
        }
    }
}

fn type_declaration(ty: Type) -> Option<Id> {
    match ty {
        Type::Choice(id) | Type::Sum(id) | Type::ArrayView(id) => Some(id),
        ty => ty.record_id(),
    }
}

fn record_field(graph: &Graph, record: Id, name: &str) -> Option<Id> {
    if graph.opaque_record_owner(record).is_some() {
        return None;
    }
    graph.record_fields(record)?.iter().copied().find(|id| {
        matches!(graph.nodes.get(id), Some(Node::RecordField { name: actual, .. }) if actual == name)
    })
}

fn record_field_type(graph: &Graph, record: Id, field: &str) -> Option<Type> {
    match graph.nodes.get(&record_field(graph, record, field)?)? {
        Node::RecordField { ty, .. } => Some(*ty),
        _ => None,
    }
}

fn result_type(graph: &Graph, returns: Type, field: Option<&str>) -> Option<Type> {
    match field {
        Some(field) => record_field_type(graph, returns.record_id()?, field),
        None => Some(returns),
    }
}

fn variant(graph: &Graph, ty: Type, name: &str) -> Option<Id> {
    let variants = match ty {
        Type::Choice(choice) => graph.choice_variants(choice)?,
        Type::Sum(sum) => graph.sum_variants(sum)?,
        _ => return None,
    };
    variants.iter().copied().find(|id| {
        matches!(graph.nodes.get(id), Some(Node::ChoiceVariant { name: actual, .. } | Node::SumVariant { name: actual, .. }) if actual == name)
    })
}

#[derive(Serialize)]
pub(crate) struct Assembly {
    entry: Option<Id>,
    nodes: usize,
    dependencies: usize,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub(crate) symbols: BTreeMap<Id, Id>,
}

impl Component {
    pub(crate) fn declarations(&self) -> Vec<Id> {
        self.nodes.keys().copied().collect()
    }

    pub(crate) fn install(
        self,
        draft: &mut Graph,
        symbols: &[Id],
        mut load: impl FnMut(&ModuleSource, &str) -> Outcome<Graph>,
    ) -> Outcome<Assembly> {
        if self.format != 1 {
            return Err(failure(
                "invalid_component_format",
                None,
                "expected component format 1",
            ));
        }
        let mut ids = BTreeMap::new();
        let dependencies = self.dependencies.len();
        for dependency in self.dependencies {
            let source = load(&dependency.source, &dependency.module)?;
            let module = module_import::link(&source, &dependency.module, draft)?;
            for (symbol, binding) in dependency.bindings {
                let target = binding.resolve(draft, &module).ok_or_else(|| {
                    failure(
                        "unresolved_component_binding",
                        None,
                        format!("binding {symbol} must select a public module declaration or an accessible declaration in an exported function's signature"),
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
        let symbols = symbols
            .iter()
            .map(|&symbol| {
                ids.get(&symbol)
                    .copied()
                    .map(|id| (symbol, id))
                    .ok_or_else(|| {
                        failure(
                            "unresolved_component_symbol",
                            None,
                            format!("component ID {symbol} is undeclared"),
                        )
                    })
            })
            .collect::<Outcome<_>>()?;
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
        Ok(Assembly {
            entry,
            nodes,
            dependencies,
            symbols,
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
