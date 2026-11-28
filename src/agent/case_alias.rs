use super::{
    Apply, MAX_NAMES, ResponseDetail,
    api_usage::{
        EXAMPLE_QUERY_DESCRIPTION, ExampleQuery, MatchingExamples, compare_cases, select_case,
    },
    apply_checked, resolve_module,
};
use crate::{
    kernel::{Kernel, Outcome, failure},
    model::{Graph, Id, Node},
    native::RetargetedCExamples,
    protocol::Request,
    refactor::IdOrName,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeSet;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct Alias {
    revision: Option<u32>,
    module: IdOrName,
    #[serde(default)]
    #[schemars(length(max = MAX_NAMES))]
    names: Vec<String>,
    #[schemars(description = EXAMPLE_QUERY_DESCRIPTION)]
    case: ExampleQuery,
    #[schemars(regex(pattern = crate::library::C_SYMBOL_PATTERN))]
    symbol: String,
    #[serde(default)]
    inherit_examples: bool,
    #[schemars(
        description = "Native failure details. Defaults to summary with counts and representative failed examples."
    )]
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
    let (source, example) = match select_case(&comparisons) {
        Ok(selected) => selected,
        Err(mut receipt) => {
            receipt["revision"] = json!(revision);
            return Ok(receipt);
        }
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
            retargeted: Some(RetargetedCExamples {
                export: id,
                sources: example.ids().to_vec(),
            }),
            edits,
            ..Apply::default()
        },
        kernel,
        None,
        None,
        |kernel, response| {
            response["verified_change"] = checked_change(kernel, id, &node, args.inherit_examples)?;
            Ok(())
        },
    )?;
    let mut receipt = json!({"status":"applied","revision":result["revision"],"export":id,
                            "source":source,"verified_change":result["verified_change"],
                            "verified_alias_examples_count":result["verified_alias_examples_count"],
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

    #[cfg(any(
        all(
            target_os = "macos",
            any(target_arch = "aarch64", target_arch = "x86_64")
        ),
        all(
            target_os = "linux",
            any(target_arch = "aarch64", target_arch = "x86_64"),
            target_env = "gnu"
        )
    ))]
    #[test]
    fn native_case_retargeting_tests_the_new_symbol_independently() {
        let nodes = [
            json!({"kind":"function","name":"old","params":[],"body":2,"returns":"i32","result":3}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"i32","value":7}),
            json!({"kind":"function","name":"candidate","params":[],"body":5,"returns":"i32","result":6}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"i32","value":8}),
            json!({"kind":"module","name":"example","functions":[1,4],"exports":[1,4]}),
            json!({"kind":"c_export","symbol":"old","function":1,"arity":0}),
            json!({"kind":"c_export","symbol":"candidate","function":4,"arity":0}),
            json!({"kind":"requirement","targets":[8],"statement":"Keep the old return","expected_result":7}),
        ];
        let graph = Graph {
            next_id: 11,
            nodes: (1..)
                .map(Id)
                .zip(nodes.map(|node| serde_json::from_value(node).unwrap()))
                .collect::<std::collections::BTreeMap<_, _>>()
                .into(),
            ..Graph::default()
        };
        let extra = RetargetedCExamples {
            export: Id(9),
            sources: vec![Id(10)],
        };
        let result = crate::native::verify_in_session(&graph, None, Some(&extra)).unwrap();
        assert_eq!(result.retargeted_check_count(), 1);
        let [old] = result.function_checks() else {
            panic!("one stored result expected")
        };
        assert!(old.passed);
        let diagnostics = result.passed_requirements().unwrap_err();
        assert_eq!(diagnostics.len(), 1);
        assert_eq!(
            diagnostics[0].function_result.as_ref().unwrap().c_export,
            Some(Id(9))
        );
    }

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
            None,
            |kernel, _| checked_change(kernel, Id(6), &node, false).map(|_| ()),
        );
        assert_eq!(result.unwrap_err()[0].code, "alias_change_out_of_scope");
        assert_eq!(kernel.committed().revision, 1);
        assert!(kernel.draft().is_err());
        assert_eq!(std::fs::read(&path).unwrap(), before);
    }
}
