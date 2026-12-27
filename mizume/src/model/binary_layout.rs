use super::{AffineForm, Graph, Id, Literal, Node, RecordProjection, Type};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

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
pub struct BinaryLayoutMember {
    pub layout: Id,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub writable: bool,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BinaryReadOutcome {
    pub sum: Id,
    pub decoded: Id,
    pub invalid: Id,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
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

#[derive(Debug)]
pub(crate) struct StoredObservation {
    pub(crate) view: Id,
    pub(crate) axes: [usize; 2],
    pub(crate) form: AffineForm,
    pub(crate) placement: BinaryPlacement,
    pub(crate) nonnegative: bool,
}

#[derive(Debug)]
pub(crate) struct BinaryLayout {
    pub(crate) record: Id,
    pub(crate) width: u32,
    pub(crate) stamp: [u8; 4],
    pub(crate) fields: Vec<(Id, BinaryPlacement)>,
    pub(crate) defaults: Vec<(Id, Literal)>,
    pub(crate) observations: Vec<StoredObservation>,
}

#[derive(Debug)]
pub(crate) struct BinaryLayouts(Layouts);

#[derive(Debug)]
enum Layouts {
    Physical(Arc<BinaryLayout>),
    Family {
        record: Id,
        members: Vec<(Arc<BinaryLayout>, bool)>,
    },
}

impl BinaryLayouts {
    pub(crate) fn name(node: &Node) -> Option<&str> {
        match node {
            Node::BinaryRecordLayout { name, .. } | Node::BinaryLayoutFamily { name, .. } => {
                Some(name)
            }
            _ => None,
        }
    }

    pub(crate) fn resolve(graph: &Graph, id: Id) -> Result<&Self, &str> {
        if !matches!(
            graph.nodes.get(&id),
            Some(Node::BinaryRecordLayout { .. } | Node::BinaryLayoutFamily { .. })
        ) {
            return Err("select a declared binary record layout");
        }
        graph.binary_formats().get(id)
    }

    fn family(
        members: &[BinaryLayoutMember],
        physical: &BTreeMap<Id, Result<Self, String>>,
    ) -> Result<Self, String> {
        let mut record = None;
        let mut stamps = BTreeSet::new();
        let mut layouts = Vec::new();
        for member in members {
            let member_error = |message| format!("layout {}: {message}", member.layout);
            let layout = physical
                .get(&member.layout)
                .ok_or_else(|| member_error("select a declared binary record layout"))?
                .as_ref()
                .map_err(|reason| member_error(reason))?;
            let Layouts::Physical(layout) = &layout.0 else {
                unreachable!("resolve family members before assembling families");
            };
            let layout = Arc::clone(layout);
            if *record.get_or_insert(layout.record) != layout.record {
                return Err(member_error(
                    "use the same nominal record for every physical layout",
                ));
            }
            if !stamps.insert(layout.stamp) {
                return Err(member_error(
                    "assign each family member a distinct four-byte stamp",
                ));
            }
            layouts.push((layout, member.writable));
        }
        Ok(Self(Layouts::Family {
            record: record.ok_or("declare at least one physical layout")?,
            members: layouts,
        }))
    }

    pub(crate) fn record(&self) -> Id {
        match &self.0 {
            Layouts::Physical(layout) => layout.record,
            Layouts::Family { record, .. } => *record,
        }
    }

    fn members(&self) -> impl Iterator<Item = (&BinaryLayout, bool)> {
        let (physical, family) = match &self.0 {
            Layouts::Physical(layout) => (Some(layout.as_ref()), &[][..]),
            Layouts::Family { members, .. } => (None, members.as_slice()),
        };
        physical.into_iter().map(|layout| (layout, true)).chain(
            family
                .iter()
                .map(|(layout, writable)| (layout.as_ref(), *writable)),
        )
    }

    pub(crate) fn selected(&self, write: bool) -> impl Iterator<Item = &BinaryLayout> {
        self.members()
            .filter_map(move |(layout, writable)| (!write || writable).then_some(layout))
    }

    pub(crate) fn max_frame_width(&self) -> u32 {
        self.selected(false)
            .map(|layout| layout.width)
            .max()
            .expect("nonempty binary format")
    }

    /// Reach published formats through the declarations that determine their wire behavior.
    pub(crate) fn changed_public_format(
        before: &Graph,
        after: &Graph,
        changed: impl IntoIterator<Item = Id>,
        relocate: impl Fn(Id) -> Option<Id>,
    ) -> Option<Id> {
        before.nodes.published_formats().next()?;
        let incoming = before.incoming();
        let mut pending: Vec<_> = changed.into_iter().collect();
        let mut visited = BTreeSet::new();
        while let Some(id) = pending.pop() {
            if !visited.insert(id) {
                continue;
            }
            if before.nodes.format_owner(id).is_some()
                && !Self::preserves_public(id, before, after, &relocate)
            {
                return Some(id);
            }
            if let Some(Node::Module { formats, .. }) = before.nodes.get(&id) {
                let owner = relocate(id);
                pending.extend(formats.iter().copied().filter(|&format| {
                    owner.is_none()
                        || relocate(format).and_then(|format| after.nodes.format_owner(format))
                            != owner
                }));
            }
            pending.extend(incoming.to(id).iter().filter_map(|edge| {
                matches!(
                    &before.nodes[&edge.source],
                    Node::RecordType { .. }
                        | Node::RecordProjection { .. }
                        | Node::BinaryRecordLayout { .. }
                        | Node::BinaryLayoutFamily { .. }
                )
                .then_some(edge.source)
            }));
        }
        None
    }

    fn preserves_public(
        id: Id,
        before: &Graph,
        after: &Graph,
        relocate: impl Fn(Id) -> Option<Id>,
    ) -> bool {
        let Some(target) = relocate(id) else {
            return false;
        };
        let Some(owner) = before.nodes.format_owner(id).and_then(&relocate) else {
            return false;
        };
        if after.nodes.format_owner(target) != Some(owner) {
            return false;
        }
        let Some(old) = before.nodes.get(&id) else {
            return true;
        };
        let Some(new) = after.nodes.get(&target) else {
            return false;
        };
        if old.role() != new.role() || Self::name(old) != Self::name(new) {
            return false;
        }
        let Ok(old) = Self::resolve(before, id) else {
            // A draft may contain an incomplete declaration already.
            return true;
        };
        let Ok(new) = Self::resolve(after, target) else {
            return false;
        };
        if relocate(old.record()) != Some(new.record()) {
            return false;
        }
        let Some(record) = before
            .record_fields(old.record())
            .expect("validated source record")
            .iter()
            .copied()
            .map(&relocate)
            .collect::<Option<Vec<_>>>()
        else {
            return false;
        };
        let next_record = after
            .record_fields(new.record())
            .expect("validated source record");
        let by_stamp: BTreeMap<_, _> = new
            .members()
            .map(|member| (member.0.stamp, member))
            .collect();
        old.members().all(|(layout, writable)| {
            by_stamp
                .get(&layout.stamp)
                .is_some_and(|(next, next_writable)| {
                    writable == *next_writable
                        && layout.preserves(next, &record, next_record, &relocate)
                })
        })
    }
}

/// Immutable format projections share the lifetime of the node declarations.
#[derive(Debug)]
pub(super) struct BinaryFormats(BTreeMap<Id, Result<BinaryLayouts, String>>);

impl BinaryFormats {
    pub(super) fn collect(graph: &Graph) -> Self {
        let mut formats = BTreeMap::new();
        let mut families = Vec::new();
        for (&id, node) in &graph.nodes {
            match node {
                Node::BinaryRecordLayout { .. } => {
                    let layout = BinaryLayout::derive(graph, id)
                        .map(Arc::new)
                        .map(|layout| BinaryLayouts(Layouts::Physical(layout)));
                    formats.insert(id, layout.map_err(str::to_owned));
                }
                Node::BinaryLayoutFamily { members, .. } => families.push((id, members)),
                _ => {}
            }
        }
        let families: Vec<_> = families
            .into_iter()
            .map(|(id, members)| (id, BinaryLayouts::family(members, &formats)))
            .collect();
        formats.extend(families);
        Self(formats)
    }

    fn get(&self, id: Id) -> Result<&BinaryLayouts, &str> {
        self.0[&id].as_ref().map_err(String::as_str)
    }
}

impl BinaryLayout {
    pub(crate) fn declared_width(graph: &Graph, id: Id) -> Option<u32> {
        match graph.nodes.get(&id)? {
            Node::BinaryRecordLayout { width, .. } => Some(*width),
            _ => None,
        }
    }

    fn preserves(
        &self,
        next: &Self,
        record: &[Id],
        next_record: &[Id],
        relocate: impl Fn(Id) -> Option<Id>,
    ) -> bool {
        self.width == next.width
            && self.fields.len() == next.fields.len()
            && {
                let fields = BTreeMap::from_iter(next.fields.iter().copied());
                self.fields.iter().all(|&(field, placement)| {
                    relocate(field).and_then(|id| fields.get(&id)) == Some(&placement)
                })
            }
            && {
                let defaults = BTreeMap::from_iter(next.defaults.iter().copied());
                self.defaults.iter().all(|&(field, value)| {
                    relocate(field).and_then(|id| defaults.get(&id)) == Some(&value)
                })
            }
            && self.observation_signatures(record) == next.observation_signatures(next_record)
    }

    fn observation_signatures(&self, fields: &[Id]) -> BTreeMap<u32, ObservationSignature> {
        self.observations
            .iter()
            .map(|slot| {
                let coefficients = slot
                    .axes
                    .into_iter()
                    .zip(slot.form.factors)
                    .filter_map(|(axis, factor)| (factor != 0).then_some((fields[axis], factor)))
                    .collect();
                (
                    slot.placement.offset,
                    ObservationSignature {
                        endian: slot.placement.endian,
                        nonnegative: slot.nonnegative,
                        constant: slot.form.offset,
                        coefficients,
                    },
                )
            })
            .collect()
    }

    pub(crate) fn resolve(graph: &Graph, id: Id) -> Result<&Self, &str> {
        if Self::declared_width(graph, id).is_none() {
            return Err("select a declared binary record layout");
        }
        match &BinaryLayouts::resolve(graph, id)?.0 {
            Layouts::Physical(layout) => Ok(layout),
            Layouts::Family { .. } => unreachable!("checked physical declaration"),
        }
    }

    fn derive(graph: &Graph, id: Id) -> Result<Self, &'static str> {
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
                .filter(|ty| ty.integer_width().is_some())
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
                .filter(|literal| literal.ty().integer_width().is_some())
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

#[derive(Eq, PartialEq)]
struct ObservationSignature {
    endian: ByteOrder,
    nonnegative: bool,
    constant: i32,
    coefficients: BTreeMap<Id, i64>,
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn shared_formats_recompute_after_a_dependent_draft_edit() {
        let original: Graph = serde_json::from_value(json!({
            "format": 1, "revision": 1, "next_id": 7, "entry": null,
            "nodes": {
                "1": {"kind": "module", "name": "wire", "functions": [], "exports": [], "formats": [5, 6]},
                "2": {"kind": "record_field", "name": "value", "ty": "i32"},
                "3": {"kind": "record_type", "name": "record", "fields": [2]},
                "4": {"kind": "binary_record_layout", "name": "v1", "record": 3, "width": 8,
                    "stamp": [77, 90, 76, 1], "fields": [{"field": 2, "offset": 4, "endian": "little"}]},
                "5": {"kind": "binary_layout_family", "name": "first", "members": [{"layout": 4}]},
                "6": {"kind": "binary_layout_family", "name": "second", "members": [{"layout": 4}]}
            }
        })).unwrap();
        let physical = BinaryLayout::resolve(&original, Id(4)).unwrap();
        for family in [Id(5), Id(6)] {
            let layout = BinaryLayouts::resolve(&original, family).unwrap();
            assert!(std::ptr::eq(
                physical,
                layout.selected(false).next().unwrap()
            ));
        }

        let mut draft = original.clone();
        let field = |ty| Node::RecordField {
            name: "value".into(),
            ty,
            default: None,
        };
        draft.nodes.insert(Id(2), field(Type::I64));
        assert_eq!(
            BinaryLayouts::resolve(&draft, Id(5)).unwrap_err(),
            "layout 4: store each field or observation inside the same frame"
        );
        assert_eq!(BinaryLayout::resolve(&original, Id(4)).unwrap().width, 8);
        assert!(BinaryLayouts::preserves_public(
            Id(5),
            &draft,
            &original,
            Some
        ));

        draft.nodes.insert(Id(2), field(Type::I32));
        assert_eq!(
            BinaryLayouts::resolve(&draft, Id(5))
                .unwrap()
                .max_frame_width(),
            8
        );
        assert!(BinaryLayouts::preserves_public(
            Id(5),
            &original,
            &draft,
            Some
        ));
    }
}
