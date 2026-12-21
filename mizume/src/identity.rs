use crate::{
    kernel::{Outcome, failure},
    model::{Graph, Id},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) struct Tag([u8; 16]);

impl Tag {
    pub(crate) const ENCODED_LEN: usize = 22;

    fn fresh() -> Outcome<Self> {
        let mut bytes = [0; 16];
        getrandom::fill(&mut bytes)
            .map_err(|error| failure("allocation_identity_failed", None, error.to_string()))?;
        Ok(Self(bytes))
    }
}

impl Serialize for Tag {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&URL_SAFE_NO_PAD.encode(self.0))
    }
}

impl<'de> Deserialize<'de> for Tag {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let input = String::deserialize(deserializer)?;
        if input.len() != Self::ENCODED_LEN {
            return Err(serde::de::Error::custom(
                "invalid allocation identity tag length",
            ));
        }
        let bytes = URL_SAFE_NO_PAD
            .decode(input)
            .ok()
            .and_then(|bytes| bytes.try_into().ok())
            .ok_or_else(|| serde::de::Error::custom("invalid allocation identity tag"))?;
        Ok(Self(bytes))
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Origin {
    transaction: Tag,
    allocated_as: Id,
}

#[derive(Clone, Copy, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) enum Identity {
    AtTrackingStart(Id),
    Allocated(Origin),
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TrackedIds {
    lineage: Tag,
    start_id: Id,
    #[serde(deserialize_with = "crate::model::deserialize_unique_keys")]
    pub(crate) origins: BTreeMap<Id, Origin>,
}

impl TrackedIds {
    pub(crate) fn start(start_id: Id) -> Outcome<Self> {
        Ok(Self {
            lineage: Tag::fresh()?,
            start_id,
            origins: BTreeMap::new(),
        })
    }

    pub(crate) fn same_lineage(&self, other: &Self) -> bool {
        self.lineage == other.lineage && self.start_id == other.start_id
    }

    pub(crate) fn of(&self, id: Id) -> Identity {
        self.origins
            .get(&id)
            .copied()
            .map_or(Identity::AtTrackingStart(id), Identity::Allocated)
    }

    pub(crate) fn valid(&self, graph: &Graph) -> bool {
        let mut seen = BTreeSet::new();
        self.start_id.0 != 0
            && self.start_id.0 <= graph.next_id
            && graph
                .nodes
                .range_from(std::ops::Bound::Included(self.start_id))
                .map(|(id, _)| id)
                .eq(self.origins.keys())
            && self
                .origins
                .values()
                .all(|origin| origin.allocated_as >= self.start_id && seen.insert(origin))
    }
}

#[derive(Clone, Copy)]
pub(crate) enum AllocationMode {
    Fresh,
    Preview,
    Replay(Option<Tag>),
}

pub(crate) fn after_edits(graph: &Graph, first_id: Id) -> Outcome<Option<TrackedIds>> {
    stamp_allocations(graph, first_id, Tag::fresh)
}

pub(crate) fn prepare_allocations(
    base: &Graph,
    draft: &Graph,
    mode: AllocationMode,
) -> Outcome<(Option<TrackedIds>, Option<Tag>)> {
    let mut preview_nonce = None;
    let ids = stamp_allocations(draft, Id(base.next_id), || {
        let nonce = match mode {
            AllocationMode::Fresh => return Tag::fresh(),
            AllocationMode::Preview => {
                let nonce = Tag::fresh()?;
                preview_nonce = Some(nonce);
                nonce
            }
            AllocationMode::Replay(Some(nonce)) => nonce,
            AllocationMode::Replay(None) => {
                return Err(failure(
                    "release_preflight_allocation_required",
                    None,
                    "include the preflight_allocation_nonce from the preflight receipt",
                ));
            }
        };
        release_allocation(base, draft, nonce)
    })?;
    Ok((ids, preview_nonce))
}

// Reusing a receipt at another base or on different edits must not assign
// the same identities to otherwise independent allocations.
fn release_allocation(base: &Graph, draft: &Graph, nonce: Tag) -> Outcome<Tag> {
    let mut digest = Sha256::new();
    digest.update(b"mizume-release-allocation-v1\n");
    digest.update(nonce.0);
    for graph in [base, draft] {
        let key = crate::store::fingerprint(graph)
            .map_err(|error| failure("allocation_identity_failed", None, error.to_string()))?;
        digest.update(key);
    }
    let bytes = digest.finalize()[..16].try_into().expect("SHA-256 prefix");
    Ok(Tag(bytes))
}

fn stamp_allocations(
    graph: &Graph,
    first_id: Id,
    transaction: impl FnOnce() -> Outcome<Tag>,
) -> Outcome<Option<TrackedIds>> {
    let Some(mut ids) = graph.tracked_ids.clone() else {
        return Ok(None);
    };
    ids.origins.retain(|id, _| graph.nodes.contains_key(id));
    let mut inserted = graph.nodes.range_from(std::ops::Bound::Included(first_id));
    if let Some((&first, _)) = inserted.next() {
        let transaction = transaction()?;
        for allocated_as in std::iter::once(first).chain(inserted.map(|(&id, _)| id)) {
            ids.origins.insert(
                allocated_as,
                Origin {
                    transaction,
                    allocated_as,
                },
            );
        }
    }
    Ok(Some(ids))
}

pub(crate) fn keeps_old_numbers(older: &Graph, newer: &Graph) -> bool {
    match (&older.tracked_ids, &newer.tracked_ids) {
        (None, None) => true,
        (None, Some(current)) => older.next_id <= current.start_id.0,
        (Some(_), None) => false,
        (Some(previous), Some(current)) => {
            previous.same_lineage(current)
                && older
                    .nodes
                    .keys()
                    .filter(|id| newer.nodes.contains_key(id))
                    .all(|&id| previous.of(id) == current.of(id))
        }
    }
}
