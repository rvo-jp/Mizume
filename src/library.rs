//! Explicit C entry points. Only scalar computation can cross this initial library boundary.
use crate::{
    check::{CheckMode, analyze},
    kernel::{Outcome, failure},
    lower,
    model::{Graph, Node},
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
    let mut seen = BTreeSet::new();
    let mut functions = BTreeSet::new();
    while let Some(id) = pending.pop() {
        if !seen.insert(id) {
            continue;
        }
        let node = &graph.nodes[&id];
        match node {
            Node::Function { .. } => {
                functions.insert(id);
            }
            Node::Call { function, .. } => pending.push(*function),
            Node::Hole { .. } => {
                return Err(failure(
                    "unfilled_hole",
                    id,
                    "fill the reachable hole before building the library",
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
                    "the C library boundary supports scalar computation; allocation and file effects require a host failure contract",
                ));
            }
        }
        node.children(|child, _| pending.push(child));
    }
    lower::functions(
        graph,
        functions.iter().map(|id| (id, &graph.nodes[id])),
        &mut module,
    );
    Ok(module)
}
