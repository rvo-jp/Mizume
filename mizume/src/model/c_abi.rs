//! Public C declarations represented by the semantic graph.
use super::{CSignatureRef, Graph, Id, Node};

pub(crate) const C_SYMBOL_PATTERN: &str = "^[A-Za-z_][A-Za-z0-9_]*$";

pub(crate) fn valid_symbol(symbol: &str) -> bool {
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
