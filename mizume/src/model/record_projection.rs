use super::{Graph, Id, Node, Type};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ProjectionRow {
    pub field: Id,
    pub factors: [i32; 2],
    pub offset: i32,
}

impl ProjectionRow {
    pub(crate) fn form(self) -> AffineForm {
        AffineForm {
            factors: self.factors.map(i64::from),
            offset: self.offset,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ProjectionOutcome {
    pub sum: Id,
    pub updated: Id,
    pub unrepresentable: Id,
}

impl ProjectionOutcome {
    pub(crate) fn has_variants(self, graph: &Graph, source: Id) -> bool {
        graph.sum_variants(self.sum).is_some_and(|variants| {
            variants.len() == 2
                && self.updated != self.unrepresentable
                && variants.contains(&self.updated)
                && variants.contains(&self.unrepresentable)
        }) && matches!(graph.nodes.get(&self.updated),
            Some(Node::SumVariant { payload: Some(Type::Record(record)), .. }) if *record == source)
            && matches!(
                graph.nodes.get(&self.unrepresentable),
                Some(Node::SumVariant { payload: None, .. })
            )
    }
}

/// Layout positions and safe intermediate ranges derived from the declaration.
pub(crate) struct RecordProjection {
    pub(crate) source: Id,
    pub(crate) view: Id,
    pub(crate) axes: [usize; 2],
    pub(crate) rows: [ProjectionRow; 2],
    pub(crate) bounds: [(i64, i64); 2],
    pub(crate) determinant: i64,
    pub(crate) inverse_numerators: [AffineForm; 2],
}

impl RecordProjection {
    pub(crate) fn resolve(graph: &Graph, id: Id) -> Result<Self, &'static str> {
        let Some(Node::RecordProjection {
            source,
            view,
            axes,
            rows,
            ..
        }) = graph.nodes.get(&id)
        else {
            return Err("select a declared record projection");
        };
        let source_fields = graph
            .record_fields(*source)
            .ok_or("select a source record")?;
        let view_fields = graph.record_fields(*view).ok_or("select a view record")?;
        let is_field = |id, expected| {
            matches!(graph.nodes.get(&id),
            Some(Node::RecordField { ty, .. }) if *ty == expected)
        };
        if graph.record_value_type(*source) != Some(Type::Record(*source))
            || axes[0] == axes[1]
            || axes.iter().any(|axis| !is_field(*axis, Type::I32))
        {
            return Err("select two distinct i32 fields in an owned source record");
        }
        let position = |field| {
            source_fields
                .iter()
                .position(|&id| id == field)
                .ok_or("select source axes that belong to the declared record")
        };
        let axes = [position(axes[0])?, position(axes[1])?];
        if view_fields.len() != 2 || !view_fields.iter().all(|&field| is_field(field, Type::I64)) {
            return Err("select a view record containing two i64 fields");
        }
        let row = |field| {
            rows.iter()
                .find(|row| row.field == field)
                .copied()
                .ok_or("define one observation for each field in the view record")
        };
        let rows = [row(view_fields[0])?, row(view_fields[1])?];
        let range_error =
            "the observation or its inverse can exceed the supported signed i64 range";
        let bounds_for =
            |row: ProjectionRow| row.form().checked_range([Range::I32; 2]).ok_or(range_error);
        let output = [bounds_for(rows[0])?, bounds_for(rows[1])?];
        let bounds = output.map(|bounds| bounds.as_i64().expect("checked range"));
        let [a, b] = rows[0].form().factors;
        let [c, d] = rows[1].form().factors;
        let determinant: i64 = (i128::from(a) * i128::from(d) - i128::from(b) * i128::from(c))
            .try_into()
            .map_err(|_| range_error)?;
        if determinant == 0 {
            return Err("use independent observations that can determine both source fields");
        }
        let inverse_numerators = [
            AffineForm {
                factors: [d, -b],
                offset: 0,
            },
            AffineForm {
                factors: [-c, a],
                offset: 0,
            },
        ];
        // The offset is subtracted only after the requested value is in its
        // checked row range. Reuse the expressions emitted by native lowering.
        let deltas = std::array::from_fn(|i| output[i].shift(-i128::from(rows[i].offset)));
        for numerator in inverse_numerators {
            let range = numerator.checked_range(deltas).ok_or(range_error)?;
            if determinant == -1 && range.low == i128::from(i64::MIN) {
                return Err(range_error);
            }
        }
        Ok(Self {
            source: *source,
            view: *view,
            axes,
            rows,
            bounds,
            determinant,
            inverse_numerators,
        })
    }

    pub(crate) fn row_index(&self, field: Id) -> Option<usize> {
        self.rows.iter().position(|row| row.field == field)
    }
}

#[derive(Clone, Copy)]
pub(crate) struct AffineForm {
    pub(crate) factors: [i64; 2],
    pub(crate) offset: i32,
}

impl AffineForm {
    fn checked_range(self, [left, right]: [Range; 2]) -> Option<Range> {
        // Must match native lowering: two products, their sum, then the offset.
        // An in-range final value alone cannot justify the intermediate sum.
        let [a, b] = self.factors;
        let left = left.scale(a);
        let right = right.scale(b);
        left.as_i64()?;
        right.as_i64()?;
        let linear = left.add(right);
        linear.as_i64()?;
        let output = linear.shift(i128::from(self.offset));
        output.as_i64()?;
        Some(output)
    }
}

#[derive(Clone, Copy)]
struct Range {
    low: i128,
    high: i128,
}

impl Range {
    const I32: Self = Self {
        low: i32::MIN as i128,
        high: i32::MAX as i128,
    };

    fn scale(self, number: i64) -> Self {
        let left = self.low * i128::from(number);
        let right = self.high * i128::from(number);
        Self {
            low: left.min(right),
            high: left.max(right),
        }
    }

    fn add(self, other: Self) -> Self {
        Self {
            low: self.low + other.low,
            high: self.high + other.high,
        }
    }

    fn shift(self, offset: i128) -> Self {
        Self {
            low: self.low + offset,
            high: self.high + offset,
        }
    }

    fn as_i64(self) -> Option<(i64, i64)> {
        Some((self.low.try_into().ok()?, self.high.try_into().ok()?))
    }
}
