//! Construct several independent reductions over one observed sequence of file bytes.
use crate::{
    check::{signature_matches, validate},
    kernel::{Outcome, failure, insert_node},
    model::{FieldValue, Graph, Id, Literal, Node, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct FileReductions {
    function: Id,
    reducers: Vec<Reducer>,
    #[schemars(range(min = 1, max = crate::model::BYTE_LIMIT))]
    max_buffer_bytes: u32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Reducer {
    field: Id,
    update: Id,
    initial: Literal,
}

#[derive(Serialize)]
pub(crate) struct ImplementedFileReductions {
    function: Id,
    fold: Id,
    fields: usize,
}

impl FileReductions {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ImplementedFileReductions> {
        let Self {
            function,
            reducers,
            max_buffer_bytes,
        } = self;
        validate(graph)?;
        let Some(Node::Function {
            params,
            returns: Type::Record(record),
            body,
            result,
            ..
        }) = graph.nodes.get(&function)
        else {
            return Err(invalid_target(function));
        };
        let ([path], Some(Node::Block { statements }), Some(Node::Hole { ty })) = (
            params.as_slice(),
            graph.nodes.get(body),
            graph.nodes.get(result),
        ) else {
            return Err(invalid_target(function));
        };
        let (path, record, result) = (*path, *record, *result);
        if !statements.is_empty()
            || *ty != Type::Record(record)
            || !matches!(graph.nodes[&path], Node::Parameter { ty: Type::Path, .. })
        {
            return Err(invalid_target(function));
        }
        let fields = graph
            .record_fields(record)
            .expect("validated return record");
        let mut by_field = BTreeMap::new();
        for Reducer {
            field,
            update,
            initial,
        } in reducers
        {
            let Some(Node::RecordField { ty, .. }) = graph.nodes.get(&field) else {
                return Err(invalid_field(field));
            };
            if !fields.contains(&field) || by_field.insert(field, (update, initial)).is_some() {
                return Err(invalid_field(field));
            }
            if initial.ty() != *ty
                || !signature_matches(graph, update, *ty, [*ty, Type::I32].into_iter())
            {
                return Err(failure(
                    "invalid_file_reducer_type",
                    field,
                    "use the field's initial type and an update of type (field, i32) -> field",
                ));
            }
        }
        if let Some(&missing) = fields.iter().find(|field| !by_field.contains_key(field)) {
            return Err(failure(
                "missing_file_reducer",
                missing,
                "provide a reducer for this return field",
            ));
        }
        let mut trial = graph.clone();
        let path = insert_node(&mut trial, Node::Read { binding: path })?;
        let state = insert_node(
            &mut trial,
            Node::Parameter {
                name: "state".into(),
                ty: Type::Record(record),
            },
        )?;
        let byte = insert_node(
            &mut trial,
            Node::Parameter {
                name: "byte".into(),
                ty: Type::I32,
            },
        )?;
        let mut initial_fields = Vec::new();
        let mut update_fields = Vec::new();
        for &field in fields {
            let (step, initial) = by_field[&field];
            initial_fields.push(FieldValue {
                field,
                value: insert_node(&mut trial, initial.node())?,
            });
            let state_value = insert_node(&mut trial, Node::Read { binding: state })?;
            let previous = insert_node(
                &mut trial,
                Node::RecordGet {
                    value: state_value,
                    field,
                },
            )?;
            let byte_value = insert_node(&mut trial, Node::Read { binding: byte })?;
            let value = insert_node(
                &mut trial,
                Node::Call {
                    function: step,
                    args: vec![previous, byte_value],
                },
            )?;
            update_fields.push(FieldValue { field, value });
        }
        let initial = insert_node(
            &mut trial,
            Node::RecordValue {
                record,
                fields: initial_fields,
            },
        )?;
        let update = insert_node(
            &mut trial,
            Node::RecordValue {
                record,
                fields: update_fields,
            },
        )?;
        let field_count = fields.len();
        trial.nodes.insert(
            result,
            Node::FoldFile {
                path,
                initial,
                state,
                byte,
                update,
                max_buffer_bytes,
            },
        );
        validate(&trial)?;
        *graph = trial;
        Ok(ImplementedFileReductions {
            function,
            fold: result,
            fields: field_count,
        })
    }
}

fn invalid_target(function: Id) -> Vec<crate::diagnostic::Diagnostic> {
    failure(
        "invalid_file_reduction_target",
        function,
        "select a function from one path to a scalar record with an empty body and a return Hole",
    )
}

fn invalid_field(field: Id) -> Vec<crate::diagnostic::Diagnostic> {
    failure(
        "invalid_file_reducer_field",
        field,
        "select each declared return field once",
    )
}
