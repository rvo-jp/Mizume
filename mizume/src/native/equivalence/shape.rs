//! Canonical logical boundaries for the scalar components of public values.
use crate::model::{Graph, Id, Node, Type};
use std::collections::BTreeMap;

#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct Boundary {
    pub(super) params: Vec<ValueShape>,
    pub(super) returns: ValueShape,
    pub(super) choices: BTreeMap<Id, BTreeMap<i32, Id>>,
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub(super) enum ValueShape {
    Scalar(Type),
    Record {
        id: Id,
        fields: BTreeMap<Id, ValueShape>,
    },
}

impl ValueShape {
    pub(super) fn for_type(graph: &Graph, ty: Type) -> Self {
        let Type::Record(id) = ty else {
            return Self::Scalar(ty);
        };
        let fields = graph
            .record_fields(id)
            .expect("public record was validated")
            .iter()
            .map(|&field| {
                let Node::RecordField { ty, .. } = graph.nodes[&field] else {
                    unreachable!("public record field was validated");
                };
                (field, Self::for_type(graph, ty))
            })
            .collect();
        Self::Record { id, fields }
    }

    pub(super) fn ty(&self) -> Type {
        match self {
            Self::Scalar(ty) => *ty,
            Self::Record { id, .. } => Type::Record(*id),
        }
    }

    pub(super) fn scalars(&self, name: &str) -> Vec<(String, Type)> {
        match self {
            Self::Scalar(ty) => vec![(name.to_owned(), *ty)],
            Self::Record { fields, .. } => fields
                .iter()
                .flat_map(|(&field, shape)| shape.scalars(&field_symbol(name, field)))
                .collect(),
        }
    }
}

pub(super) fn field_symbol(value: &str, field: Id) -> String {
    format!("{value}_{field}")
}
