use super::{AffineForm, Graph, Id, Literal, Node, RecordProjection, Type};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum ByteOrder {
    Little,
    Big,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BinaryField {
    pub field: Id,
    pub offset: u32,
    pub endian: ByteOrder,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BinaryObservation {
    pub projection: Id,
    pub field: Id,
    pub offset: u32,
    pub endian: ByteOrder,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub nonnegative: bool,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BinaryReadOutcome {
    pub sum: Id,
    pub decoded: Id,
    pub invalid: Id,
}

#[derive(Clone, Copy)]
pub(crate) struct BinaryPlacement {
    pub(crate) offset: u32,
    pub(crate) endian: ByteOrder,
    pub(crate) ty: Type,
}

impl BinaryPlacement {
    pub(crate) fn bits(self) -> u32 {
        self.ty.integer_width().expect("integer binary placement")
    }
}

pub(crate) struct StoredObservation {
    pub(crate) view: Id,
    pub(crate) axes: [usize; 2],
    pub(crate) form: AffineForm,
    pub(crate) placement: BinaryPlacement,
    pub(crate) nonnegative: bool,
}

pub(crate) struct BinaryLayout {
    pub(crate) record: Id,
    pub(crate) width: u32,
    pub(crate) stamp: [u8; 4],
    pub(crate) fields: Vec<(Id, BinaryPlacement)>,
    pub(crate) defaults: Vec<(Id, Literal)>,
    pub(crate) observations: Vec<StoredObservation>,
}

impl BinaryLayout {
    pub(crate) fn resolve(graph: &Graph, id: Id) -> Result<Self, &'static str> {
        let Some(Node::BinaryRecordLayout {
            record,
            width,
            stamp,
            fields,
            observations,
            ..
        }) = graph.nodes.get(&id)
        else {
            return Err("select a declared binary record layout");
        };
        let record_fields = graph
            .record_fields(*record)
            .ok_or("select a source record")?;
        let mut spans = vec![(0, stamp.len() as u32)];
        let mut unused: BTreeSet<_> = record_fields.iter().copied().collect();
        let mut add_placement = |offset, endian, ty| {
            let placement = BinaryPlacement { offset, endian, ty };
            let end = placement
                .offset
                .checked_add(placement.bits() / 8)
                .filter(|&end| end <= *width)
                .ok_or("store each field or observation inside the same frame");
            spans.push((offset, end?));
            Ok::<_, &'static str>(placement)
        };
        let mut stored = Vec::new();
        for &BinaryField {
            field,
            offset,
            endian,
        } in fields
        {
            let ty = graph
                .nodes
                .get(&field)
                .and_then(Node::declared_type)
                .filter(|ty| matches!(ty, Type::I32 | Type::I64 | Type::Size))
                .ok_or("store only i32, i64 or size record fields")?;
            if !unused.remove(&field) {
                return Err("store each declared record field at most once");
            }
            stored.push((field, add_placement(offset, endian, ty)?));
        }
        let mut defaults = Vec::new();
        for field in unused {
            let value = graph
                .record_default(field)
                .filter(|literal| matches!(literal.ty(), Type::I32 | Type::I64 | Type::Size))
                .ok_or("store each field or declare an integer default for it")?;
            defaults.push((field, value));
        }
        let mut derived = Vec::new();
        for &BinaryObservation {
            projection,
            field,
            offset,
            endian,
            nonnegative,
        } in observations
        {
            let projection = RecordProjection::resolve(graph, projection)?;
            let slot = projection
                .row_index(field)
                .filter(|_| projection.source == *record)
                .ok_or("select an observation over the same source record")?;
            derived.push(StoredObservation {
                view: projection.view,
                axes: projection.axes,
                form: projection.rows[slot].form(),
                placement: add_placement(offset, endian, Type::I64)?,
                nonnegative,
            });
        }
        spans.sort_unstable();
        if *width < stamp.len() as u32 || spans.windows(2).any(|pair| pair[0].1 > pair[1].0) {
            return Err("place the stamp, fields and observations in disjoint parts of the frame");
        }
        Ok(Self {
            record: *record,
            width: *width,
            stamp: *stamp,
            fields: stored,
            defaults,
            observations: derived,
        })
    }
}
