//! Explicit C entry points. Only scalar computation can cross this initial library boundary.
use crate::{
    check::{CheckMode, analyze},
    kernel::{Outcome, failure},
    lower,
    model::{Graph, Id, Node, Substitution},
};
use std::{collections::BTreeSet, fmt::Write};

pub fn valid_symbol(symbol: &str) -> bool {
    let mut bytes = symbol.bytes();
    bytes
        .next()
        .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub fn llvm(graph: &Graph) -> Outcome<String> {
    let analysis = analyze(graph, CheckMode::Validate);
    if !analysis.diagnostics.is_empty() {
        return Err(analysis.diagnostics);
    }
    let mut module = String::new();
    let mut pending = Vec::new();
    for node in graph.nodes.values() {
        if let Node::CExport {
            symbol,
            function,
            arity,
        } = node
        {
            let params = (0..*arity)
                .map(|i| format!("i32 %p{i}"))
                .collect::<Vec<_>>()
                .join(", ");
            writeln!(module, "define i32 @{symbol}({params}) {{\nentry:\n  %r = call i32 @coctra.fn.{function}({params})\n  ret i32 %r\n}}").unwrap();
            pending.push(*function);
        }
    }
    if pending.is_empty() {
        return Err(failure(
            "missing_c_exports",
            None,
            "declare at least one c_export",
        ));
    }
    emit_scalar_functions(graph, pending, None, &mut module)?;
    Ok(module)
}

/// The graph has passed type and structure checks; only reachable scalar code is emitted.
pub(crate) fn emit_scalar_functions(
    graph: &Graph,
    mut pending: Vec<Id>,
    substitute: Option<Substitution>,
    module: &mut String,
) -> Outcome<()> {
    let mut seen = BTreeSet::new();
    let mut functions = BTreeSet::new();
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
                "@coctra.fn.{id} = internal alias {} ({types}), ptr @coctra.fn.{replacement}",
                lower::llvm_type(*returns)
            )
            .unwrap();
            pending.push(replacement);
            continue;
        }
        match node {
            Node::Function { .. } => {
                functions.insert(id);
            }
            Node::Call { function, .. } => pending.push(*function),
            Node::Hole { .. } => {
                return Err(failure(
                    "unfilled_hole",
                    id,
                    "fill the reachable hole before native generation",
                ));
            }
            Node::Parameter { .. }
            | Node::Block { .. }
            | Node::Let { .. }
            | Node::Set { .. }
            | Node::If { .. }
            | Node::While { .. }
            | Node::I32 { .. }
            | Node::Bool { .. }
            | Node::Read { .. }
            | Node::Binary { .. } => {}
            _ => {
                return Err(failure(
                    "unsupported_library_effect",
                    id,
                    "scalar computation is required here; allocation and file effects require a host failure contract",
                ));
            }
        }
        node.children(|child, _| pending.push(child));
    }
    lower::functions(
        graph,
        functions.iter().map(|id| (id, &graph.nodes[id])),
        module,
    );
    Ok(())
}
