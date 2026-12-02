//! Explicit C entry points for native targets.
use crate::{
    check::{CheckedGraph, external_link_required},
    kernel::{Outcome, failure},
    lower,
    model::{
        C_VOID_RESOURCE_TAG, CAbiType, CArgument, CLengthEncoding, CSignatureRef, Graph, Id, Node,
        Substitution, c_resource_pointer,
    },
    native::sha256,
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
};

pub(crate) const C_SYMBOL_PATTERN: &str = "^[A-Za-z_][A-Za-z0-9_]*$";

pub fn valid_symbol(symbol: &str) -> bool {
    let mut bytes = symbol.bytes();
    bytes
        .next()
        .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub(crate) fn exports(graph: &Graph) -> impl Iterator<Item = (Id, &str, Id, CSignatureRef<'_>)> {
    graph.nodes.iter().filter_map(|(&id, node)| {
        let (symbol, function, signature) = c_export(node)?;
        Some((id, symbol, function, signature))
    })
}

pub(crate) fn c_export(node: &Node) -> Option<(&str, Id, CSignatureRef<'_>)> {
    let Node::CExport {
        symbol,
        function,
        arity,
        signature,
        result,
        layout,
    } = node
    else {
        return None;
    };
    Some((
        symbol,
        *function,
        CSignatureRef::declared(*arity, signature.as_ref(), result.as_ref(), layout.as_ref())?,
    ))
}

enum CDeclaration<'a> {
    Function {
        signature: CSignatureRef<'a>,
        resource_tag: Option<&'a str>,
        arguments: Cow<'a, [CArgument]>,
    },
    Acquire(&'a str, &'a [CAbiType], Option<(usize, &'a str)>),
    Release(&'a str, Option<CAbiType>),
}

pub(crate) fn c_header(graph: &Graph, imports: bool) -> Outcome<String> {
    render_c_header(graph, imports, None)
}

pub(crate) fn selected_c_header(
    graph: &Graph,
    imports: bool,
    ids: impl IntoIterator<Item = Id>,
) -> Outcome<String> {
    let mut selected: BTreeSet<_> = ids.into_iter().collect();
    if imports {
        let resources: Vec<_> = selected
            .iter()
            .filter_map(|id| match graph.nodes[id] {
                Node::CImport {
                    borrow: Some(borrow),
                    ..
                } => Some(borrow.resource),
                _ => None,
            })
            .collect();
        selected.extend(resources);
    }
    render_c_header(graph, imports, Some(&selected))
}

fn render_c_header(
    graph: &Graph,
    imports: bool,
    selected: Option<&BTreeSet<Id>>,
) -> Outcome<String> {
    // A validated snapshot may still have holes or lack its native archives.
    let mut declarations = BTreeMap::new();
    let mut tags = BTreeSet::new();
    if imports {
        for (&id, node) in &graph.nodes {
            if selected.is_some_and(|selected| !selected.contains(&id)) {
                continue;
            }
            match node {
                Node::CImport {
                    symbol,
                    signature,
                    result,
                    borrow,
                    layout,
                    ..
                } => {
                    let resource_tag = borrow.map(|borrow| {
                        let Node::CResource { c_tag, .. } = &graph.nodes[&borrow.resource] else {
                            unreachable!("native borrow was validated");
                        };
                        c_tag.as_str()
                    });
                    let signature = CSignatureRef::typed(signature, result.as_ref());
                    declarations.insert(
                        symbol.as_str(),
                        CDeclaration::Function {
                            signature,
                            resource_tag,
                            arguments: signature.c_arguments(
                                *borrow,
                                layout.as_ref().map(|layout| layout.arguments.as_slice()),
                            ),
                        },
                    );
                }
                Node::CResource {
                    c_tag,
                    acquire,
                    acquire_params,
                    acquire_borrow,
                    release,
                    release_returns,
                    release_retry,
                    ..
                } => {
                    if c_tag != C_VOID_RESOURCE_TAG {
                        tags.insert(c_tag);
                    }
                    let parent = acquire_borrow.map(|borrow| {
                        let Node::CResource {
                            c_tag: parent_tag, ..
                        } = &graph.nodes[&borrow.resource]
                        else {
                            unreachable!("native acquisition borrow was validated");
                        };
                        if parent_tag != C_VOID_RESOURCE_TAG {
                            tags.insert(parent_tag);
                        }
                        (borrow.acquisition_position(), parent_tag.as_str())
                    });
                    declarations.insert(
                        acquire.as_str(),
                        CDeclaration::Acquire(c_tag, acquire_params, parent),
                    );
                    declarations.insert(
                        release.as_str(),
                        CDeclaration::Release(c_tag, *release_returns),
                    );
                    if let Some(retry) = release_retry {
                        declarations.insert(
                            &retry.fallback,
                            CDeclaration::Release(c_tag, retry.fallback_returns),
                        );
                    }
                }
                _ => {}
            }
        }
    } else {
        let public =
            exports(graph).filter(|(id, ..)| selected.is_none_or(|selected| selected.contains(id)));
        declarations.extend(public.map(|(_, symbol, _, signature)| {
            (
                symbol,
                CDeclaration::Function {
                    signature,
                    resource_tag: None,
                    arguments: signature.public_arguments(),
                },
            )
        }));
    }
    if declarations.is_empty() {
        return Err(if imports {
            failure("missing_c_imports", None, "declare at least one c_import")
        } else {
            failure("missing_c_exports", None, "declare at least one c_export")
        });
    }

    let mut header = String::from(concat!(
        "/* Generated from Mizume C declarations. */\n",
        "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n\n",
        "#ifdef __cplusplus\nstatic_assert(sizeof(size_t) == 8, \"Mizume requires 64-bit size_t\");\n",
        "extern \"C\" {\n#else\n_Static_assert(sizeof(size_t) == 8, \"Mizume requires 64-bit size_t\");\n#endif\n\n",
    ));
    for tag in tags {
        writeln!(header, "struct {tag};").unwrap();
    }
    for (symbol, declaration) in declarations {
        let (returns, params) = match declaration {
            CDeclaration::Function {
                signature,
                resource_tag,
                arguments,
            } => (
                signature.returns().c_spelling().to_owned(),
                c_parameters(
                    |parameter| {
                        signature
                            .params()
                            .nth(parameter)
                            .expect("validated C argument")
                    },
                    |parameter| signature.passes_length_by_reference(parameter),
                    resource_tag,
                    &arguments,
                ),
            ),
            CDeclaration::Acquire(tag, params, parent) => {
                let arguments =
                    CArgument::natural(params.iter().copied(), parent.map(|(index, _)| index));
                (
                    c_resource_pointer(tag).into_owned(),
                    c_parameters(
                        |parameter| params[parameter],
                        |_| false,
                        parent.map(|(_, tag)| tag),
                        &arguments,
                    ),
                )
            }
            CDeclaration::Release(tag, output) => (
                output.map_or("void", CAbiType::c_spelling).to_owned(),
                c_resource_pointer(tag).into_owned(),
            ),
        };
        writeln!(header, "#ifdef {symbol}\n#error \"Mizume C symbol {symbol} conflicts with a macro\"\n#endif\n{returns} {symbol}({params});").unwrap();
    }
    header.push_str("\n#ifdef __cplusplus\n}\n#endif\n");
    Ok(header)
}

fn c_parameters(
    parameter_type: impl Fn(usize) -> CAbiType,
    length_by_reference: impl Fn(usize) -> bool,
    resource_tag: Option<&str>,
    arguments: &[CArgument],
) -> String {
    let params: Vec<_> = arguments
        .iter()
        .map(|argument| match *argument {
            CArgument::Value { parameter } | CArgument::Address { parameter } => {
                parameter_type(parameter).c_spelling().to_owned()
            }
            CArgument::Length {
                parameter,
                encoding,
            } => {
                let spelling = match encoding {
                    CLengthEncoding::I32 => "int32_t",
                    CLengthEncoding::Size if length_by_reference(parameter) => "size_t *",
                    CLengthEncoding::Size => "size_t",
                };
                spelling.to_owned()
            }
            CArgument::Resource => {
                c_resource_pointer(resource_tag.expect("validated resource argument")).into_owned()
            }
        })
        .collect();
    if params.is_empty() {
        "void".into()
    } else {
        params.join(", ")
    }
}

pub(crate) fn llvm(
    checked: &CheckedGraph<'_>,
    relocatable: bool,
) -> Outcome<(String, BTreeSet<Id>, bool)> {
    let graph = checked.graph();
    let boundaries: Vec<_> = exports(graph).collect();
    if boundaries.is_empty() {
        return Err(failure(
            "missing_c_exports",
            None,
            "declare at least one c_export",
        ));
    }
    let mut module = String::new();
    let pending = boundaries
        .iter()
        .map(|&(_, _, function, _)| function)
        .collect();
    let (imports, compares_views) =
        emit_library_functions(graph, pending, None, &mut module, None, relocatable, true)?;
    for (_, symbol, function, signature) in boundaries {
        emit_c_export(graph, &mut module, symbol, function, signature);
    }
    Ok((module, imports, compares_views))
}

fn emit_c_export(
    graph: &Graph,
    module: &mut String,
    symbol: &str,
    function: Id,
    signature: CSignatureRef<'_>,
) {
    let ty = lower::llvm_type(signature.returns().graph_type());
    let graph_ty = lower::llvm_type(signature.graph_returns());
    let mut signed_lengths = Vec::new();
    let params: Vec<_> = signature
        .public_arguments()
        .iter()
        .map(|&argument| match argument {
            CArgument::Value { parameter } => {
                let param = signature
                    .params()
                    .nth(parameter)
                    .expect("validated C parameter");
                format!("{} %p{parameter}", lower::llvm_type(param.graph_type()))
            }
            CArgument::Address { parameter } => format!("ptr %p{parameter}"),
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::I32,
            } => {
                signed_lengths.push(parameter);
                format!("i32 %narrow{parameter}")
            }
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::Size,
            } => {
                if signature.passes_length_by_reference(parameter) {
                    format!("ptr %count{parameter}")
                } else {
                    format!("i64 %len{parameter}")
                }
            }
            CArgument::Resource => unreachable!("C exports do not accept opaque resources"),
        })
        .collect();
    writeln!(
        module,
        "define {ty} @{symbol}({}) {{\nentry:",
        params.join(", ")
    )
    .unwrap();
    if let Some(fallback) = signature.on_negative_length() {
        let mut negative = None;
        for &i in &signed_lengths {
            writeln!(module, "  %negative{i} = icmp slt i32 %narrow{i}, 0").unwrap();
            negative = Some(if let Some(previous) = negative {
                writeln!(module, "  %invalid{i} = or i1 {previous}, %negative{i}").unwrap();
                format!("%invalid{i}")
            } else {
                format!("%negative{i}")
            });
        }
        let negative = negative.expect("validated signed lengths for the error result");
        let fallback = lower::scalar_literal(graph, fallback);
        writeln!(module, "  br i1 {negative}, label %invalid_length, label %invoke\ninvalid_length:\n  ret {ty} {fallback}\ninvoke:").unwrap();
    }
    let mut args = Vec::new();
    for (i, (param, counted)) in signature.abi_parameters().enumerate() {
        if param.graph_type().is_borrowed_bytes() {
            if counted {
                writeln!(module, "  %len{i} = load i64, ptr %count{i}").unwrap();
            } else if signed_lengths.contains(&i) {
                writeln!(module, "  %len{i} = zext i32 %narrow{i} to i64").unwrap();
            }
            writeln!(module, "  %ptr{i} = insertvalue {{ ptr, i64 }} poison, ptr %p{i}, 0\n  %view{i} = insertvalue {{ ptr, i64 }} %ptr{i}, i64 %len{i}, 1").unwrap();
            args.push(format!("{{ ptr, i64 }} %view{i}"));
        } else {
            args.push(format!("{} %p{i}", lower::llvm_type(param.graph_type())));
        }
    }
    writeln!(
        module,
        "  %r = call {graph_ty} @mizume.fn.{function}({})",
        args.join(", ")
    )
    .unwrap();
    if let Some(result) = signature.result() {
        let fields = graph
            .record_fields(result.record)
            .expect("validated C result record");
        let position = |field| {
            fields
                .iter()
                .position(|&id| id == field)
                .expect("validated C result field")
        };
        for length in &result.lengths {
            let argument = length.parameter;
            let index = position(length.field);
            writeln!(module,
                "  %result_len{argument} = extractvalue {graph_ty} %r, {index}\n  store i64 %result_len{argument}, ptr %count{argument}"
            ).unwrap();
        }
        writeln!(
            module,
            "  %status = extractvalue {graph_ty} %r, {}\n  ret {ty} %status\n}}",
            position(result.returned)
        )
        .unwrap();
    } else {
        writeln!(module, "  ret {ty} %r\n}}").unwrap();
    }
}

/// Compare a function's transitive code and type dependencies. Keep the
/// original function in the slice at a substituted call because linking
/// still uses the original signature.
pub(crate) fn same_function_slice(
    previous: &Graph,
    current: &Graph,
    function: Id,
    substitute: Option<Substitution>,
) -> bool {
    same_function_dependencies(previous, current, function, substitute, |_| false)
}

pub(crate) fn same_function_dependencies(
    previous: &Graph,
    current: &Graph,
    function: Id,
    substitute: Option<Substitution>,
    mut equivalent_dependency: impl FnMut(Id) -> bool,
) -> bool {
    let mut pending = vec![function];
    let mut seen = BTreeSet::new();
    while let Some(id) = pending.pop() {
        if !seen.insert(id) || (id != function && equivalent_dependency(id)) {
            continue;
        }
        let Some(node) = previous.nodes.get(&id) else {
            return false;
        };
        if current.nodes.get(&id) != Some(node) {
            return false;
        }
        if let Some(alias) = substitute.filter(|alias| id == alias.function) {
            pending.push(alias.replacement);
        }
        node.dependencies(|dependency| pending.push(dependency));
    }
    true
}

/// The graph has passed type and structure checks; only reachable library expressions and statements are emitted.
pub(crate) fn emit_library_functions(
    graph: &Graph,
    mut pending: Vec<Id>,
    substitute: Option<Substitution>,
    module: &mut String,
    probes: Option<&BTreeMap<Id, u64>>,
    relocatable: bool,
    c_artifact: bool,
) -> Outcome<(BTreeSet<Id>, bool)> {
    let mut seen = BTreeSet::new();
    let mut imports = BTreeSet::new();
    while let Some(id) = pending.pop() {
        if !seen.insert(id) {
            continue;
        }
        let node = &graph.nodes[&id];
        if let Some(Substitution {
            function,
            replacement,
        }) = substitute
            && function == id
            && let Node::Function {
                params, returns, ..
            } = node
        {
            let types = params
                .iter()
                .map(|p| {
                    let Node::Parameter { ty, .. } = graph.nodes[p] else {
                        unreachable!("validated parameter")
                    };
                    lower::llvm_type(ty)
                })
                .collect::<Vec<_>>()
                .join(", ");
            writeln!(
                module,
                "@mizume.fn.{id} = internal alias {} ({types}), ptr @mizume.fn.{replacement}",
                lower::llvm_type(*returns)
            )
            .unwrap();
            pending.push(replacement);
            continue;
        }
        match node {
            Node::Call { function, .. } => pending.push(*function),
            Node::UnsafeCCall { import, .. }
            | Node::WithCResource {
                resource: import, ..
            } => {
                if !relocatable && graph.native_archive(*import).is_none() {
                    return Err(vec![external_link_required(id)]);
                }
                imports.insert(*import);
            }
            Node::Hole { .. } => {
                return Err(failure(
                    "unfilled_hole",
                    id,
                    "fill the reachable hole before native generation",
                ));
            }
            Node::Function { .. }
            | Node::Parameter { .. }
            | Node::Block { .. }
            | Node::Let { .. }
            | Node::Set { .. }
            | Node::Discard { .. }
            | Node::If { .. }
            | Node::IfValue { .. }
            | Node::IntegerDivision { .. }
            | Node::While { .. }
            | Node::Array { inline: true, .. }
            | Node::StoreElement {
                status: Some(_), ..
            }
            | Node::LoadElement {
                otherwise: Some(_), ..
            }
            | Node::ArrayLen { .. }
            | Node::ForRange { .. }
            | Node::I32 { .. }
            | Node::I64 { .. }
            | Node::F64 { .. }
            | Node::I32Table { .. }
            | Node::Choose { .. }
            | Node::ChoiceIs { .. }
            | Node::ChoiceCode { .. }
            | Node::ChoiceFromCode { .. }
            | Node::Size { .. }
            | Node::SizeLowI32 { .. }
            | Node::SizeFromU32 { .. }
            | Node::I64FromBits { .. }
            | Node::ByteViewLiteral { .. }
            | Node::ViewLen { .. }
            | Node::ViewSlice { .. }
            | Node::ViewByte { .. }
            | Node::ViewU32Le { .. }
            | Node::ViewWord { .. }
            | Node::ViewFind { .. }
            | Node::ViewFindWhere { .. }
            | Node::ViewTrimWhere { .. }
            | Node::FoldView { .. }
            | Node::ViewEqual { .. }
            | Node::ViewCompare { .. }
            | Node::ViewWriteByte { .. }
            | Node::ViewCopy { .. }
            | Node::SumValue { .. }
            | Node::MatchSum { .. }
            | Node::RecordValue { .. }
            | Node::RecordUpdate { .. }
            | Node::RecordGet { .. }
            | Node::Bool { .. }
            | Node::Read { .. }
            | Node::Binary { .. } => {}
            _ => {
                return Err(failure(
                    "unsupported_library_effect",
                    id,
                    "allocation and file effects require a host failure contract",
                ));
            }
        }
        node.children(|child, _| pending.push(child));
    }
    lower::declare_imports(graph, imports.iter().copied(), module);
    let emitted = seen
        .iter()
        .filter(|&&id| substitute.is_none_or(|alias| id != alias.function))
        .map(|id| (id, &graph.nodes[id]));
    // Direct observations and substitutions must use the portable emission.
    let sha256 = if c_artifact && substitute.is_none() && probes.is_none() {
        sha256::Plan::for_library(graph, emitted.clone())
    } else {
        None
    };
    let compares_views = lower::functions(
        graph,
        emitted,
        graph.nodes.iter(),
        module,
        probes,
        lower::FunctionLowering {
            sha256: sha256.as_ref(),
            ..Default::default()
        },
    );
    Ok((imports, compares_views))
}
