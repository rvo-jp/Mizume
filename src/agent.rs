use crate::{
    check::MAX_DEPTH,
    kernel::{Kernel, Outcome, failure},
    model::{BYTE_LIMIT, Graph, Id, Node},
    native,
    protocol::{Request, execute},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    ops::Bound::{Excluded, Unbounded},
};

const PAGE: usize = 20;
const MAX_NAMES: usize = 32;
const MAX_NODES: usize = 32;
const MAX_SUBTREES: usize = 8;
const SUBTREE_PAGE: usize = 64;
const MAX_SUBTREE_PAGE: usize = 128;
const OVERVIEW_NODE_BYTES: usize = 12 * 1024;
const MAX_EDITS: usize = 256;
const NODE_GUIDE: &str = include_str!("../docs/NODES.md");

pub fn tools() -> Value {
    let id = json!({"type":"integer","minimum":1,"maximum":u32::MAX});
    let revision = json!({"type":"integer","minimum":0,"maximum":u32::MAX});
    let node = node_schema(&id);
    let depth = json!({"type":"integer","minimum":0,"maximum":MAX_DEPTH});
    let matching = json!({"oneOf":[
        {"type":"object","properties":{"name":{"type":"string"}},"required":["name"],"additionalProperties":false},
        {"type":"object","properties":{"literal":{"type":["integer","boolean"],"minimum":i32::MIN,"maximum":i32::MAX}},"required":["literal"],"additionalProperties":false}
    ]});
    json!([
        tool(
            "overview",
            "Get revision, entry, and roots. For existing programs set include_nodes:true to read their bodies and requirements in this call (up to 128 nodes / 12 KiB over this page). If nodes_omitted is set, partial contains the complete roots that fit; fetch other roots by name or subtree. Set include_node_guide:true if you need new node shapes. Pass module to list its functions, or names to find exact function-name matches. Use next_after to continue. next_id is allocated by the first insert of an apply on this revision.",
            json!({"after":id,"module":id,"include_nodes":{"type":"boolean"},"include_node_guide":{"type":"boolean"},"names":{"type":"array","items":{"type":"string"},"maxItems":MAX_NAMES}}),
            &[],
            true
        ),
        tool(
            "nodes",
            "Read nodes by ID or within a subtree. Use subtree with matching:{name:...} for a named declaration or matching:{literal:...} for an exact integer or boolean literal. Matches include the parent within the subtree. Use max_depth:2 to inspect the function outline, or incoming_to with incoming_context:true to trace a binding. Use subtrees for several roots. A subtree page has at most 128 nodes; continue with next_after.",
            json!({"ids":{"type":"array","items":id,"maxItems":MAX_NODES},"subtree":id,
                "max_depth":depth,"matching":matching,
                "subtrees":{"type":"array","minItems":1,"maxItems":MAX_SUBTREES,
                    "items":{"type":"object","properties":{"root":id,"after":id,"max_depth":depth,"matching":matching},"required":["root"],"additionalProperties":false}},
                "subtree_limit":{"type":"integer","minimum":1,"maximum":MAX_SUBTREE_PAGE},
                "incoming_to":id,"incoming_context":{"type":"boolean"},"after":id}),
            &[],
            true
        ),
        tool(
            "describe",
            "Read the SPG node kinds and fields. The same guide is available in overview with include_node_guide:true.",
            json!({}),
            &[],
            true
        ),
        tool(
            "apply",
            "Validate and commit ordered edits atomically against a revision. Set verify:true to run all executable requirements before commit and return verified_requirements. Use op: insert {node}, replace {id,node}, remove {id}, set_entry {entry}. Inserts assign consecutive IDs from overview.next_id and allow forward references. Each contained node has one parent: create a new node for every literal or read occurrence. References to functions and bindings can share a target. Failed batches leave the revision unchanged.",
            json!({"revision":revision,"verify":{"type":"boolean"},"edits":{"type":"array","minItems":1,"maxItems":MAX_EDITS,
                "items":{"type":"object","required":["op"],"properties":{
                    "op":{"enum":["insert","replace","remove","set_entry"]},
                    "id":id,"node":node,"entry":{"type":["integer","null"],"minimum":1,"maximum":u32::MAX}
                },"additionalProperties":false}}}),
            &["revision", "edits"],
            false
        ),
        tool(
            "build",
            "Compile the committed revision to a new executable filename in the project directory.",
            json!({"output":{"type":"string","pattern":"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$"}}),
            &["output"],
            false
        ),
        tool(
            "verify",
            "Run the persisted exit-code and file expectations against the committed revision. Read checks[].passed for outcomes. An empty checks array means no automated checks were run.",
            json!({}),
            &[],
            true
        )
    ])
}

fn node_schema(id: &Value) -> Value {
    let ids = json!({"type":"array","items":id});
    let ty = json!({"type":"string","enum":["i32","bool","path"]});
    let byte_items = json!({"type":"integer","minimum":0,"maximum":u8::MAX});
    let files = json!({"type":"object","properties":{
        "setup":{"type":"object","additionalProperties":{"type":["string","array"],"items":byte_items,"maxItems":BYTE_LIMIT}},
        "expect":{"type":"object","additionalProperties":{"type":["string","array","null"],"items":byte_items,"maxItems":BYTE_LIMIT}}
    },"additionalProperties":false});
    json!({
        "type":"object",
        "description":"A flat SPG node. Use the fields for its kind as shown by describe.",
        "required":["kind"],
        "properties":{
            "kind":{"type":"string","enum":["module","function","parameter","block","let","set","if",
                "while","i32","bool","read","array","load_element","store_element","array_len","binary","call","hole","requirement",
                "byte_buffer","byte_len","byte_at","append_byte","append_repeated_byte","append_i32","save_bytes"]},
            "name":{"type":"string"}, "ty":ty, "returns":ty,
            "params":ids, "statements":ids, "args":ids, "targets":ids, "functions":ids, "exports":ids, "elements":ids,
            "body":id, "result":id, "binding":id, "condition":id, "array":id, "index":id,
            "buffer":id, "source":id, "path":id, "count":id,
            "then_block":id, "else_block":id, "left":id, "right":id, "function":id,
            "op":{"type":"string","enum":["add","subtract","multiply","less_than","equal","and","or"]},
            "value":{"type":["integer","boolean"],"minimum":i32::MIN,"maximum":i32::MAX},
            "statement":{"type":"string"},
            "inputs":{"type":"array","items":{"type":["integer","boolean","string"],"minimum":i32::MIN,"maximum":i32::MAX}},
            "files":files,
            "exit_code":{"type":["integer","null"],"minimum":0,"maximum":255}
        },
        "additionalProperties":false
    })
}

fn tool(
    name: &str,
    description: &str,
    properties: Value,
    required: &[&str],
    read_only: bool,
) -> Value {
    json!({
        "name":name,"description":description,
        "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":false},
        "annotations":{"readOnlyHint":read_only,"openWorldHint":false}
    })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Overview {
    #[serde(default)]
    include_node_guide: bool,
    #[serde(default)]
    include_nodes: bool,
    after: Option<Id>,
    module: Option<Id>,
    #[serde(default)]
    names: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Nodes {
    #[serde(default)]
    ids: Vec<Id>,
    subtree: Option<Id>,
    max_depth: Option<usize>,
    matching: Option<Match>,
    subtrees: Option<Vec<Subtree>>,
    subtree_limit: Option<usize>,
    incoming_to: Option<Id>,
    #[serde(default)]
    incoming_context: bool,
    after: Option<Id>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Subtree {
    root: Id,
    after: Option<Id>,
    max_depth: Option<usize>,
    matching: Option<Match>,
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum Match {
    Name { name: String },
    Integer { literal: i32 },
    Boolean { literal: bool },
}

impl Match {
    fn includes(&self, node: &Node) -> bool {
        match (self, node) {
            (
                Self::Name { name },
                Node::Module { name: actual, .. }
                | Node::Function { name: actual, .. }
                | Node::Parameter { name: actual, .. }
                | Node::Let { name: actual, .. }
                | Node::Array { name: actual, .. }
                | Node::ByteBuffer { name: actual, .. },
            ) => name == actual,
            (Self::Integer { literal }, Node::I32 { value }) => literal == value,
            (Self::Boolean { literal }, Node::Bool { value }) => literal == value,
            _ => false,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Apply {
    revision: u32,
    #[serde(default)]
    verify: bool,
    edits: Vec<Request>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Build {
    output: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Empty {}

pub fn call(name: &str, args: Value, kernel: &mut Kernel) -> Option<Outcome<Value>> {
    Some(match name {
        "overview" => with_args(args, |args| overview(args, kernel)),
        "nodes" => with_args(args, |args| nodes(args, kernel)),
        "describe" => with_args(args, |_: Empty| Ok(json!({"nodes": NODE_GUIDE.trim()}))),
        "apply" => with_args(args, |args| apply(args, kernel)),
        "build" => with_args(args, |args| build(args, kernel)),
        "verify" => with_args(args, |_: Empty| {
            Ok(json!(native::verify(kernel.committed())?))
        }),
        _ => return None,
    })
}

fn with_args<T: serde::de::DeserializeOwned>(
    args: Value,
    handler: impl FnOnce(T) -> Outcome<Value>,
) -> Outcome<Value> {
    let decoded = serde_json::from_value(args)
        .map_err(|error| failure("invalid_arguments", None, error.to_string()))?;
    handler(decoded)
}

fn overview(args: Overview, kernel: &Kernel) -> Outcome<Value> {
    if args.names.len() > MAX_NAMES {
        return Err(failure(
            "too_many_names",
            None,
            format!("request at most {MAX_NAMES} names"),
        ));
    }
    let names: BTreeSet<_> = args.names.iter().map(String::as_str).collect();
    let graph = kernel.committed();
    if let Some(module) = args.module
        && !matches!(graph.nodes.get(&module), Some(Node::Module { .. }))
    {
        return Err(failure("invalid_module", module, "expected a module ID"));
    }
    let memberships = graph.function_memberships();
    let after = cursor(args.after)?;
    let roots_only = names.is_empty() && args.module.is_none();
    let mut roots: Vec<_> = graph.nodes.range(after).filter_map(|(&id, node)| {
        let summary = match node {
            Node::Function { name, returns, params, .. } => {
                let member = memberships.get(&id);
                if (!names.is_empty() && !names.contains(name.as_str()))
                    || (roots_only && member.is_some())
                    || args.module.is_some_and(|module| member.is_none_or(|m| m.module != module))
                {
                    return None;
                }
                let mut value = json!({
                    "id":id,"kind":"function","name":name,"returns":returns,"parameter_count":params.len()
                });
                if let Some(member) = member {
                    value["module"] = json!(member.module);
                    value["exported"] = json!(member.exported);
                }
                value
            }
            Node::Module { name, functions, exports } if roots_only => json!({
                "id":id,"kind":"module","name":name,"function_count":functions.len(),
                "export_count":exports.len()
            }),
            Node::Requirement { .. } if roots_only => json!({"id":id,"kind":"requirement"}),
            _ => return None,
        };
        Some((id, summary))
    }).take(PAGE + 1).collect();
    let next = page(&mut roots);
    let mut result = json!({"revision":graph.revision,"entry":graph.entry,"next_id":graph.next_id,
        "node_count":graph.nodes.len(),"next_after":next});
    if args.include_nodes {
        include_overview_nodes(graph, &roots, &mut result);
    }
    result["roots"] = Value::Array(roots.into_iter().map(|(_, root)| root).collect());
    if args.include_node_guide {
        result["node_guide"] = json!(NODE_GUIDE.trim());
    }
    Ok(result)
}

fn include_overview_nodes(graph: &Graph, roots: &[(Id, Value)], result: &mut Value) {
    let mut nodes = Map::new();
    let mut included = Vec::new();
    let mut remaining_bytes = OVERVIEW_NODE_BYTES - 2; // exclude the outer braces
    let mut omitted = None;
    for &(root, _) in roots {
        let separator = usize::from(!nodes.is_empty());
        let byte_limit = remaining_bytes + 2 - separator;
        match bounded_root(graph, root, MAX_SUBTREE_PAGE - nodes.len(), byte_limit) {
            Ok((mut subtree, bytes)) => {
                remaining_bytes -= bytes - 2 + separator;
                nodes.append(&mut subtree);
                included.push(root);
            }
            Err(reason) => {
                omitted.get_or_insert(reason);
            }
        }
    }
    if let Some(reason) = omitted {
        result["nodes_omitted"] = json!(reason);
        if !included.is_empty() {
            result["partial"] = json!({"roots":included, "nodes":nodes});
        }
    } else {
        result["nodes"] = Value::Object(nodes);
    }
}

fn bounded_root(
    graph: &Graph,
    root: Id,
    node_limit: usize,
    byte_limit: usize,
) -> Result<(Map<String, Value>, usize), &'static str> {
    let mut pending = vec![root];
    let mut nodes = BTreeMap::new();
    while let Some(id) = pending.pop() {
        let node = &graph.nodes[&id];
        nodes.insert(id, node);
        node.children(|child, _| {
            if pending.len() + nodes.len() <= node_limit {
                pending.push(child);
            }
        });
        if pending.len() + nodes.len() > node_limit {
            return Err("node_limit");
        }
    }
    // Serialize into a bounded slice: a single requirement can hold a multi-MiB fixture.
    let mut bytes = [0; OVERVIEW_NODE_BYTES];
    let mut buffer = &mut bytes[..byte_limit];
    serde_json::to_writer(&mut buffer, &nodes).map_err(|_| "byte_limit")?;
    let used = byte_limit - buffer.len();
    let subtree =
        serde_json::from_slice(&bytes[..used]).expect("serialized SPG nodes are valid JSON");
    Ok((subtree, used))
}

fn nodes(args: Nodes, kernel: &Kernel) -> Outcome<Value> {
    if args.ids.len() > MAX_NODES {
        return Err(failure(
            "too_many_nodes",
            None,
            format!("request at most {MAX_NODES} IDs"),
        ));
    }
    if args.subtree.is_some() && (args.incoming_to.is_some() || args.subtrees.is_some()) {
        return Err(failure(
            "invalid_arguments",
            None,
            "use subtrees to combine subtree and incoming queries",
        ));
    }
    if (args.max_depth.is_some() || args.matching.is_some()) && args.subtree.is_none() {
        return Err(failure(
            "invalid_arguments",
            None,
            "max_depth and matching require subtree at the top level",
        ));
    }
    if args.incoming_context && args.incoming_to.is_none() {
        return Err(failure(
            "invalid_arguments",
            None,
            "incoming_context requires incoming_to",
        ));
    }
    let paged = args.incoming_to.is_some() || args.subtree.is_some();
    if !paged && (args.after.is_some() || (args.ids.is_empty() && args.subtrees.is_none())) {
        return Err(failure(
            "invalid_arguments",
            None,
            "provide a node selection; top-level after pages subtree or incoming_to",
        ));
    }
    if let Some(queries) = &args.subtrees
        && !(1..=MAX_SUBTREES).contains(&queries.len())
    {
        return Err(failure(
            "invalid_subtree_count",
            None,
            format!("request 1 to {MAX_SUBTREES} subtrees"),
        ));
    }
    let subtree_budget = args.subtree_limit.unwrap_or(SUBTREE_PAGE);
    if let Some(limit) = args.subtree_limit {
        let root_count = args.subtrees.as_ref().map_or(1, Vec::len);
        if args.subtree.is_none() && args.subtrees.is_none() {
            return Err(failure(
                "invalid_arguments",
                None,
                "subtree_limit requires subtree or subtrees",
            ));
        }
        if !(root_count..=MAX_SUBTREE_PAGE).contains(&limit) {
            return Err(failure(
                "invalid_subtree_limit",
                None,
                format!("subtree_limit must be between {root_count} and {MAX_SUBTREE_PAGE}"),
            ));
        }
    }
    let after = cursor(args.after)?;
    let graph = kernel.committed();
    let read = |id| {
        graph
            .nodes
            .get(&id)
            .ok_or_else(|| failure("missing_node", id, "node does not exist"))
    };
    let mut selected = Vec::with_capacity(args.ids.len());
    for id in args.ids {
        selected.push(json!({"id":id,"node":read(id)?}));
    }
    let mut incoming = None;
    if let Some(target) = args.incoming_to {
        read(target)?;
        let mut neighbors: Vec<_> = graph
            .nodes
            .range(after)
            .filter_map(|(&id, node)| incoming_edge(target, node).map(|edge| (id, edge)))
            .take(PAGE + 1)
            .collect();
        let next = page(&mut neighbors);
        let parents = if args.incoming_context && !neighbors.is_empty() {
            let sources: BTreeSet<_> = neighbors.iter().map(|(id, _)| *id).collect();
            let mut parents = BTreeMap::new();
            for (&id, node) in &graph.nodes {
                node.children(|child, _| {
                    if sources.contains(&child) {
                        parents.insert(child, id);
                    }
                });
            }
            parents
        } else {
            BTreeMap::new()
        };
        let sources: Vec<_> = neighbors
            .into_iter()
            .map(|(id, kind)| {
                let mut source = json!({"id":id,"kind":kind});
                if args.incoming_context {
                    source["node"] = json!(graph.nodes[&id]);
                    source["parent"] = json!(
                        parents
                            .get(&id)
                            .map(|&parent| { json!({"id":parent,"node":graph.nodes[&parent]}) })
                    );
                }
                source
            })
            .collect();
        incoming = Some(json!({"target":target,"sources":sources,"next_after":next}));
    }
    let one_subtree = if let Some(root) = args.subtree {
        read(root)?;
        let query = Subtree {
            root,
            after: args.after,
            max_depth: args.max_depth,
            matching: args.matching,
        };
        let items = subtree_items(graph, &query, subtree_budget)?;
        Some(subtree_page(graph, &query, items, subtree_budget))
    } else {
        None
    };
    let mut result = json!({"revision":graph.revision,"nodes":selected,"incoming":incoming,"subtree":one_subtree});
    if let Some(queries) = args.subtrees {
        let mut selections = Vec::with_capacity(queries.len());
        for query in &queries {
            read(query.root)?;
            cursor(query.after)?;
            selections.push(subtree_items(graph, query, subtree_budget)?);
        }
        let limits = if args.subtree_limit.is_some() {
            distribute_subtree_budget(&selections, subtree_budget)
        } else {
            vec![subtree_budget / queries.len(); queries.len()]
        };
        let mut pages = Vec::with_capacity(queries.len());
        for ((query, items), limit) in queries.iter().zip(selections).zip(limits) {
            pages.push(subtree_page(graph, query, items, limit));
        }
        result["subtrees"] = json!(pages);
    }
    Ok(result)
}

struct SubtreeItem {
    id: Id,
    parent: Option<Id>,
}

fn subtree_items(graph: &Graph, query: &Subtree, budget: usize) -> Outcome<Vec<SubtreeItem>> {
    if query.max_depth.is_some_and(|depth| depth > MAX_DEPTH) {
        return Err(failure(
            "invalid_subtree_depth",
            query.root,
            format!("max_depth must be between 0 and {MAX_DEPTH}"),
        ));
    }
    let mut pending = vec![(query.root, None, 0)];
    let mut contained = Vec::new();
    while let Some((id, parent, depth)) = pending.pop() {
        let node = &graph.nodes[&id];
        if query.after.is_none_or(|after| id > after)
            && query
                .matching
                .as_ref()
                .is_none_or(|matching| matching.includes(node))
        {
            contained.push(SubtreeItem { id, parent });
        }
        if query.max_depth.is_none_or(|limit| depth < limit) {
            node.children(|child, _| pending.push((child, Some(id), depth + 1)));
        }
    }
    contained.sort_unstable_by_key(|item| item.id);
    contained.truncate(budget + 1);
    Ok(contained)
}

fn distribute_subtree_budget(id_lists: &[Vec<SubtreeItem>], mut budget: usize) -> Vec<usize> {
    let mut indices: Vec<_> = (0..id_lists.len()).collect();
    indices.sort_unstable_by_key(|&index| (id_lists[index].len(), index));
    let mut limits = vec![0; id_lists.len()];
    // Allocate the smallest pages first so unused capacity passes to the remaining roots.
    for (allocated, index) in indices.into_iter().enumerate() {
        let share = budget / (id_lists.len() - allocated);
        limits[index] = share.min(id_lists[index].len());
        budget -= limits[index];
    }
    limits
}

fn subtree_page(
    graph: &Graph,
    query: &Subtree,
    contained: Vec<SubtreeItem>,
    page_size: usize,
) -> Value {
    let next = (contained.len() > page_size).then(|| contained[page_size - 1].id);
    let nodes: Vec<_> = contained
        .into_iter()
        .take(page_size)
        .map(|SubtreeItem { id, parent }| {
            let mut row = json!({"id":id,"node":graph.nodes[&id]});
            if query.matching.is_some() {
                row["parent"] = json!(parent.map(|id| json!({"id":id,"node":graph.nodes[&id]})));
            }
            row
        })
        .collect();
    json!({"root":query.root,"nodes":nodes,"next_after":next})
}

fn incoming_edge(target: Id, node: &Node) -> Option<&'static str> {
    match node {
        Node::Read { binding } | Node::Set { binding, .. } if *binding == target => {
            return Some("binding");
        }
        Node::LoadElement { array, .. }
        | Node::StoreElement { array, .. }
        | Node::ArrayLen { array }
            if *array == target =>
        {
            return Some("binding");
        }
        Node::ByteAt { buffer, .. }
        | Node::ByteLen { buffer }
        | Node::AppendRepeatedByte { buffer, .. }
        | Node::AppendByte { buffer, .. }
        | Node::AppendI32 { buffer, .. }
        | Node::SaveBytes { buffer, .. }
            if *buffer == target =>
        {
            return Some("binding");
        }
        Node::Call { function, .. } if *function == target => return Some("call"),
        Node::Requirement { targets, .. } if targets.contains(&target) => {
            return Some("requirement");
        }
        _ => {}
    }
    let mut matches = false;
    node.children(|child, _| matches |= child == target);
    matches.then_some("containment")
}

fn cursor(after: Option<Id>) -> Outcome<(std::ops::Bound<Id>, std::ops::Bound<Id>)> {
    match after {
        Some(Id(0)) => Err(failure(
            "invalid_arguments",
            None,
            "cursor must be a positive ID",
        )),
        Some(id) => Ok((Excluded(id), Unbounded)),
        None => Ok((Unbounded, Unbounded)),
    }
}

fn page<T>(items: &mut Vec<(Id, T)>) -> Option<Id> {
    if items.len() > PAGE {
        items.pop();
        return items.last().map(|(id, _)| *id);
    }
    None
}

fn apply(args: Apply, kernel: &mut Kernel) -> Outcome<Value> {
    if args.edits.is_empty() || args.edits.len() > MAX_EDITS {
        return Err(failure(
            "invalid_edit_count",
            None,
            format!("send 1 to {MAX_EDITS} edits"),
        ));
    }
    for (index, edit) in args.edits.iter().enumerate() {
        if !matches!(
            edit,
            Request::Insert { .. }
                | Request::Replace { .. }
                | Request::Remove { .. }
                | Request::SetEntry { .. }
        ) {
            let mut diagnostics = failure(
                "invalid_edit",
                None,
                "expected insert, replace, remove, or set_entry",
            );
            diagnostics[0].edit = Some(index);
            return Err(diagnostics);
        }
    }
    kernel.begin(args.revision)?;
    let result = (|| {
        let mut inserted = Vec::new();
        for (index, edit) in args.edits.into_iter().enumerate() {
            match execute(edit, kernel) {
                Ok(result) => {
                    if let Some(id) = result.get("id") {
                        inserted.push(json!({"edit":index,"id":id}));
                    }
                }
                Err(mut diagnostics) => {
                    for diagnostic in &mut diagnostics {
                        diagnostic.edit = Some(index);
                    }
                    return Err(diagnostics);
                }
            }
        }
        let mut response = json!({"inserted":inserted});
        if args.verify {
            response["verified_requirements"] =
                json!(native::verify(kernel.draft()?)?.passed_requirements()?);
        }
        response["revision"] = json!(kernel.commit()?);
        Ok(response)
    })();
    if result.is_err() {
        kernel.rollback().expect("failed apply retains its draft");
    }
    result
}

fn build(args: Build, kernel: &Kernel) -> Outcome<Value> {
    let output = &args.output;
    let safe = |byte: u8| byte.is_ascii_alphanumeric() || b"_-".contains(&byte);
    let mut bytes = output.bytes();
    if !bytes.next().is_some_and(safe)
        || !bytes.all(|byte| safe(byte) || byte == b'.')
        || output.to_ascii_lowercase().ends_with(".spg.json")
    {
        return Err(failure(
            "invalid_output",
            None,
            "use a new executable filename in the project directory",
        ));
    }
    let destination = kernel.directory().join(output);
    let graph = kernel.committed();
    native::compile(graph, &destination)?;
    Ok(json!({"revision":graph.revision,"output":destination}))
}
