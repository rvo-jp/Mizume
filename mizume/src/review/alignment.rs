//! Align the baseline's references to the candidate by allocation identity.
use crate::{
    identity,
    kernel::{Outcome, failure},
    model::{Graph, Id},
    native::equivalence::{self, Equivalence},
};
use serde_json::{Value, json};
use std::{collections::BTreeMap, sync::Arc};

pub(super) struct AlignedBase {
    pub(super) graph: Arc<Graph>,
    historical: Option<Arc<Graph>>,
    source_ids: BTreeMap<Id, Id>,
    pub(super) relocated_nodes: usize,
}

impl AlignedBase {
    pub(super) fn prepare(base: impl Into<Arc<Graph>>, candidate: &Graph) -> Outcome<Self> {
        let base = base.into();
        let mut translation = BTreeMap::new();
        let mut relocated_nodes = 0;
        if let (Some(old), Some(new)) = (&base.tracked_ids, &candidate.tracked_ids) {
            if !old.same_lineage(new) {
                return Err(identity_mismatch());
            }
            let candidate_ids: BTreeMap<_, _> = new
                .origins
                .iter()
                .map(|(&id, &origin)| (origin, id))
                .collect();
            let spare_start = base.next_id.max(candidate.next_id);
            let mut unused = (spare_start..u32::MAX)
                .chain(1..spare_start)
                .map(Id)
                .filter(|id| !base.nodes.contains_key(id) && !candidate.nodes.contains_key(id));
            for (&original, origin) in &old.origins {
                let key = if let Some(&current) = candidate_ids.get(origin) {
                    relocated_nodes += usize::from(current != original);
                    current
                } else if candidate.nodes.contains_key(&original) {
                    // A removed allocation can share its old number with a
                    // distinct candidate node. Give it a separate review key.
                    unused.next().ok_or_else(|| {
                        failure(
                            "review_id_exhausted",
                            None,
                            "no free key for a removed node",
                        )
                    })?
                } else {
                    original
                };
                if key != original {
                    translation.insert(original, key);
                }
            }
        } else if !identity::keeps_old_numbers(&base, candidate) {
            return Err(identity_mismatch());
        }
        if translation.is_empty() {
            return Ok(Self {
                graph: base,
                historical: None,
                source_ids: BTreeMap::new(),
                relocated_nodes,
            });
        }

        let key = |id| translation.get(&id).copied().unwrap_or(id);
        // The aligned view lets pure proofs compare logical fields after a merge.
        // Ordinary historical replay uses the original snapshot below.
        let nodes: BTreeMap<_, _> = base
            .nodes
            .iter()
            .map(|(&id, node)| {
                let mut node = node.clone();
                node.map_ids(key);
                (key(id), node)
            })
            .collect();
        debug_assert_eq!(base.nodes.len(), nodes.len());
        let next_id = nodes
            .last_key_value()
            .map_or(base.next_id, |(id, _)| base.next_id.max(id.0 + 1));
        let graph = Graph {
            format: base.format,
            revision: base.revision,
            next_id,
            entry: base.entry.map(key),
            nodes: nodes.into(),
            tracked_ids: None,
        };
        Ok(Self {
            graph: Arc::new(graph),
            historical: Some(base),
            source_ids: translation.into_iter().map(|(id, key)| (key, id)).collect(),
            relocated_nodes,
        })
    }

    pub(super) fn historical(&self) -> &Graph {
        self.historical.as_ref().unwrap_or(&self.graph)
    }

    pub(super) fn has_translation(&self) -> bool {
        !self.source_ids.is_empty()
    }

    pub(super) fn source_id(&self, key: Id) -> Id {
        self.source_ids.get(&key).copied().unwrap_or(key)
    }

    pub(super) fn equivalence(&self, candidate: &Graph, target: Id) -> Outcome<(Id, Equivalence)> {
        self.equivalence_for(candidate, target, None)
    }

    pub(super) fn equivalence_for(
        &self,
        candidate: &Graph,
        target: Id,
        field: Option<Id>,
    ) -> Outcome<(Id, Equivalence)> {
        if !self.graph.nodes.contains_key(&target) {
            return Err(failure(
                "invalid_equivalence_target",
                target,
                "select a public function with the same allocation in both snapshots",
            ));
        }
        let result = match field {
            Some(field) => equivalence::compare_field(&self.graph, candidate, target, field)?,
            None => equivalence::compare(&self.graph, candidate, target)?,
        };
        Ok((self.source_id(target), self.remap_equivalence(result)))
    }

    /// Both module export lists were checked against the validated snapshots.
    pub(super) fn compare_module_export(&self, candidate: &Graph, target: Id) -> Equivalence {
        self.remap_equivalence(equivalence::compare_results(&self.graph, candidate, target))
    }

    fn remap_equivalence(&self, mut result: Equivalence) -> Equivalence {
        // The proof fragment sees logical record values using aligned IDs.
        // A diagnostic in the approved code should still name its original node.
        if let Equivalence::Unsupported {
            side: "baseline",
            node,
            ..
        } = &mut result
        {
            *node = self.source_id(*node);
        }
        result
    }

    pub(super) fn postcondition(
        &self,
        candidate: &Graph,
        target: Id,
        base_predicate: Id,
    ) -> Outcome<crate::native::equivalence::Postcondition> {
        use crate::native::equivalence::{Postcondition, verify_postcondition};

        let (reference, predicate) = self.approved_predicate(base_predicate)?;
        let mut result = verify_postcondition(reference, predicate, candidate, target)?;
        if let Postcondition::Unsupported {
            side: "predicate",
            node,
            ..
        } = &mut result
        {
            *node = self.source_id(*node);
        }
        Ok(result)
    }

    pub(super) fn approved_predicate(&self, base_predicate: Id) -> Outcome<(&Graph, Id)> {
        if !self
            .historical()
            .function_memberships()
            .get(&base_predicate)
            .is_some_and(|member| member.exported)
        {
            return Err(failure(
                "invalid_postcondition_predicate",
                base_predicate,
                "select a public predicate in the approved commit",
            ));
        }
        let predicate = self
            .source_ids
            .iter()
            .find_map(|(&key, &source)| (source == base_predicate).then_some(key))
            .unwrap_or(base_predicate);
        Ok((&self.graph, predicate))
    }

    pub(super) fn annotate(&self, items: &mut [Value]) {
        if !self.has_translation() {
            return;
        }
        for row in items {
            let key = Id(row["id"].as_u64().expect("review row has a key") as u32);
            if let Some(id) = self.source_ids.get(&key) {
                row["base_id"] = json!(id);
            }
        }
    }
}

fn identity_mismatch() -> crate::kernel::Failure {
    failure(
        "review_identity_mismatch",
        None,
        "choose a baseline from the same tracked lineage",
    )
}
