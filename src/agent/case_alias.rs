use super::{
    Apply, MAX_NAMES, ResponseDetail,
    api_usage::{ExampleCase, ExampleVerdict, compare_cases},
    apply, resolve_module,
};
use crate::{
    kernel::{Kernel, Outcome, failure},
    model::{Graph, Id, Node},
    protocol::Request,
    refactor::IdOrName,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Alias {
    revision: Option<u32>,
    module: IdOrName,
    #[serde(default)]
    names: Vec<String>,
    case: ExampleCase,
    symbol: String,
    #[serde(default)]
    inherit_examples: bool,
}

fn candidates(graph: &Graph, module: Id, names: &[String]) -> Outcome<Vec<Id>> {
    let Node::Module { exports, .. } = &graph.nodes[&module] else {
        unreachable!("module selection was validated");
    };
    let functions: BTreeSet<_> = exports.iter().collect();
    let mut missing: BTreeSet<_> = names.iter().map(String::as_str).collect();
    let selected: Vec<_> = graph
        .nodes
        .iter()
        .filter_map(|(&id, node)| match node {
            Node::CExport {
                function, symbol, ..
            } if functions.contains(function)
                && (names.is_empty() || missing.remove(symbol.as_str())) =>
            {
                Some(id)
            }
            _ => None,
        })
        .collect();
    if let Some(name) = missing.first() {
        return Err(failure(
            "name_not_found",
            module,
            format!("no C export matching {:.80} in this module", name),
        ));
    }
    Ok(selected)
}

fn selection(verdicts: &BTreeMap<Id, ExampleVerdict>, revision: u32) -> Result<(Id, Id), Value> {
    for (id, verdict) in verdicts {
        if let ExampleVerdict::Conflicting {
            matching,
            different,
        } = verdict
        {
            return Err(
                json!({"status":"conflicting","revision":revision,"export":id,
                              "matching":matching,"different":different}),
            );
        }
    }
    if let Some((&id, _)) = verdicts
        .iter()
        .find(|(_, verdict)| matches!(verdict, ExampleVerdict::Unrecorded))
    {
        return Err(json!({"status":"unrecorded","revision":revision,"export":id}));
    }
    let mut matched = verdicts.iter().filter_map(|(&id, verdict)| match verdict {
        ExampleVerdict::Matches { id: example } => Some((id, *example)),
        _ => None,
    });
    match (matched.next(), matched.next()) {
        (None, _) => Err(json!({"status":"no_match","revision":revision})),
        (Some((first, _)), Some((second, _))) => {
            Err(json!({"status":"ambiguous","revision":revision,"exports":[first,second]}))
        }
        (Some(entry), None) => Ok(entry),
    }
}

pub(super) fn alias(kernel: &mut Kernel, args: Alias) -> Outcome<Value> {
    if args.names.len() > MAX_NAMES {
        return Err(failure(
            "too_many_names",
            None,
            format!("request at most {MAX_NAMES} names"),
        ));
    }
    let graph = kernel.committed();
    let revision = args.revision.unwrap_or(graph.revision);
    kernel.require_revision(revision)?;
    let module = resolve_module(graph, &args.module)?;
    let entries = candidates(graph, module, &args.names)?;
    let comparisons = compare_cases(graph, &graph.function_memberships(), entries, args.case)?;
    let (source, example) = match selection(&comparisons, revision) {
        Ok(selected) => selected,
        Err(receipt) => return Ok(receipt),
    };
    let id = Id(graph.next_id);
    let mut node = graph.nodes[&source].clone();
    let Node::CExport { symbol, .. } = &mut node else {
        unreachable!("the selected entry is a C export");
    };
    *symbol = args.symbol;
    let mut edits = vec![Request::Insert { node }];
    if args.inherit_examples {
        edits.push(Request::InheritCExamples {
            id,
            from_export: Some(source),
        });
    }
    let result = apply(
        Apply {
            revision,
            verify: true,
            receipt: ResponseDetail::Summary,
            edits,
            ..Apply::default()
        },
        kernel,
        None,
    )?;
    Ok(
        json!({"status":"applied","revision":result["revision"],"export":id,
              "source":source,"example":example,
              "verified_requirements_count":result["verified_requirements_count"]}),
    )
}
