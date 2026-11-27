//! Derive retained checks from the pinned C entry and an explicit view order.
use super::{retained_examples, retained_return_example, validate};
use crate::{
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Literal, Node, ReturnValue},
    native::pipeline_reference::{Case, MAX_CALLS, observe},
};
use serde::Deserialize;
use std::{collections::BTreeSet, path::Path};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct Source {
    #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
    commit: String,
    entry: Id,
}

pub(super) struct Pipeline {
    pub boundary: Id,
    pub views: usize,
    pub order: Vec<usize>,
}

fn is_reference_entry(graph: &Graph, reference: &Graph, entry: Id, accumulator: Id) -> bool {
    let old = reference.nodes.get(&entry);
    matches!(old, Some(Node::CExport { function, .. }) if *function == accumulator)
        && graph.nodes.get(&entry) == old
}

pub(crate) fn example_sources(graph: &Graph, reference: &Graph, accumulator: Id) -> BTreeSet<Id> {
    retained_examples(reference)
        .filter_map(|example| {
            is_reference_entry(graph, reference, example.target, accumulator)
                .then_some(example.target)
        })
        .collect()
}

impl Source {
    fn load(&self, graph: &Graph, path: &Path, accumulator: Id) -> Outcome<(String, Graph)> {
        let (commit, reference) = crate::history::snapshot_at(path, &self.commit)?;
        validate(&reference)?;
        if !is_reference_entry(graph, &reference, self.entry, accumulator) {
            return Err(failure(
                "invalid_pipeline_reference",
                self.entry,
                "select the same C accumulator entry in the approved snapshot and the draft",
            ));
        }
        Ok((commit, reference))
    }

    pub(super) fn retain(
        self,
        graph: &mut Graph,
        path: &Path,
        accumulator: Id,
        pipelines: &[Pipeline],
    ) -> Outcome<Vec<Vec<Id>>> {
        let (commit, reference) = self.load(graph, path, accumulator)?;
        let sources: Vec<_> = retained_examples(&reference)
            .filter(|example| example.target == self.entry)
            .take(MAX_CALLS + 1)
            .collect();
        if sources.is_empty() {
            return Err(failure(
                "missing_reference_examples",
                self.entry,
                "the approved entry needs retained state-and-byte-view examples",
            ));
        }
        let mut original = Vec::with_capacity(sources.len());
        for sample in &sources {
            let (seed, buffer) = match sample.inputs {
                [Input::I32(seed), Input::Bytes(buffer)] => (Literal::Integer(*seed), buffer),
                [Input::Size { size }, Input::Bytes(buffer)] => {
                    (Literal::Size { size: *size }, buffer)
                }
                _ => {
                    return Err(failure(
                        "invalid_reference_example",
                        sample.id,
                        "the approved example must supply one state and one read-only byte view",
                    ));
                }
            };
            let expected = sample
                .expected
                .scalar()
                .filter(|value| value.ty() == seed.ty())
                .ok_or_else(|| {
                    failure(
                        "invalid_reference_example",
                        sample.id,
                        "the approved example must return the state type",
                    )
                })?;
            original.push((seed, buffer.as_ref(), (sample.id, expected)));
        }

        let mut cases = Vec::with_capacity(sources.len() * (pipelines.len() + 1));
        cases.extend(original.iter().map(|&(seed, buffer, expected)| Case {
            seed,
            views: vec![buffer],
            order: &[0],
            expected: Some(expected),
        }));
        for pipeline in pipelines {
            for &(seed, buffer, _) in &original {
                let views = (0..pipeline.views)
                    .map(|index| {
                        let start = buffer.len() * index / pipeline.views;
                        let end = buffer.len() * (index + 1) / pipeline.views;
                        &buffer[start..end]
                    })
                    .collect();
                cases.push(Case {
                    seed,
                    views,
                    order: &pipeline.order,
                    expected: None,
                });
            }
        }
        let observations = observe(&reference, self.entry, &cases)?;
        let mut deployed = Vec::with_capacity(pipelines.len());
        let mut derived = cases.iter().zip(observations).skip(sources.len());
        for pipeline in pipelines {
            let mut seen = BTreeSet::new();
            let mut inserted = Vec::new();
            for (sample, (case, result)) in sources.iter().zip(derived.by_ref().take(sources.len()))
            {
                let inputs: Vec<_> = std::iter::once(Input::from(ReturnValue::Scalar(case.seed)))
                    .chain(case.views.iter().map(|bytes| Input::Bytes((*bytes).into())))
                    .collect();
                if seen.insert(inputs.clone()) {
                    inserted.push(insert_node(
                        graph,
                        retained_return_example(
                            pipeline.boundary,
                            format!(
                                "Keep the ordered C result from {commit}, entry {}, example {}",
                                self.entry, sample.id
                            ),
                            inputs,
                            result.into(),
                        ),
                    )?);
                }
            }
            deployed.push(inserted);
        }
        validate(graph)?;
        Ok(deployed)
    }

    pub(super) fn revise(
        self,
        graph: &Graph,
        path: &Path,
        accumulator: Id,
        boundary: Id,
        old_order: &[usize],
        new_order: &[usize],
    ) -> Outcome<(String, Vec<(Id, Literal)>)> {
        let (commit, reference) = self.load(graph, path, accumulator)?;
        let samples: Vec<_> = retained_examples(graph)
            .filter(|example| example.target == boundary)
            .take(MAX_CALLS + 1)
            .collect();
        if samples.is_empty() {
            return Err(failure(
                "missing_reference_examples",
                boundary,
                "retain public examples before revising this pipeline",
            ));
        }
        let mut cases = Vec::with_capacity(samples.len() * 2);
        for sample in &samples {
            let invalid = || {
                failure(
                    "invalid_reference_example",
                    sample.id,
                    "the pipeline example needs state, read-only byte views, and a state result",
                )
            };
            let (first, views) = sample.inputs.split_first().ok_or_else(invalid)?;
            let seed = match *first {
                Input::I32(seed) => Literal::Integer(seed),
                Input::Size { size } => Literal::Size { size },
                _ => return Err(invalid()),
            };
            let views: Vec<_> = views
                .iter()
                .map(|input| match input {
                    Input::Bytes(bytes) => Some(bytes.as_ref()),
                    _ => None,
                })
                .collect::<Option<_>>()
                .ok_or_else(invalid)?;
            let expected = sample
                .expected
                .scalar()
                .filter(|value| value.ty() == seed.ty())
                .ok_or_else(invalid)?;
            cases.push(Case {
                seed,
                views,
                order: old_order,
                expected: Some((sample.id, expected)),
            });
        }
        let revised: Vec<_> = cases
            .iter()
            .cloned()
            .map(|mut case| {
                case.order = new_order;
                case.expected = None;
                case
            })
            .collect();
        cases.extend(revised);
        let results = observe(&reference, self.entry, &cases)?;
        let changes = samples
            .iter()
            .zip(results.into_iter().skip(samples.len()))
            .filter_map(|(sample, actual)| {
                (sample.expected.scalar() != Some(actual)).then_some((sample.id, actual))
            })
            .collect();
        Ok((commit, changes))
    }
}
