//! Effective file read budgets used during code generation and review.
use crate::model::{
    BYTE_LIMIT, BoundFileReadLimit, EntryInterface, FileReadLimit, Graph, Id, Node, ReadLimitScope,
};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
struct ReadLimits {
    per_read: Option<u32>,
    per_invocation: Option<u32>,
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub(crate) struct ReadBudgets(BTreeMap<Option<Id>, ReadLimits>);

impl ReadBudgets {
    /// Rebind a validated historical graph after its IDs have been aligned for review.
    pub(crate) fn for_aligned_graph(graph: &Graph) -> Self {
        let entry = graph.entry_interface();
        let mut budgets = Self::default();
        for node in graph.nodes.values() {
            if let Node::Requirement {
                targets,
                file_read_limits: Some(limits),
                ..
            } = node
            {
                budgets
                    .include(entry, targets, limits)
                    .expect("alignment preserves the checked declaration");
            }
        }
        budgets
    }

    /// Merge the rule only if it selects distinct valid scopes on the executable entry.
    pub(crate) fn include(
        &mut self,
        entry: Option<EntryInterface<'_>>,
        targets: &[Id],
        limits: &[FileReadLimit],
    ) -> Option<()> {
        let entry = entry.filter(|entry| targets == [entry.entry] && !limits.is_empty())?;
        let mut rule = BTreeMap::<_, ReadLimits>::new();
        for &limit in limits {
            let limit = entry.bind_read_limit(limit)?;
            let bound = rule.entry(limit.parameter).or_default();
            let maximum = match limit.scope {
                ReadLimitScope::PerRead => &mut bound.per_read,
                ReadLimitScope::PerInvocation => &mut bound.per_invocation,
            };
            if maximum.replace(limit.max_bytes).is_some() {
                return None;
            }
        }
        for (parameter, bound) in rule {
            let current = self.0.entry(parameter).or_default();
            for (combined, incoming) in [
                (&mut current.per_read, bound.per_read),
                (&mut current.per_invocation, bound.per_invocation),
            ] {
                if let Some(maximum) = incoming {
                    *combined = Some(combined.map_or(maximum, |old| old.min(maximum)));
                }
            }
        }
        Some(())
    }

    fn limit(&self, argument: Option<Id>) -> ReadLimits {
        self.0.get(&argument).copied().unwrap_or_default()
    }

    fn per_read(&self, argument: Id) -> u64 {
        [
            self.limit(Some(argument)).per_read,
            self.limit(None).per_read,
        ]
        .into_iter()
        .flatten()
        .min()
        .map_or(BYTE_LIMIT as u64, u64::from)
    }

    pub(crate) fn invocation_limit(&self, argument: Option<Id>) -> Option<u32> {
        self.limit(argument).per_invocation
    }

    pub(crate) fn for_path(&self, argument: Id) -> Option<(u64, Option<u32>)> {
        (self.0.contains_key(&Some(argument)) || self.0.contains_key(&None)).then(|| {
            (
                self.per_read(argument),
                self.invocation_limit(Some(argument)),
            )
        })
    }

    pub(crate) fn candidate_per_read_limit(&self) -> u64 {
        self.limit(None).per_read.map_or(u64::MAX, u64::from)
    }

    fn total(&self, argument: Option<Id>) -> u64 {
        self.invocation_limit(argument).map_or(u64::MAX, u64::from)
    }

    pub(crate) fn maximum(
        &self,
        paths: impl Iterator<Item = Id>,
        condition: &BoundFileReadLimit,
        candidate_bytes: Option<u64>,
    ) -> u64 {
        let shared = self.total(None);
        let single = |path| self.per_read(path).min(self.total(Some(path)));
        // Any positive per-read budget allows repeated one-byte reads. A zero
        // budget is the only per-read cap that bounds the invocation total by itself.
        let cumulative = |path| {
            if self.per_read(path) == 0 {
                0
            } else {
                self.total(Some(path))
            }
        };
        let candidate_read = self.candidate_per_read_limit();
        let candidate_bytes = candidate_bytes.unwrap_or_default();
        let maximum = match (condition.scope, condition.parameter) {
            (ReadLimitScope::PerRead, Some(path)) => single(path),
            (ReadLimitScope::PerRead, None) => paths
                .map(single)
                .max()
                .unwrap_or(0)
                .max(candidate_bytes.min(candidate_read)),
            (ReadLimitScope::PerInvocation, Some(path)) => cumulative(path),
            (ReadLimitScope::PerInvocation, None) => {
                let candidate_total = if candidate_read == 0 {
                    0
                } else {
                    candidate_bytes
                };
                paths
                    .map(cumulative)
                    .fold(candidate_total, u64::saturating_add)
            }
        };
        maximum.min(shared)
    }
}
