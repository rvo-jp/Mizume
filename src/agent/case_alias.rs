use super::{
    Apply, MAX_NAMES, ResponseDetail,
    api_usage::{ExampleQuery, ExampleVerdict, MatchingExamples, compare_cases},
    apply_checked, resolve_module,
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
    case: ExampleQuery,
    symbol: String,
    #[serde(default)]
    inherit_examples: bool,
    diagnostics: Option<ResponseDetail>,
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

fn at_case(mut receipt: Value, case_index: Option<usize>) -> Value {
    if let Some(index) = case_index {
        receipt["case_index"] = json!(index);
    }
    receipt
}

fn selection(
    verdicts: &BTreeMap<Id, ExampleVerdict>,
    revision: u32,
) -> Result<(Id, &MatchingExamples), Value> {
    for (id, verdict) in verdicts {
        if let ExampleVerdict::Conflicting {
            matching,
            different,
            case_index,
        } = verdict
        {
            return Err(at_case(
                json!({"status":"conflicting","revision":revision,"export":id,
                                      "matching":matching,"different":different}),
                *case_index,
            ));
        }
    }
    for (id, verdict) in verdicts {
        if let ExampleVerdict::Unrecorded { case_index } = verdict {
            return Err(at_case(
                json!({"status":"unrecorded","revision":revision,"export":id}),
                *case_index,
            ));
        }
    }
    let mut matched = verdicts.iter().filter_map(|(&id, verdict)| match verdict {
        ExampleVerdict::Matches { examples } => Some((id, examples)),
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

fn checked_change(
    kernel: &Kernel,
    export: Id,
    expected: &Node,
    inherit_examples: bool,
) -> Outcome<Value> {
    let draft = kernel.draft()?;
    let changes = kernel.diff(None)?;
    let inherited = changes.added.iter().filter(|&&id| id != export);
    if !changes.only_additions()
        || draft.nodes.get(&export) != Some(expected)
        || !changes.added.contains(&export)
        || !inherited.clone().all(|id| {
            inherit_examples
                && matches!(&draft.nodes[id], Node::Requirement { targets, retained: true, .. }
                    if targets.as_slice() == [export])
        })
    {
        return Err(failure(
            "alias_change_out_of_scope",
            export,
            "the proposed change must add only the exact C alias and its requested retained examples",
        ));
    }
    Ok(
        json!({"preserved_nodes":kernel.committed().nodes.len(), "entry_preserved":true,
              "exact_c_alias":true, "inherited_examples":inherited.count()}),
    )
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
    let mut edits = vec![Request::Insert { node: node.clone() }];
    if args.inherit_examples {
        edits.push(Request::InheritCExamples {
            id,
            from_export: Some(source),
        });
    }
    let result = apply_checked(
        Apply {
            revision,
            verify: true,
            diagnostics: args.diagnostics.unwrap_or(ResponseDetail::Summary),
            receipt: ResponseDetail::Summary,
            edits,
            ..Apply::default()
        },
        kernel,
        None,
        |kernel, response| {
            response["verified_change"] = checked_change(kernel, id, &node, args.inherit_examples)?;
            Ok(())
        },
    )?;
    let mut receipt = json!({"status":"applied","revision":result["revision"],"export":id,
                            "source":source,"verified_change":result["verified_change"],
                            "verified_requirements_count":result["verified_requirements_count"]});
    match example {
        MatchingExamples::Single { id } => receipt["example"] = json!(id),
        MatchingExamples::All { ids } => receipt["examples"] = json!(ids),
    }
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alias_scope_rejects_a_valid_batch_that_changes_old_nodes() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("program.spg.json");
        let mut kernel = Kernel::open(&path).unwrap();
        let nodes = [
            json!({"kind":"function","name":"measure","params":[],"body":2,"returns":"i32","result":3}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"i32","value":7}),
            json!({"kind":"module","name":"example","functions":[1],"exports":[1]}),
            json!({"kind":"c_export","symbol":"measure","function":1,"arity":0}),
        ];
        let edits = nodes
            .into_iter()
            .map(|node| Request::Insert {
                node: serde_json::from_value(node).unwrap(),
            })
            .collect();
        super::super::apply(
            Apply {
                edits,
                ..Apply::default()
            },
            &mut kernel,
            None,
        )
        .unwrap();
        let before = std::fs::read(&path).unwrap();
        let node: Node = serde_json::from_value(
            json!({"kind":"c_export","symbol":"alias","function":1,"arity":0}),
        )
        .unwrap();
        let edits = vec![
            Request::Insert { node: node.clone() },
            Request::Replace {
                id: Id(3),
                node: Node::I32 { value: 8 },
            },
        ];
        let result = apply_checked(
            Apply {
                revision: 1,
                edits,
                ..Apply::default()
            },
            &mut kernel,
            None,
            |kernel, _| checked_change(kernel, Id(6), &node, false).map(|_| ()),
        );
        assert_eq!(result.unwrap_err()[0].code, "alias_change_out_of_scope");
        assert_eq!(kernel.committed().revision, 1);
        assert!(kernel.draft().is_err());
        assert_eq!(std::fs::read(&path).unwrap(), before);
    }
}
