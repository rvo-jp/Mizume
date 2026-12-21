use super::{IdOrName, delegation, pipeline_examples, unique_named, validate, variant_owner};
use crate::{
    check::{byte_chain, byte_fold_state},
    kernel::{Outcome, failure, insert_node},
    model::{Delegation, Graph, Id, Node, Type},
    native::c_interface,
};
use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Serialize)]
pub(crate) struct AccumulatorChoice<'a> {
    pub(crate) id: Id,
    name: &'a str,
    module: Id,
}

pub(crate) fn compatible_accumulators<'a>(
    graph: &'a Graph,
    prototypes: &[c_interface::Prototype],
) -> (Vec<AccumulatorChoice<'a>>, bool) {
    const OFFER_LIMIT: usize = 4;
    if prototypes.is_empty()
        || crate::model::c_abi::exports(graph).any(|(_, symbol, _, _)| {
            prototypes
                .iter()
                .any(|prototype| prototype.symbol == symbol)
        })
    {
        return (Vec::new(), false);
    }
    let memberships = graph.function_memberships();
    let mut choices: Vec<_> = memberships
        .iter()
        .filter_map(|(&id, member)| {
            let Node::Function { name, .. } = graph.nodes.get(&id)? else {
                return None;
            };
            let state = byte_fold_state(graph, id)?;
            (member.exported
                && prototypes.iter().all(|prototype| {
                    prototype.byte_view_count(state).is_some()
                        && variant_owner(graph, &memberships, id, &prototype.symbol).is_ok()
                }))
            .then_some(AccumulatorChoice {
                id,
                name,
                module: member.module,
            })
        })
        .take(OFFER_LIMIT + 1)
        .collect();
    let more = choices.len() > OFFER_LIMIT;
    choices.truncate(OFFER_LIMIT);
    (choices, more)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct BytePipelines {
    header: String,
    accumulator: IdOrName,
    #[schemars(length(min = 1, max = crate::native::c_interface::MAX_SYMBOLS))]
    pipelines: Vec<Pipeline>,
    #[serde(default)]
    retained: bool,
    example_source: Option<pipeline_examples::Source>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Pipeline {
    #[schemars(regex(pattern = crate::model::c_abi::C_SYMBOL_PATTERN))]
    symbol: String,
    views: Option<Vec<usize>>,
}

#[derive(Serialize)]
pub(crate) struct ExportedPipeline {
    symbol: String,
    id: Id,
    function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    examples: Vec<Id>,
}

impl BytePipelines {
    pub(crate) fn apply(self, graph: &mut Graph, path: &Path) -> Outcome<Vec<ExportedPipeline>> {
        validate(graph)?;
        let directory = path.parent().expect("store path is absolute");
        let memberships = graph.function_memberships();
        let function = match self.accumulator {
            IdOrName::Id(id) => id,
            IdOrName::Name(name) => unique_named(
                memberships.iter().filter_map(|(&id, member)| {
                    (member.exported
                        && matches!(&graph.nodes[&id],
                        Node::Function { name: current, .. } if *current == name))
                    .then_some(id)
                }),
                "accumulator function",
                &name,
                None,
            )?,
        };
        let state = byte_fold_state(graph, function)
            .filter(|_| {
                memberships
                    .get(&function)
                    .is_some_and(|member| member.exported)
            })
            .ok_or_else(|| {
                failure(
                    "invalid_byte_accumulator",
                    function,
                    "select a public function from a state and read-only bytes to the same state",
                )
            })?;
        let symbols: Vec<_> = self
            .pipelines
            .iter()
            .map(|pipe| pipe.symbol.clone())
            .collect();
        let prototypes = c_interface::inspect(directory, &self.header, &symbols)?;
        let mut trial = graph.clone();
        let mut result = Vec::with_capacity(prototypes.len());
        let mut examples = Vec::new();
        for (prototype, pipe) in prototypes.iter().zip(self.pipelines) {
            let owner = variant_owner(graph, &memberships, function, &pipe.symbol)?;
            let count = prototype.byte_view_count(state).ok_or_else(|| {
                failure(
                    "invalid_c_byte_pipeline",
                    function,
                    format!(
                        "{} needs the state and a sequence of const pointer and size_t pairs",
                        pipe.symbol
                    ),
                )
            })?;
            let views = pipe.views.unwrap_or_else(|| (0..count).collect());
            if !byte_chain::valid_views(&views, count) {
                return Err(failure(
                    "invalid_pipeline_view",
                    function,
                    format!(
                        "{} needs distinct, zero-based byte-view positions",
                        pipe.symbol
                    ),
                ));
            }
            let spec = Delegation::BytePipeline { function, views };
            let wrapper = declare(&mut trial, owner, &pipe.symbol, state, count, Some(&spec))?;
            let export = c_interface::bind_export(&trial, prototype, wrapper)?;
            let id = insert_node(&mut trial, export)?;
            if self.example_source.is_some() {
                let Delegation::BytePipeline { views, .. } = &spec else {
                    unreachable!("constructed an ordered byte pipeline");
                };
                examples.push(pipeline_examples::Pipeline {
                    boundary: id,
                    views: count,
                    order: views.clone(),
                });
            }
            let requirement = self
                .retained
                .then(|| {
                    delegation::retain(
                        &mut trial,
                        id,
                        format!("Keep the approved byte processing order of {}", pipe.symbol),
                        spec,
                    )
                })
                .transpose()?;
            result.push(ExportedPipeline {
                symbol: pipe.symbol,
                id,
                function: wrapper,
                requirement,
                examples: Vec::new(),
            });
        }
        validate(&trial)?;
        c_interface::confirm(
            directory,
            &self.header,
            &trial,
            false,
            result.iter().map(|item| item.id),
        )?;
        if let Some(source) = self.example_source {
            for (output, ids) in result
                .iter_mut()
                .zip(source.retain(&mut trial, path, function, &examples)?)
            {
                output.examples = ids;
            }
        }
        *graph = trial;
        Ok(result)
    }
}

pub(super) fn declare(
    graph: &mut Graph,
    owner: Id,
    name: &str,
    state: Type,
    count: usize,
    spec: Option<&Delegation>,
) -> Outcome<Id> {
    let seed = insert_node(
        graph,
        Node::Parameter {
            name: "seed".into(),
            ty: state,
        },
    )?;
    let mut params = vec![seed];
    for view in 0..count {
        params.push(insert_node(
            graph,
            Node::Parameter {
                name: format!("view{view}"),
                ty: Type::ByteView,
            },
        )?);
    }
    let body = insert_node(graph, Node::Block { statements: vec![] })?;
    let expression = match spec {
        Some(spec) => delegation::forwarding_result(graph, &params, spec)?,
        None => Node::Hole { ty: state },
    };
    let result = insert_node(graph, expression)?;
    let wrapper = insert_node(
        graph,
        Node::Function {
            name: name.into(),
            params,
            body,
            returns: state,
            borrows_from: None,
            result,
        },
    )?;
    let Node::Module {
        functions, exports, ..
    } = graph.nodes.get_mut(&owner).unwrap()
    else {
        unreachable!("the accumulator belongs to a module")
    };
    functions.push(wrapper);
    exports.push(wrapper);
    Ok(wrapper)
}
