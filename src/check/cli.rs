//! Validate the native entry declaration, including parsers that run before the entry.
use super::{Analysis, can_call, fold, signature_matches};
use crate::model::{BYTE_LIMIT, Graph, Id, Membership, Node, Type};
use std::collections::{BTreeMap, BTreeSet};

pub(super) fn check(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    id: Id,
    declaration: &Node,
    duplicate: bool,
    analysis: &mut Analysis,
) {
    let Node::CommandLine {
        entry,
        choice,
        parsers,
        help,
    } = declaration
    else {
        unreachable!("checked command-line role");
    };
    let Some(Node::Function { params, .. }) = graph.nodes.get(entry) else {
        analysis.error(
            "invalid_command_line",
            id,
            "declare a command line for the selected entry",
        );
        return;
    };
    let valid_choice = choice.as_ref().is_none_or(|choice| {
        params.contains(&choice.parameter)
            && matches!(
                graph.nodes.get(&choice.parameter),
                Some(Node::Parameter { ty: Type::Bool, .. })
            )
            && choice.option.strip_prefix("--").is_some_and(valid_label)
            && !matches!(choice.option.as_str(), "--help" | "--")
            && valid_label(&choice.when_false)
            && valid_label(&choice.when_true)
            && choice.when_false != choice.when_true
    });
    if duplicate
        || graph.entry != Some(*entry)
        || !valid_choice
        || help.is_empty()
        || help.contains('\0')
        || help.len() > BYTE_LIMIT
    {
        analysis.error("invalid_command_line", id,
            "declare one command line for the entry with help text and distinct labels for any Boolean selector");
    }
    let mut selected: BTreeSet<_> = choice.iter().map(|choice| choice.parameter).collect();
    let module = memberships.get(entry).map(|member| member.module);
    for parser in parsers {
        let parameter_type = graph
            .nodes
            .get(&parser.parameter)
            .and_then(|node| match node {
                Node::Parameter { ty, .. } if params.contains(&parser.parameter) => Some(*ty),
                _ => None,
            });
        let valid = parameter_type.is_some_and(|ty| {
            let Some(Node::Function {
                returns: Type::Sum(sum),
                ..
            }) = graph.nodes.get(&parser.function)
            else {
                return false;
            };
            signature_matches(
                graph,
                parser.function,
                Type::Sum(*sum),
                [Type::ByteView].into_iter(),
            ) && graph.sum_payload(*sum, parser.success) == Some(Some(ty))
                && can_call(memberships, module, parser.function)
        });
        if !selected.insert(parser.parameter) || !valid {
            analysis.error(
                "invalid_argument_parser",
                parser.parameter,
                "choose one visible byte_view parser per positional parameter and a success variant carrying its exact type",
            );
        } else if let Some(witness) = fold::unsupported(graph, parser.function) {
            analysis.error(
                "invalid_argument_parser",
                witness,
                "an argument parser must terminate and compute without external effects",
            );
        }
    }
}

fn valid_label(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
}
