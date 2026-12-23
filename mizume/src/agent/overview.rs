//! Project committed graph information for an agent's next decision.
mod entry_contract;

use super::{
    MAX_NAMES, PAGE, PAGE_CURSOR_DESCRIPTION, RetainedPreflight, api_usage, catalog, cursor, page,
    request_cursor, with_args,
};
use crate::{
    effects::{Effect, EffectIndex, EffectScope},
    kernel::{Kernel, Outcome, failure},
    model::{BoundArgumentValue, DeclarationKind, FileEffect, Graph, Id, Node, PredicatePin},
    refactor::{IdOrName, pinned_result, resolve_module},
};
use serde::{Deserialize, Serializer, ser::SerializeMap};
use serde_json::{Map, Value, json};
use std::{collections::BTreeSet, ops::Bound};

const OVERVIEW_NODE_BYTES: usize = 12 * 1024;

#[derive(Deserialize, PartialEq, Eq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum OverviewView {
    EntryContract,
    PublicApi,
    PublicCApi,
    ModulePin,
    PredicatePin,
    ResultCompletion,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct Overview {
    #[serde(default)]
    refresh: bool,
    #[serde(default)]
    #[schemars(
        description = "Return the committed snapshot fingerprint for apply or deliver across sessions."
    )]
    include_snapshot_sha256: bool,
    view: Option<OverviewView>,
    #[schemars(description = api_usage::EXAMPLE_QUERY_DESCRIPTION)]
    case: Option<api_usage::ExampleQuery>,
    for_call: Option<api_usage::CallContext>,
    #[serde(default)]
    case_decision: bool,
    #[serde(default)]
    include_node_guide: bool,
    #[serde(default)]
    include_nodes: bool,
    #[serde(default)]
    include_file_effects: bool,
    #[serde(default)]
    include_file_paths: bool,
    #[schemars(description = "Select a named CLI option value for entry_contract file effects.")]
    option_value: Option<BoundArgumentValue>,
    file_effect: Option<FileEffect>,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
    module: Option<IdOrName>,
    #[schemars(description = "Select a public Boolean function for predicate_pin.")]
    function: Option<Id>,
    #[serde(default)]
    #[schemars(length(max = MAX_NAMES))]
    names: Vec<String>,
}

pub(super) fn run(
    args: Value,
    kernel: &mut Kernel,
    retained: Option<&mut Option<RetainedPreflight>>,
) -> Outcome<Value> {
    with_args(args, |args: Overview| {
        if args.refresh
            && kernel.refresh_agent_snapshot()?
            && let Some(slot) = retained
        {
            *slot = None;
        }
        let include_snapshot_sha256 = args.include_snapshot_sha256;
        let mut response = project(args, kernel)?;
        if include_snapshot_sha256 {
            response["snapshot_sha256"] = json!(kernel.snapshot_sha256()?);
        }
        Ok(response)
    })
}

fn result_completion(kernel: &Kernel, selector: &IdOrName, after: Option<Id>) -> Outcome<Value> {
    let cursor = cursor(after)?;
    let graph = kernel.committed();
    let module = resolve_module(graph, selector)?;
    let plan = pinned_result::plan_module(graph, module);
    let mut response =
        json!({"revision":graph.revision,"module":module,"derivable":plan.derivable()});
    if !plan.blockers.is_empty() {
        let mut blockers = plan
            .blockers
            .range((cursor, Bound::Unbounded))
            .take(PAGE + 1)
            .map(|(&function, diagnostics)| (function, diagnostics))
            .collect::<Vec<_>>();
        let next = page(&mut blockers);
        response["status"] = json!("blocked");
        response["blocker_count"] = json!(plan.blockers.len());
        response["blockers"] = json!(
            blockers
                .into_iter()
                .map(|(function, diagnostics)| {
                    json!({"function":function,"diagnostics":diagnostics})
                })
                .collect::<Vec<_>>()
        );
        response["next_after"] = json!(next);
    } else if plan.derivable() == 0 {
        response["status"] = json!("no_result_holes");
    } else {
        plan.check_capacity(graph)?;
        response["status"] = json!("candidate");
        response["candidate_call"] = json!({"tool":"apply","arguments":{
            "revision":graph.revision,"snapshot_sha256":kernel.snapshot_sha256()?,
            "receipt":"summary","edits":[{"op":"complete_pinned_result","module":module}]
        }});
    }
    Ok(response)
}

fn project(args: Overview, kernel: &Kernel) -> Outcome<Value> {
    if args.option_value.is_some() && args.view != Some(OverviewView::EntryContract) {
        return Err(failure(
            "invalid_arguments",
            None,
            "option_value applies to entry_contract",
        ));
    }
    let has_detail_filters = !args.names.is_empty()
        || args.case.is_some()
        || args.case_decision
        || args.for_call.is_some()
        || args.include_nodes
        || args.include_node_guide
        || args.file_effect.is_some();
    if args.view == Some(OverviewView::ResultCompletion) {
        if has_detail_filters
            || args.function.is_some()
            || args.include_file_effects
            || args.include_file_paths
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "result_completion accepts a module and an optional blocker cursor",
            ));
        }
        let selector = args.module.as_ref().ok_or_else(|| {
            failure(
                "invalid_arguments",
                None,
                "result_completion needs a module name or ID",
            )
        })?;
        return result_completion(kernel, selector, args.after);
    }
    let has_filters = args.module.is_some() || args.after.is_some() || has_detail_filters;
    if args.view == Some(OverviewView::PredicatePin) {
        if has_filters || args.include_file_effects || args.include_file_paths {
            return Err(failure(
                "invalid_arguments",
                None,
                "predicate_pin accepts a single function ID",
            ));
        }
        let function = args.function.ok_or_else(|| {
            failure(
                "invalid_arguments",
                None,
                "predicate_pin needs a public Boolean function ID",
            )
        })?;
        let graph = kernel.committed();
        let pinned_predicate = PredicatePin::capture(graph, function).ok_or_else(|| {
            failure(
                "invalid_postcondition_predicate",
                function,
                "select a complete public Boolean function",
            )
        })?;
        return Ok(json!({
            "revision": graph.revision,
            "next_id": graph.next_id,
            "postcondition": {"pinned_predicate": pinned_predicate},
        }));
    }
    if args.function.is_some() {
        return Err(failure(
            "invalid_arguments",
            None,
            "function applies to predicate_pin",
        ));
    }
    if args.view == Some(OverviewView::EntryContract) {
        if has_filters {
            return Err(failure(
                "invalid_arguments",
                None,
                "entry_contract selects the executable entry and does not accept a filter or node projection",
            ));
        }
        return entry_contract::project(
            kernel.committed(),
            args.include_file_effects,
            args.include_file_paths,
            args.option_value.as_ref(),
        );
    }
    if args.view == Some(OverviewView::ModulePin) {
        let selector = args.module.as_ref().ok_or_else(|| {
            failure(
                "invalid_arguments",
                None,
                "module_pin needs a module name or ID",
            )
        })?;
        let graph = kernel.committed();
        let module = resolve_module(graph, selector)?;
        let Node::Module { name, .. } = &graph.nodes[&module] else {
            unreachable!("module resolution selects a module");
        };
        return Ok(json!({
            "revision": graph.revision,
            "module": name,
            "scope": "module",
            "sha256": crate::module_import::fingerprint(graph, name)?,
        }));
    }
    if args.names.len() > MAX_NAMES {
        return Err(failure(
            "too_many_names",
            None,
            format!("request at most {MAX_NAMES} names"),
        ));
    }
    if args.for_call.is_some()
        && (args.view != Some(OverviewView::PublicApi)
            || args.case.is_some()
            || args.case_decision
            || args.after.is_some()
            || args.include_file_effects
            || args.include_file_paths
            || args.file_effect.is_some())
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "for_call requires public_api and evaluates the entire selector by signature and file policy",
        ));
    }
    let public_api = args.view.is_some();
    let c_api = args.view == Some(OverviewView::PublicCApi);
    if args.case.is_some() && !public_api {
        return Err(failure(
            "invalid_arguments",
            None,
            "case requires a public API view",
        ));
    }
    if args.case_decision && (args.case.is_none() || args.after.is_some()) {
        return Err(failure(
            "invalid_arguments",
            None,
            "case_decision requires a case and evaluates the entire selector without a cursor",
        ));
    }
    if public_api
        && ((args.names.is_empty() && args.module.is_none() && args.file_effect.is_none())
            || args.include_nodes
            || args.include_node_guide)
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "API views need names, a module, or a file effect filter and exclude bodies and node guides",
        ));
    }
    let names: BTreeSet<_> = args.names.iter().map(String::as_str).collect();
    let graph = kernel.committed();
    let module = args
        .module
        .as_ref()
        .map(|module| resolve_module(graph, module))
        .transpose()?;
    let memberships = graph.function_memberships();
    let after = cursor(args.after)?;
    let effects =
        (args.include_file_effects || args.include_file_paths || args.file_effect.is_some())
            .then(|| EffectIndex::of(graph, args.include_file_paths));
    let roots_only = names.is_empty() && module.is_none() && args.file_effect.is_none();
    let matches_scope = |function, name: &str| {
        let member = memberships.get(&function);
        (names.is_empty() || names.contains(name))
            && (!roots_only || member.is_none())
            && (!public_api || member.is_some_and(|m| m.exported))
            && module.is_none_or(|module| member.is_some_and(|m| m.module == module))
            && args.file_effect.is_none_or(|effect| {
                effects
                    .as_ref()
                    .is_some_and(|index| index.effect(function, effect).is_some())
            })
    };
    let add_effects = |function, summary: &mut Value| {
        if let Some(index) = effects {
            project_file_effects(&index.scope(function), args.include_file_paths, summary);
        }
    };
    let summarize = |id, node: &Node| {
        let summary = match node {
            Node::Function {
                name,
                returns,
                params,
                ..
            } if !c_api && matches_scope(id, name) => {
                let mut value = json!({
                    "id":id,"kind":"function","name":name,"returns":returns,"parameter_count":params.len()
                });
                if let Some(index) = graph.result_borrow_parameter(id) {
                    value["result_borrows_argument"] = json!(index);
                }
                add_effects(id, &mut value);
                if let Some(member) = memberships.get(&id) {
                    value["module"] = json!(member.module);
                    value["exported"] = json!(member.exported);
                }
                value
            }
            Node::CExport {
                symbol, function, ..
            } if c_api && matches_scope(*function, symbol) => {
                let mut value = json!(node);
                value["id"] = json!(id);
                add_effects(*function, &mut value);
                value
            }
            Node::CExport { .. }
            | Node::CImport { .. }
            | Node::CResource { .. }
            | Node::NativeArchive { .. }
                if roots_only =>
            {
                let mut value = json!(node);
                value["id"] = json!(id);
                value
            }
            Node::Module {
                name,
                functions,
                exports,
                ..
            } if roots_only => json!({
                "id":id,"kind":"module","name":name,"function_count":functions.len(),
                "export_count":exports.len()
            }),
            Node::ChoiceType { name, variants } if roots_only => json!({
                "id":id,"kind":"choice_type","name":name,"variant_count":variants.len()
            }),
            Node::RecordType { name, fields } if roots_only => {
                if let Some(owner) = graph.opaque_record_owner(id) {
                    json!({"id":id,"kind":"record_type","name":name,"opaque_owner":owner})
                } else {
                    let mut summary = json!({"id":id,"kind":"record_type","name":name,"field_count":fields.len()});
                    if let Some(module) = graph.record_owner(id) {
                        summary["module"] = json!(module);
                    }
                    summary
                }
            }
            Node::Requirement {
                retained,
                preserve_result_from,
                postcondition,
                ..
            } if roots_only => {
                let mut summary = json!({"id":id,"kind":"requirement"});
                if *retained {
                    summary["retained"] = json!(true);
                }
                if preserve_result_from.is_some() {
                    summary["result_equivalence"] = json!(true);
                }
                if postcondition.is_some() {
                    summary["postcondition"] = json!(true);
                }
                summary
            }
            _ => return None,
        };
        Some((id, summary))
    };
    let named;
    let rows: Box<dyn Iterator<Item = (&Id, &Node)>> = if names.is_empty() {
        Box::new(graph.nodes.range_from(after))
    } else {
        let kind = if c_api {
            DeclarationKind::CExport
        } else {
            DeclarationKind::Function
        };
        let mut ids: Vec<_> = names
            .iter()
            .flat_map(|name| graph.nodes.named(kind, name))
            .copied()
            .collect();
        ids.sort_unstable();
        let start = match after {
            Bound::Included(limit) => ids.partition_point(|id| *id < limit),
            Bound::Excluded(limit) => ids.partition_point(|id| *id <= limit),
            Bound::Unbounded => 0,
        };
        named = ids;
        Box::new(named[start..].iter().map(|id| (id, &graph.nodes[id])))
    };
    if args.case_decision || args.for_call.is_some() {
        let mut missing = names.clone();
        let candidates: Vec<_> = rows
            .filter_map(|(&id, node)| {
                let (function, name) = match node {
                    Node::Function { name, .. } if !c_api => (id, name),
                    Node::CExport {
                        function, symbol, ..
                    } if c_api => (*function, symbol),
                    _ => return None,
                };
                if !matches_scope(function, name) {
                    return None;
                }
                missing.remove(name.as_str());
                Some(id)
            })
            .collect();
        if let Some(name) = missing.first() {
            return Err(failure(
                "name_not_found",
                module,
                format!("no public API matching {:.80} in the selected scope", name),
            ));
        }
        if let Some(context) = args.for_call {
            return api_usage::call_compatibility(graph, &memberships, candidates, context);
        }
        return api_usage::decision(
            graph,
            &memberships,
            candidates,
            args.case.expect("case was validated"),
            |id| {
                summarize(id, &graph.nodes[&id])
                    .expect("selected API has a summary")
                    .1
            },
        );
    }
    let mut roots: Vec<_> = rows
        .filter_map(|(&id, node)| summarize(id, node))
        .take(PAGE + 1)
        .collect();
    let next = page(&mut roots);
    if public_api {
        return api_usage::project(graph, &memberships, roots, next, c_api, args.case);
    }
    let mut result = json!({"revision":graph.revision,"entry":graph.entry,"next_id":graph.next_id,
        "node_count":graph.nodes.len(),"next_after":next});
    if args.include_nodes {
        include_overview_nodes(graph, &roots, &mut result);
    } else if !names.is_empty() {
        let mut budget = api_usage::ParameterBudget::default();
        for (id, summary) in &mut roots {
            let Node::Function { params, .. } = &graph.nodes[id] else {
                continue;
            };
            if let Some(parameters) = budget.project(graph, params) {
                summary["parameters"] = Value::Array(parameters);
            }
        }
    }
    result["roots"] = Value::Array(roots.into_iter().map(|(_, root)| root).collect());
    if args.include_node_guide {
        result["node_guide"] = json!(catalog::node_guide());
    }
    Ok(result)
}

fn project_file_effects(scope: &EffectScope<'_>, include_paths: bool, summary: &mut Value) {
    let effects = scope.report();
    if include_paths {
        let mut file_paths = json!({
            "read":scope.file_uses(FileEffect::Read),
            "write":scope.file_uses(FileEffect::Write),
        });
        if effects.contains_key(&Effect::File(FileEffect::ReadRelative)) {
            file_paths["read_relative"] = json!(scope.file_uses(FileEffect::ReadRelative));
        }
        summary["file_paths"] = file_paths;
    }
    summary["file_effects"] = json!(effects);
}

fn include_overview_nodes(graph: &Graph, roots: &[(Id, Value)], result: &mut Value) {
    let mut nodes = Map::new();
    let mut included = Vec::new();
    let mut remaining_bytes = OVERVIEW_NODE_BYTES - 2; // exclude the outer braces
    let mut omitted = false;
    for &(root, _) in roots {
        let separator = usize::from(!nodes.is_empty());
        let byte_limit = remaining_bytes + 2 - separator;
        if let Some((mut subtree, bytes)) = bounded_root(graph, root, byte_limit) {
            remaining_bytes -= bytes - 2 + separator;
            nodes.append(&mut subtree);
            included.push(root);
        } else {
            omitted = true;
        }
    }
    if omitted {
        result["nodes_omitted"] = json!("byte_limit");
        if !included.is_empty() {
            result["partial"] = json!({"roots":included, "nodes":nodes});
        }
    } else {
        result["nodes"] = Value::Object(nodes);
    }
}

fn bounded_root(graph: &Graph, root: Id, byte_limit: usize) -> Option<(Map<String, Value>, usize)> {
    let mut bytes = [0; OVERVIEW_NODE_BYTES];
    let mut buffer = &mut bytes[..byte_limit];
    let mut serializer = serde_json::Serializer::new(&mut buffer);
    let mut map = serializer.serialize_map(None).ok()?;
    let mut pending = vec![root];
    while let Some(id) = pending.pop() {
        let node = &graph.nodes[&id];
        // Serialize before queuing children. Their IDs are already part of the bounded output.
        map.serialize_entry(&id, node).ok()?;
        node.children(|child, _| pending.push(child));
    }
    map.end().ok()?;
    let used = byte_limit - buffer.len();
    let subtree =
        serde_json::from_slice(&bytes[..used]).expect("serialized SPG nodes are valid JSON");
    Some((subtree, used))
}
