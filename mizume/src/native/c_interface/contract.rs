//! Build a typed C boundary from a header before its implementation is available.
use super::{ImportSpec, ParameterBinding, Prototype, bind};
use crate::{
    kernel::{Outcome, failure, insert_node},
    model::{
        CBufferResult, CExportLayout, CLengthResult, CSignatureRef, Graph, Id, Literal, Node, Type,
    },
    refactor::{IdOrName, resolve_module},
};
use serde::{Deserialize, Serialize};

/// Generate a public SPG function that forwards the logical arguments to this C import.
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ImportWrapper {
    module: IdOrName,
    #[schemars(length(min = 1))]
    name: String,
    parameters: Vec<String>,
}

pub(crate) fn forward_import(graph: &mut Graph, import: Id, wrapper: ImportWrapper) -> Outcome<Id> {
    let module = resolve_module(graph, &wrapper.module)?;
    let Node::CImport {
        signature,
        result,
        borrow,
        ..
    } = &graph.nodes[&import]
    else {
        unreachable!("wrapper generation follows a successful C import binding");
    };
    if borrow.is_some() {
        return Err(failure(
            "resource_wrapper_requires_scope",
            import,
            "write a resource scope before forwarding a borrowed external handle",
        ));
    }
    if wrapper.parameters.len() != signature.params.len() {
        return Err(failure(
            "invalid_wrapper_parameters",
            import,
            format!(
                "give {} parameter names in logical argument order",
                signature.params.len()
            ),
        ));
    }
    let types: Vec<_> = signature
        .params
        .iter()
        .map(|parameter| parameter.graph_type())
        .collect();
    let returns = result.as_ref().map_or_else(
        || signature.returns.graph_type(),
        |result| Type::Record(result.record),
    );
    let mut params = Vec::with_capacity(types.len());
    let mut args = Vec::with_capacity(types.len());
    for (name, ty) in wrapper.parameters.into_iter().zip(types) {
        let binding = insert_node(graph, Node::Parameter { name, ty })?;
        params.push(binding);
        args.push(insert_node(graph, Node::Read { binding })?);
    }
    let body = insert_node(
        graph,
        Node::Block {
            statements: Vec::new(),
        },
    )?;
    let result = insert_node(
        graph,
        Node::UnsafeCCall {
            import,
            args,
            scope: None,
        },
    )?;
    let function = insert_node(
        graph,
        Node::Function {
            name: wrapper.name,
            params,
            body,
            returns,
            borrows_from: None,
            result,
        },
    )?;
    let Some(Node::Module {
        functions, exports, ..
    }) = graph.nodes.get_mut(&module)
    else {
        unreachable!("the module selector resolved before insertion");
    };
    functions.push(function);
    exports.push(function);
    Ok(function)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ContractSpec {
    pub(crate) symbol: String,
    arguments: Vec<ParameterBinding>,
    #[serde(default)]
    returned_lengths: Vec<LengthField>,
    on_negative_length: Option<Literal>,
}

#[derive(Deserialize, schemars::JsonSchema)]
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
            invalidates: None,
            wrapper: None,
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
            borrows_from: None,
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
