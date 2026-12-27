use super::{AlignedBase, Boundary, BoundaryEvidence, Item};
use crate::{
    effects::{Effect, EffectIndex, EffectWitness},
    model::{FileEffect, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

const SAMPLES: usize = 4;

#[derive(Clone, Copy, Ord, PartialOrd, Eq, PartialEq, Serialize)]
struct Access {
    effect: FileEffect,
    argument: Option<usize>,
}

#[derive(Clone, Copy, Ord, PartialOrd, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Uncertainty {
    Hole,
    ExternalCall,
    ReadOrigin,
    ReadRelativeOrigin,
    WriteOrigin,
}

#[derive(Default)]
struct Observed {
    access: BTreeMap<Access, EffectWitness>,
    unknown: BTreeSet<Uncertainty>,
}

impl Observed {
    fn from_function(graph: &Graph, index: &EffectIndex, function: Id) -> Self {
        let Node::Function { params, .. } = &graph.nodes[&function] else {
            unreachable!("a public boundary refers to a validated function");
        };
        let mut observed = Self::default();
        if index.witness(function, Effect::Pending).is_some() {
            observed.unknown.insert(Uncertainty::Hole);
        }
        if index.witness(function, Effect::ExternalCall).is_some() {
            observed.unknown.insert(Uncertainty::ExternalCall);
        }
        let paths = index.paths().expect("the comparison indexes file paths");
        for kind in FileEffect::ALL {
            for site in paths.uses(function, kind) {
                let argument = site.parameter.map(|parameter| {
                    params
                        .iter()
                        .position(|&id| id == parameter)
                        .expect("a path origin belongs to the analyzed function")
                });
                if argument.is_none() {
                    observed.unknown.insert(match kind {
                        FileEffect::Read => Uncertainty::ReadOrigin,
                        FileEffect::ReadRelative => Uncertainty::ReadRelativeOrigin,
                        FileEffect::Write => Uncertainty::WriteOrigin,
                    });
                }
                observed.access.insert(
                    Access {
                        effect: kind,
                        argument,
                    },
                    site.witness,
                );
            }
        }
        observed
    }
}

#[derive(Serialize)]
struct Evidence {
    #[serde(flatten)]
    access: Access,
    witness: EffectWitness,
}

#[derive(Default, Serialize)]
struct Changes {
    count: usize,
    samples: Vec<Evidence>,
}

impl Changes {
    fn between(prior: &Observed, current: &Observed, position: impl Fn(Id) -> Id) -> Self {
        let mut changes = Self::default();
        for (&access, &witness) in &current.access {
            if prior.access.contains_key(&access) {
                continue;
            }
            changes.count += 1;
            if changes.samples.len() < SAMPLES {
                changes.samples.push(Evidence {
                    access,
                    witness: EffectWitness {
                        function: position(witness.function),
                        operation: position(witness.operation),
                        first_call: witness.first_call.map(&position),
                    },
                });
            }
        }
        changes
    }
}

#[derive(Serialize)]
pub(super) struct Row {
    added_possible_access: Changes,
    removed_possible_access: Changes,
    #[serde(skip_serializing_if = "BTreeSet::is_empty")]
    unknown_before: BTreeSet<Uncertainty>,
    #[serde(skip_serializing_if = "BTreeSet::is_empty")]
    unknown_after: BTreeSet<Uncertainty>,
}

#[derive(Default, Serialize)]
pub(super) struct Summary {
    affected_boundaries: usize,
    with_access_changes: usize,
    unknown_before: usize,
    unknown_after: usize,
}

#[derive(Default)]
pub(super) struct Comparison {
    pub summary: Summary,
    pub items: BTreeMap<Id, Row>,
}

fn function(id: Id, boundary: &BoundaryEvidence) -> Id {
    match boundary.boundary {
        Boundary::Function { .. } => id,
        Boundary::CExport { function } => function,
    }
}

pub(super) fn compare(
    baseline: &AlignedBase,
    candidate: &Graph,
    boundaries: &BTreeMap<Id, Item<BoundaryEvidence>>,
) -> Comparison {
    let base = &baseline.graph;
    let mut comparison = Comparison::default();
    comparison.summary.affected_boundaries = boundaries.len();
    if boundaries.is_empty() {
        return comparison;
    }
    let before_index = EffectIndex::of(base, true);
    let after_index = EffectIndex::of(candidate, true);
    let mut before = BTreeMap::new();
    let mut after = BTreeMap::new();
    let absent = Observed::default();
    for (&id, row) in boundaries {
        let old = row.before.as_ref().map_or(&absent, |boundary| {
            let function = function(id, boundary);
            before
                .entry(function)
                .or_insert_with(|| Observed::from_function(base, &before_index, function))
        });
        let new = row.after.as_ref().map_or(&absent, |boundary| {
            let function = function(id, boundary);
            after
                .entry(function)
                .or_insert_with(|| Observed::from_function(candidate, &after_index, function))
        });
        let added = Changes::between(old, new, |id| id);
        let removed = Changes::between(new, old, |id| baseline.source_id(id));
        let changed = added.count != 0 || removed.count != 0;
        comparison.summary.with_access_changes += usize::from(changed);
        comparison.summary.unknown_before += usize::from(!old.unknown.is_empty());
        comparison.summary.unknown_after += usize::from(!new.unknown.is_empty());
        if changed || !old.unknown.is_empty() || !new.unknown.is_empty() {
            comparison.items.insert(
                id,
                Row {
                    added_possible_access: added,
                    removed_possible_access: removed,
                    unknown_before: old.unknown.clone(),
                    unknown_after: new.unknown.clone(),
                },
            );
        }
    }
    comparison
}
