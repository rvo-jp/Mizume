//! Prepare a scoped contract change without publishing an implementation.
use super::{pipeline_examples::Source, validate};
use crate::{
    check::byte_chain,
    kernel::{Outcome, failure},
    library,
    model::{Delegation, Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PipelinePlan {
    symbol: String,
    views: Vec<usize>,
    statement: String,
    example_source: Source,
}

#[derive(Serialize)]
pub(crate) struct PlannedPipeline {
    boundary: Id,
    function: Id,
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
        let (boundary, _, function, signature) = library::exports(graph)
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
        if !graph.call_sites(function).is_empty()
            || library::exports(graph)
                .any(|(id, _, target, _)| id != boundary && target == function)
        {
            return Err(failure(
                "shared_byte_pipeline",
                boundary,
                "the selected implementation also serves another call site or C export",
            ));
        }
        if !byte_chain::valid_views(&self.views, signature.params().len().saturating_sub(1)) {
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
        let Node::Function {
            body,
            result,
            returns,
            ..
        } = trial.nodes[&function]
        else {
            unreachable!("the validated C boundary references a function");
        };
        let original_body = trial
            .nodes
            .insert(
                body,
                Node::Block {
                    statements: Vec::new(),
                },
            )
            .unwrap();
        let original_result = trial
            .nodes
            .insert(result, Node::Hole { ty: returns })
            .unwrap();
        let mut remove = Vec::new();
        original_body.children(|child, _| remove.push(child));
        original_result.children(|child, _| remove.push(child));
        while let Some(id) = remove.pop() {
            trial
                .nodes
                .remove(&id)
                .expect("validated containment")
                .children(|child, _| remove.push(child));
        }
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
            requirement,
            views: self.views,
            adjusted_examples,
            reference_commit,
        })
    }
}
