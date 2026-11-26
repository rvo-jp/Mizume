//! Build a typed C boundary from a header before its implementation is available.
use super::{ImportSpec, ParameterBinding, Prototype, bind};
use crate::{
    kernel::{Outcome, failure, insert_node},
    model::{
        CBufferResult, CExportLayout, CLengthResult, CSignatureRef, Graph, Id, Literal, Node, Type,
    },
};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ContractSpec {
    pub(crate) symbol: String,
    arguments: Vec<ParameterBinding>,
    #[serde(default)]
    returned_lengths: Vec<LengthField>,
    on_negative_length: Option<Literal>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LengthField {
    parameter: usize,
    name: String,
}

#[derive(Serialize)]
pub(crate) struct DeclaredContract {
    symbol: String,
    pub(crate) export: Id,
    pub(crate) function: Id,
    result_hole: Id,
    parameters: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    result: Option<CBufferResult>,
}

pub(crate) fn declare(
    graph: &mut Graph,
    prototype: &Prototype,
    spec: ContractSpec,
) -> Outcome<DeclaredContract> {
    let c_return = prototype.result.scalar().ok_or_else(|| {
        failure(
            "invalid_c_contract",
            None,
            format!(
                "{} needs a supported scalar C return type",
                prototype.symbol
            ),
        )
    })?;
    let result = if spec.returned_lengths.is_empty() {
        None
    } else {
        let returned = insert_node(
            graph,
            Node::RecordField {
                name: "returned".into(),
                ty: c_return.graph_type(),
            },
        )?;
        let mut lengths = Vec::new();
        for LengthField { parameter, name } in spec.returned_lengths {
            let field = insert_node(
                graph,
                Node::RecordField {
                    name,
                    ty: Type::Size,
                },
            )?;
            lengths.push(CLengthResult { parameter, field });
        }
        let record = insert_node(
            graph,
            Node::RecordType {
                name: format!("{}_result", spec.symbol),
                fields: std::iter::once(returned)
                    .chain(lengths.iter().map(|length| length.field))
                    .collect(),
            },
        )?;
        Some(CBufferResult {
            record,
            returned,
            lengths,
        })
    };
    let Node::CImport {
        signature,
        layout: Some(layout),
        borrow,
        result,
        ..
    } = bind(
        graph,
        prototype,
        ImportSpec {
            symbol: spec.symbol.clone(),
            id: None,
            arguments: spec.arguments,
            archive: None,
            result,
            on_overflow: None,
            non_null_empty: Vec::new(),
        },
    )?
    else {
        unreachable!("header binding yields an explicit C layout");
    };
    let public = CSignatureRef::typed(&signature, result.as_ref());
    if borrow.is_some() {
        return Err(failure(
            "invalid_c_contract_layout",
            None,
            "public C contracts do not accept opaque resource pointers",
        ));
    }
    let layout = (spec.on_negative_length.is_some()
        || public.c_arguments(None, None).as_ref() != layout.arguments.as_slice())
    .then_some(CExportLayout {
        arguments: layout.arguments,
        on_negative_length: spec.on_negative_length,
    });
    let returns = public.graph_returns();
    let parameters = signature
        .params
        .iter()
        .enumerate()
        .map(|(index, &ty)| {
            insert_node(
                graph,
                Node::Parameter {
                    name: format!("argument_{index}"),
                    ty: ty.graph_type(),
                },
            )
        })
        .collect::<Outcome<Vec<_>>>()?;
    let body = insert_node(
        graph,
        Node::Block {
            statements: Vec::new(),
        },
    )?;
    let result_hole = insert_node(graph, Node::Hole { ty: returns })?;
    let function = insert_node(
        graph,
        Node::Function {
            name: spec.symbol.clone(),
            params: parameters.clone(),
            body,
            returns,
            result: result_hole,
        },
    )?;
    let export = insert_node(
        graph,
        Node::CExport {
            symbol: spec.symbol.clone(),
            function,
            arity: None,
            signature: Some(signature),
            result: result.clone(),
            layout,
        },
    )?;
    Ok(DeclaredContract {
        symbol: spec.symbol,
        export,
        function,
        result_hole,
        parameters,
        result,
    })
}
