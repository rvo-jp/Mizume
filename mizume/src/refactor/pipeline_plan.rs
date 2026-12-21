//! Prepare a scoped contract change without publishing an implementation.
use super::{
    byte_pipeline, clear_function_body, pipeline_examples::Source, validate, variant_owner,
};
use crate::{
    check::{byte_chain, byte_walk_state},
    kernel::{Outcome, failure},
    model::c_abi,
    model::{Delegation, Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct PipelinePlan {
    symbol: String,
    views: Vec<usize>,
    statement: String,
    example_source: Source,
    isolate_as: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct PlannedPipeline {
    boundary: Id,
    function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    preserved_function: Option<Id>,
    requirement: Id,
    views: Vec<usize>,
    adjusted_examples: Vec<Id>,
    reference_commit: String,
}

impl PipelinePlan {
    pub(crate) fn apply(self, graph: &mut Graph, path: &Path) -> Outcome<PlannedPipeline> {
        validate(graph)?;
        if self.statement.trim().is_empty() {
            return Err(failure(
                "expected_pipeline_statement",
                None,
                "describe the revised behavior",
            ));
        }
        let (boundary, _, function, signature) = c_abi::exports(graph)
            .find(|&(_, symbol, _, _)| symbol == self.symbol)
            .ok_or_else(|| {
                failure(
                    "missing_c_export",
                    None,
                    "select a declared public C symbol",
                )
            })?;
        let mut rules = graph.nodes.iter().filter_map(|(&id, node)| match node {
            Node::Requirement {
                targets,
                retained: true,
                delegation: Some(Delegation::BytePipeline { function, views }),
                ..
            } if targets.as_slice() == [boundary] => Some((id, *function, views)),
            _ => None,
        });
        let Some((requirement, accumulator, old_views)) =
            rules.next().filter(|_| rules.next().is_none())
        else {
            return Err(failure(
                "expected_byte_pipeline_contract",
                boundary,
                "the C boundary needs exactly one retained byte pipeline rule",
            ));
        };
        if byte_chain::calls(graph, function).is_none() {
            return Err(failure(
                "incomplete_byte_pipeline",
                function,
                "start the revision from a completed byte pipeline",
            ));
        }
        let isolate = self
            .isolate_as
            .as_deref()
            .map(|name| {
                variant_owner(graph, &graph.function_memberships(), function, name)
                    .map(|owner| (owner, name))
            })
            .transpose()?;
        if isolate.is_none()
            && (!graph.call_sites(function).is_empty()
                || c_abi::exports(graph)
                    .any(|(id, _, target, _)| id != boundary && target == function))
        {
            return Err(failure(
                "shared_byte_pipeline",
                boundary,
                "the implementation serves another call site or C export; set isolate_as to a new module function name",
            ));
        }
        let view_count = signature.params().len().saturating_sub(1);
        if !byte_chain::valid_views(&self.views, view_count) {
            return Err(failure(
                "invalid_pipeline_view",
                boundary,
                "select distinct, zero-based byte-view positions",
            ));
        }
        if self.views == *old_views {
            return Err(failure(
                "unchanged_byte_pipeline",
                boundary,
                "select a new view order",
            ));
        }
        let (reference_commit, changes) = self.example_source.revise(
            graph,
            path,
            accumulator,
            boundary,
            old_views,
            &self.views,
        )?;

        if changes.len() >= crate::review::plan::MAX_REQUIREMENT_REVISIONS {
            return Err(failure(
                "pipeline_reference_limit",
                boundary,
                "the planned requirements exceed the release revision limit",
            ));
        }

        let mut trial = graph.clone();
        let (function, preserved_function) = match isolate {
            Some((owner, name)) => {
                let state = byte_walk_state(graph, function)
                    .expect("the completed pipeline has a state type");
                let wrapper =
                    byte_pipeline::declare(&mut trial, owner, name, state, view_count, None)?;
                let Some(Node::CExport {
                    function: target, ..
                }) = trial.nodes.get_mut(&boundary)
                else {
                    unreachable!("selected a validated C export");
                };
                *target = wrapper;
                (wrapper, Some(function))
            }
            None => {
                clear_function_body(&mut trial, function);
                (function, None)
            }
        };
        let Node::Requirement {
            delegation: Some(Delegation::BytePipeline { views, .. }),
            statement,
            ..
        } = trial.nodes.get_mut(&requirement).unwrap()
        else {
            unreachable!("matched the retained byte pipeline rule");
        };
        views.clone_from(&self.views);
        *statement = self.statement;

        let mut adjusted_examples = Vec::with_capacity(changes.len());
        for (id, actual) in changes {
            let Node::Requirement {
                expected_result, ..
            } = trial.nodes.get_mut(&id).unwrap()
            else {
                unreachable!("matched a retained example");
            };
            *expected_result = Some(actual.into());
            adjusted_examples.push(id);
        }
        validate(&trial)?;
        *graph = trial;
        Ok(PlannedPipeline {
            boundary,
            function,
            preserved_function,
            requirement,
            views: self.views,
            adjusted_examples,
            reference_commit,
        })
    }
}
