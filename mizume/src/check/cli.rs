//! Validate the native entry declaration, including parsers that run before the entry.
use super::{Analysis, can_call, check_display_name, fold, signature_matches};
use crate::model::{BYTE_LIMIT, CliChoice, Graph, Id, Membership, Node, Type};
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
        output,
        choice,
        parsers,
        positionals,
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
        params.contains(&choice.parameter())
            && choice.option().strip_prefix("--").is_some_and(valid_label)
            && choice.option() != "--help"
            && selector_matches(graph, choice)
    });
    if duplicate
        || graph.entry != Some(*entry)
        || !valid_choice
        || help.is_empty()
        || help.contains('\0')
        || help.len() > BYTE_LIMIT
    {
        analysis.error("invalid_command_line", id,
            "declare one command line for the entry with help text and a selector matching its parameter type");
    }
    if let Some(output) = output {
        let parameter = graph.nodes.get(output);
        if let Some(Node::Parameter { name, .. }) = parameter {
            check_display_name(analysis, *output, name);
        }
        if graph.returned_artifact(*entry).is_none()
            || !matches!(parameter, Some(Node::Parameter { ty: Type::Path, .. }))
            || !graph
                .entry_publication()
                .is_some_and(|(_, publication)| publication.destination == *output)
        {
            analysis.error(
                "invalid_cli_output",
                id,
                "bind a separate path parameter to publication of the returned bytes",
            );
        }
    }
    let mut selected: BTreeSet<_> = choice.iter().map(CliChoice::parameter).collect();
    if let Some(positionals) = positionals {
        let expected: BTreeSet<_> = params
            .iter()
            .copied()
            .chain(*output)
            .filter(|parameter| !selected.contains(parameter))
            .collect();
        let actual: BTreeSet<_> = positionals.iter().copied().collect();
        if actual != expected || actual.len() != positionals.len() {
            analysis.error(
                "invalid_command_line_positionals",
                id,
                "list every positional parameter of the entry exactly once, excluding the named option",
            );
        }
    }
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
            if graph.owned_bytes_variant(*sum).is_some() {
                return false;
            }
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

fn selector_matches(graph: &Graph, choice: &CliChoice) -> bool {
    let Some(Node::Parameter { ty, .. }) = graph.nodes.get(&choice.parameter()) else {
        return false;
    };
    match (choice, ty) {
        (
            CliChoice::Boolean {
                when_false,
                when_true,
                ..
            },
            Type::Bool,
        ) => valid_label(when_false) && valid_label(when_true) && when_false != when_true,
        (
            CliChoice::Variants {
                default_variant, ..
            },
            Type::Choice(kind),
        ) => graph.choice_variants(*kind).is_some_and(|variants| {
            !variants.is_empty()
                && default_variant.is_none_or(|default| variants.contains(&default))
                && variants.iter().all(|variant| {
                    graph
                        .choice_variant(*variant)
                        .is_some_and(|(_, name, _)| valid_label(name))
                })
        }),
        _ => false,
    }
}

fn valid_label(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
}
