//! Construct an ordered file fold around selected per-byte updates.
use crate::{
    check::{
        byte_report::{Readout, Report},
        file_report::REJECTED,
        signature_matches, validate, value_seed_compatible,
    },
    effects::EffectIndex,
    kernel::{Outcome, failure, insert_node},
    model::{FieldValue, FileReportOutput, Graph, Id, Literal, Node, ReturnValue, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct FileFold {
    function: Id,
    update: Id,
    initial: Initial,
    #[schemars(range(min = 1, max = crate::model::BYTE_LIMIT))]
    max_buffer_bytes: u32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum Initial {
    Value(ReturnValue),
    Function { function: Id },
}

impl Initial {
    fn matches(&self, graph: &Graph, state: Type, effects: &EffectIndex) -> bool {
        match self {
            Self::Value(initial) => initial.ty() == state && value_seed_compatible(graph, initial),
            Self::Function { function } => {
                signature_matches(graph, *function, state, std::iter::empty())
                    && effects.is_pure(*function)
            }
        }
    }

    fn expression(self, graph: &mut Graph) -> Outcome<Node> {
        Ok(match self {
            Self::Value(value) => value_expression(graph, value)?,
            Self::Function { function } => Node::Call {
                function,
                args: vec![],
            },
        })
    }
}

fn value_expression(graph: &mut Graph, value: ReturnValue) -> Outcome<Node> {
    Ok(match value {
        ReturnValue::Scalar(literal) => literal.node(),
        ReturnValue::Sum(value) => {
            let payload = value
                .payload
                .map(|payload| {
                    let expression = value_expression(graph, *payload)?;
                    insert_node(graph, expression)
                })
                .transpose()?;
            Node::SumValue {
                sum: value.sum,
                variant: value.variant,
                payload,
            }
        }
        ReturnValue::Record { record, fields } => {
            let fields = fields
                .into_iter()
                .map(|(field, value)| {
                    let node = value_expression(graph, value)?;
                    let value = insert_node(graph, node)?;
                    Ok(FieldValue { field, value })
                })
                .collect::<Outcome<_>>()?;
            Node::RecordValue { record, fields }
        }
    })
}

#[derive(Clone, Copy)]
struct Target {
    path: Id,
    result: Id,
    state: Type,
}

impl Target {
    fn at(graph: &Graph, function: Id) -> Option<Self> {
        let Node::Function {
            params,
            returns: state,
            body,
            result,
            ..
        } = graph.nodes.get(&function)?
        else {
            return None;
        };
        let &[path] = params.as_slice() else {
            return None;
        };
        if !(state.is_native_scalar() || matches!(state, Type::Record(_)))
            || !signature_matches(graph, function, *state, [Type::Path].into_iter())
            || !matches!(graph.nodes.get(body)?, Node::Block { statements } if statements.is_empty())
            || !matches!(graph.nodes.get(result)?, Node::Hole { ty } if ty == state)
        {
            return None;
        }
        Some(Self {
            path,
            result: *result,
            state: *state,
        })
    }

    fn bindings(self, graph: &mut Graph) -> Outcome<Bindings> {
        let path = insert_node(graph, Node::Read { binding: self.path })?;
        Bindings::new(graph, path, self.state)
    }

    fn fields(self, graph: &Graph) -> usize {
        match self.state {
            Type::Record(record) => graph.record_fields(record).expect("validated record").len(),
            _ => 1,
        }
    }
}

struct Bindings {
    path: Id,
    state: Id,
    byte: Id,
}

impl Bindings {
    fn new(graph: &mut Graph, path: Id, ty: Type) -> Outcome<Self> {
        let state = insert_node(
            graph,
            Node::Parameter {
                name: "state".into(),
                ty,
            },
        )?;
        let byte = insert_node(
            graph,
            Node::Parameter {
                name: "byte".into(),
                ty: Type::I32,
            },
        )?;
        Ok(Self { path, state, byte })
    }

    fn invoke(&self, graph: &mut Graph, function: Id) -> Outcome<Id> {
        let args = [self.state, self.byte]
            .into_iter()
            .map(|binding| insert_node(graph, Node::Read { binding }))
            .collect::<Outcome<_>>()?;
        insert_node(graph, Node::Call { function, args })
    }

    fn finish(self, initial: Id, update: Id, max_buffer_bytes: u32) -> Node {
        Node::FoldFile {
            path: self.path,
            stdin_max_bytes: None,
            state: self.state,
            byte: Some(self.byte),
            line: None,
            block: None,
            initial,
            update,
            max_buffer_bytes,
            status: None,
            until: None,
            output: None,
        }
    }
}

impl FileFold {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ImplementedFold> {
        let Self {
            function,
            update,
            initial,
            max_buffer_bytes,
        } = self;
        validate(graph)?;
        let Some(target) = Target::at(graph, function) else {
            return Err(failure(
                "invalid_file_fold_target",
                function,
                "select a function from one path to a value state with an empty body and a return Hole",
            ));
        };
        let effects = EffectIndex::of(graph, false);
        if !initial.matches(graph, target.state, effects) {
            return Err(failure(
                "invalid_file_fold_initial",
                target.result,
                "give a complete initial value or a pure zero-argument function returning the traversal state",
            ));
        }
        if !signature_matches(
            graph,
            update,
            target.state,
            [target.state, Type::I32].into_iter(),
        ) || !effects.is_pure(update)
        {
            return Err(failure(
                "invalid_file_fold_update",
                update,
                "select a complete pure function from state and one i32 octet to the same state",
            ));
        }
        let mut trial = graph.clone();
        let initial = initial.expression(&mut trial)?;
        let initial = insert_node(&mut trial, initial)?;
        let bindings = target.bindings(&mut trial)?;
        let update = bindings.invoke(&mut trial, update)?;
        publish(
            graph,
            trial,
            function,
            target,
            bindings.finish(initial, update, max_buffer_bytes),
        )
    }
}

pub(super) fn stream_report(
    graph: &mut Graph,
    path: Id,
    source: Id,
    max_buffer_bytes: u32,
) -> Outcome<Node> {
    let Some((report, initializer)) = Report::from_view(graph, source)
        .and_then(|report| report.shared_initializer(graph).map(|init| (report, init)))
    else {
        return Err(failure(
            "invalid_file_report",
            source,
            "select an ordered byte report that calls a shared pure initializer",
        ));
    };
    let initial = insert_node(
        graph,
        Node::Call {
            function: initializer,
            args: vec![],
        },
    )?;
    let bindings = Bindings::new(graph, path, report.state)?;
    let update = bindings.invoke(graph, report.step)?;
    let fold = bindings.finish(initial, update, max_buffer_bytes);
    Ok(match report.readout {
        Readout::State => fold,
        Readout::Field(field) => Node::RecordGet {
            value: insert_node(graph, fold)?,
            field,
        },
        Readout::Finalizer(function) => Node::Call {
            function,
            args: vec![insert_node(graph, fold)?],
        },
    })
}

pub(super) fn install_report_output(
    graph: &mut Graph,
    wrapper: Id,
    source: Id,
    capacity: u32,
    layout: &FileReportOutput,
) -> Outcome<()> {
    let Node::Function {
        ref params,
        body,
        result,
        ..
    } = graph.nodes[&wrapper]
    else {
        unreachable!("the pending report entry was validated");
    };
    let &[input, destination] = params.as_slice() else {
        unreachable!("a report entry takes two paths");
    };
    let Node::Function { returns: ty, .. } = graph.nodes[&source] else {
        unreachable!("the report source was validated");
    };
    let path = insert_node(graph, Node::Read { binding: input })?;
    let read = stream_report(graph, path, source, capacity)?;
    let value = insert_node(graph, read)?;
    let report = insert_node(
        graph,
        Node::Let {
            name: "report".into(),
            ty,
            value,
        },
    )?;
    let rejected = insert_node(graph, Node::I32 { value: REJECTED })?;
    let status = insert_node(
        graph,
        Node::Let {
            name: "status".into(),
            ty: Type::I32,
            value: rejected,
        },
    )?;
    let condition = read_report_field(graph, report, layout.accept)?;
    let buffer = insert_node(
        graph,
        Node::ByteBuffer {
            name: "output".into(),
            source: None,
            expected_contents: None,
            range: None,
            relative: None,
        },
    )?;
    let mut output = vec![buffer];
    for &field in &layout.fields {
        let value = read_report_field(graph, report, field)?;
        output.push(insert_node(graph, Node::AppendI32 { buffer, value })?);
        let newline = insert_node(graph, Node::I32 { value: 10 })?;
        output.push(insert_node(
            graph,
            Node::AppendByte {
                buffer,
                value: newline,
            },
        )?);
    }
    let path = insert_node(
        graph,
        Node::Read {
            binding: destination,
        },
    )?;
    output.push(insert_node(
        graph,
        Node::SaveBytes {
            buffer,
            path,
            protect_inputs: Vec::new(),
            regular_destination: false,
        },
    )?);
    let ok = insert_node(graph, Node::I32 { value: 0 })?;
    output.push(insert_node(
        graph,
        Node::Set {
            binding: status,
            value: ok,
        },
    )?);
    let then_block = insert_node(graph, Node::Block { statements: output })?;
    let else_block = insert_node(graph, Node::Block { statements: vec![] })?;
    let branch = insert_node(
        graph,
        Node::If {
            condition,
            then_block,
            else_block,
        },
    )?;
    graph.nodes.insert(
        body,
        Node::Block {
            statements: vec![report, status, branch],
        },
    );
    graph.nodes.insert(result, Node::Read { binding: status });
    Ok(())
}

fn read_report_field(graph: &mut Graph, report: Id, field: Id) -> Outcome<Id> {
    let value = insert_node(graph, Node::Read { binding: report })?;
    insert_node(graph, Node::RecordGet { value, field })
}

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
pub(crate) struct ImplementedFold {
    function: Id,
    fold: Id,
    fields: usize,
}

impl FileReductions {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ImplementedFold> {
        let Self {
            function,
            reducers,
            max_buffer_bytes,
        } = self;
        validate(graph)?;
        let Some(
            target @ Target {
                state: Type::Record(record),
                ..
            },
        ) = Target::at(graph, function)
        else {
            return Err(invalid_target(function));
        };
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
        let bindings = target.bindings(&mut trial)?;
        let Bindings { state, byte, .. } = bindings;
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
        publish(
            graph,
            trial,
            function,
            target,
            bindings.finish(initial, update, max_buffer_bytes),
        )
    }
}

fn publish(
    graph: &mut Graph,
    mut trial: Graph,
    function: Id,
    target: Target,
    fold: Node,
) -> Outcome<ImplementedFold> {
    trial.nodes.insert(target.result, fold);
    validate(&trial)?;
    let fields = target.fields(&trial);
    *graph = trial;
    Ok(ImplementedFold {
        function,
        fold: target.result,
        fields,
    })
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
