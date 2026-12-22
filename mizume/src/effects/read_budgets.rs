//! Effective file read budgets used during code generation and review.
use crate::model::{BYTE_LIMIT, BoundFileReadLimit, Graph, Id, Node, ReadLimitScope};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Default, Eq, PartialEq)]
struct ReadLimits {
    per_read: Option<u32>,
    per_invocation: Option<u32>,
}

#[derive(Eq, PartialEq)]
pub(crate) struct ReadBudgets(BTreeMap<Option<Id>, ReadLimits>);

impl ReadBudgets {
    pub(crate) fn from_graph(graph: &Graph) -> Self {
        let mut limits = BTreeMap::<Option<Id>, ReadLimits>::new();
        let Some(entry) = graph.entry_interface() else {
            return Self(limits);
        };
        for node in graph.nodes.values() {
            if let Node::Requirement {
                file_read_limits: Some(entries),
                ..
            } = node
            {
                for &limit in entries {
                    let limit = entry
                        .bind_read_limit(limit)
                        .expect("checked executable read limit");
                    let for_path = limits.entry(limit.parameter).or_default();
                    let bound = match limit.scope {
                        ReadLimitScope::PerRead => &mut for_path.per_read,
                        ReadLimitScope::PerInvocation => &mut for_path.per_invocation,
                    };
                    *bound = Some(bound.map_or(limit.max_bytes, |old| old.min(limit.max_bytes)));
                }
            }
        }
        Self(limits)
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
