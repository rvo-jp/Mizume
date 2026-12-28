mod api_cases;
mod api_usage;
mod case_alias;
mod catalog;
mod delivery;
mod edits;
mod mcp;
mod overview;
mod protocol;
mod reference;
mod request_shape;
mod session;

pub(crate) use catalog::{Catalog, tools};
use delivery::RetainedPreflight;
pub(crate) use mcp::session as serve_mcp;
pub(crate) use protocol::session as serve_json_lines;
pub(crate) use session::call_once;

use crate::{
    call_policy::CallPolicy,
    check::MAX_DEPTH,
    digest::is_sha256,
    kernel::{Kernel, Outcome, failure},
    model::{EdgeKind, Graph, Id, Input, Literal, MAX_EXACT_JSON_INTEGER, Node},
    native,
    refactor::PublicMigration,
    review::{Baseline, ExampleScope, Projection, Section as ReviewSection, Verify, verify},
};
use catalog::{SchemaItem, SchemaLookupError, Tool};
use edits::apply;
use protocol::Request;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BinaryHeap},
    ffi::OsStr,
    ops::Bound::{Excluded, Unbounded},
    path::PathBuf,
};

const PAGE: usize = 20;
const MAX_NAMES: usize = 32;
const MAX_NODES: usize = 32;
const MAX_SUBTREES: usize = 8;
const SUBTREE_PAGE: usize = 64;
const MAX_SUBTREE_PAGE: usize = 128;
const MAX_EDITS: usize = 256;
const PAGE_CURSOR_DESCRIPTION: &str = "Omit for the first page. Use a positive next_after to continue. A null next_after ends pagination.";
const SCHEMA_FIELD_PATH_DESCRIPTION: &str = "Property names from the item to one field, such as [\"output\",\"rejected_state\"]. Omit for the whole schema.";

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum VerificationRequest {
    ApiCase { api_case: api_cases::NativeCase },
    Saved(Verify),
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Nodes {
    #[serde(default)]
    #[schemars(length(max = MAX_NODES))]
    ids: Vec<Id>,
    subtree: Option<Id>,
    #[schemars(range(max = crate::check::MAX_DEPTH))]
    max_depth: Option<usize>,
    matching: Option<Match>,
    #[schemars(length(min = 1, max = MAX_SUBTREES))]
    subtrees: Option<Vec<Subtree>>,
    #[schemars(range(min = 1, max = MAX_SUBTREE_PAGE))]
    subtree_limit: Option<usize>,
    incoming_to: Option<Id>,
    incoming_kind: Option<EdgeKind>,
    #[serde(default)]
    incoming_context: bool,
    #[serde(default)]
    file_sizes_only: bool,
    #[serde(default)]
    draft: bool,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Subtree {
    root: Id,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
    #[schemars(range(max = crate::check::MAX_DEPTH))]
    max_depth: Option<usize>,
    matching: Option<Match>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum Match {
    Name { name: String },
    Literal { literal: Literal },
}

impl Match {
    fn includes(&self, node: &Node) -> bool {
        match (self, node) {
            (
                Self::Name { name },
                Node::Module { name: actual, .. }
                | Node::RecordType { name: actual, .. }
                | Node::RecordProjection { name: actual, .. }
                | Node::BinaryRecordLayout { name: actual, .. }
                | Node::BinaryLayoutFamily { name: actual, .. }
                | Node::ArrayViewType { name: actual, .. }
                | Node::ChoiceType { name: actual, .. }
                | Node::SumType { name: actual, .. }
                | Node::ChoiceVariant { name: actual, .. }
                | Node::RecordField { name: actual, .. }
                | Node::Function { name: actual, .. }
                | Node::Parameter { name: actual, .. }
                | Node::Let { name: actual, .. }
                | Node::Array { name: actual, .. }
                | Node::ByteBuffer { name: actual, .. },
            ) => name == actual,
            (Self::Literal { literal }, node) => literal.matches(node) == Some(true),
            _ => false,
        }
    }
}

#[derive(Default, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Apply {
    revision: u32,
    #[schemars(default, schema_with = "request_shape::snapshot_fingerprint")]
    snapshot_sha256: Option<String>,
    call_policy: Option<CallPolicy>,
    public_migration: Option<PublicMigration>,
    #[serde(default)]
    verify: bool,
    #[serde(default)]
    reuse: bool,
    #[serde(default)]
    repair_from_base: bool,
    #[serde(default)]
    #[schemars(
        description = "On failure keep private edits in this MCP session. Resume with corrections and saved checks, or discard with empty edits."
    )]
    draft: DraftMode,
    #[serde(default)]
    #[schemars(
        description = "Use summary for counts and up to four samples of failed native examples. Other diagnostics are kept."
    )]
    diagnostics: ResponseDetail,
    #[serde(default)]
    #[schemars(
        description = "Use summary to count verified requirements and changes in a successful receipt."
    )]
    receipt: ResponseDetail,
    #[schemars(with = "Vec<Value>", length(max = MAX_EDITS))]
    edits: Vec<Request>,
}

#[derive(Clone, Copy, Default, Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum ResponseDetail {
    #[default]
    Full,
    Summary,
}

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq, schemars::JsonSchema)]
#[schemars(inline)]
#[serde(rename_all = "snake_case")]
enum DraftMode {
    #[default]
    #[serde(skip_deserializing)]
    Atomic,
    Keep,
    Resume,
    Discard,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Build {
    #[schemars(schema_with = "request_shape::schema_for_output_name")]
    output: String,
    #[serde(default)]
    artifact: native::Artifact,
    revision: Option<u32>,
    #[schemars(regex(pattern = crate::digest::SHA256_PATTERN), length(min = crate::digest::HEX_LEN, max = crate::digest::HEX_LEN))]
    snapshot_sha256: Option<String>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Review {
    #[serde(default)]
    #[schemars(with = "String")]
    base: Option<String>,
    #[serde(default)]
    #[schemars(with = "String")]
    base_commit: Option<String>,
    baseline_evidence: Option<String>,
    #[serde(default)]
    allow_toolchain_change: bool,
    revision: Option<u32>,
    #[serde(default)]
    section: ReviewSection,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
    target: Option<Id>,
    base_predicate: Option<Id>,
    domain: Option<crate::model::DomainCompatibility>,
    #[serde(default)]
    compare_baseline: bool,
    #[serde(default)]
    reuse: bool,
    #[serde(default)]
    example_scope: ExampleScope,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Recover {
    revision: Option<u32>,
    retain_example: Option<native::history_repair::Approval>,
    preserve_reference: Option<String>,
    #[serde(default)]
    repair_independent: bool,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(
    deny_unknown_fields,
    untagged,
    expecting = "an empty object or one tool, edit, kind, or reference selector"
)]
enum Describe {
    Edit {
        edit: String,
        #[serde(default, deserialize_with = "present_field_path")]
        #[schemars(with = "Vec<String>", length(min = 1), description = SCHEMA_FIELD_PATH_DESCRIPTION)]
        field: Option<Vec<String>>,
    },
    Node {
        kind: String,
        #[serde(default, deserialize_with = "present_field_path")]
        #[schemars(with = "Vec<String>", length(min = 1), description = SCHEMA_FIELD_PATH_DESCRIPTION)]
        field: Option<Vec<String>>,
    },
    Tool {
        tool: String,
        detail: Option<Catalog>,
    },
    Reference {
        reference: String,
    },
    Guide {
        #[serde(rename = "tool")]
        _tool: Option<()>,
    },
}

fn present_field_path<'de, D: serde::Deserializer<'de>>(
    input: D,
) -> Result<Option<Vec<String>>, D::Error> {
    Vec::deserialize(input).map(Some)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct InspectCHeader {
    header: String,
    #[schemars(length(min = 1, max = native::c_interface::MAX_SYMBOLS))]
    symbols: Vec<String>,
    release: Option<PipelineRelease>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct PipelineRelease {
    #[schemars(schema_with = "request_shape::schema_for_shared_library_name")]
    output: String,
    #[schemars(extend("anyOf" = json!([{"pattern":crate::history::COMMIT_ID_PATTERN},{"const":"HEAD"}])))]
    preserve_from: String,
    example_entry: Option<Id>,
}

fn inspect_c_header(args: InspectCHeader, kernel: &Kernel) -> Outcome<Value> {
    if let Some(release) = &args.release {
        output_path(kernel, &release.output)?;
        native::shared_library_name(OsStr::new(&release.output))?;
    }
    let prototypes = native::c_interface::inspect(kernel.directory(), &args.header, &args.symbols)?;
    let graph = kernel.committed();
    let (choices, more) = crate::refactor::compatible_accumulators(graph, &prototypes);
    let mut response = json!({"prototypes":prototypes});
    if choices.is_empty() {
        return Ok(response);
    }
    let mut offer = json!({"accumulators":choices,"more":more});
    if let [choice] = choices.as_slice() {
        let pipelines: Vec<_> = args
            .symbols
            .into_iter()
            .map(|symbol| json!({"symbol":symbol}))
            .collect();
        let mut edit = json!({"op":"export_c_byte_pipelines","header":args.header,
                              "accumulator":choice.id,"pipelines":pipelines,"retained":true});
        if let Some(release) = args.release {
            let (commit, reference) = kernel.git_snapshot(&release.preserve_from)?;
            let entries = crate::refactor::pipeline_example_sources(graph, &reference, choice.id);
            let selected = release.example_entry.or_else(|| {
                (entries.len() == 1).then(|| *entries.first().expect("one old C entry"))
            });
            if let Some(entry) = selected.filter(|entry| entries.contains(entry)) {
                edit["example_source"] = json!({"commit":commit,"entry":entry});
                offer["candidate_call"] = json!({"tool":"deliver","arguments":{
                    "revision":graph.revision,"artifact":"dylib","output":release.output,
                    "preserve_from":commit,"receipt":"summary","diagnostics":"summary","edits":[edit]
                }});
            } else {
                offer["release"] = json!({"reference_commit":commit, "example_entries":entries.iter().take(PAGE)
                    .collect::<Vec<_>>(), "more":entries.len() > PAGE});
            }
        } else {
            let verify = graph.nodes.values().any(|node| {
                matches!(
                    node,
                    Node::Requirement {
                        expected_result: Some(_),
                        ..
                    } | Node::Requirement {
                        exit_code: Some(_),
                        ..
                    } | Node::Requirement {
                        preserve_result_from: Some(_),
                        ..
                    } | Node::Requirement {
                        postcondition: Some(_),
                        ..
                    }
                )
            });
            offer["candidate_call"] = json!({"tool":"apply","arguments":{
                "revision":graph.revision,"verify":verify,"receipt":"summary","edits":[edit]
            }});
        }
    }
    response["byte_pipeline"] = offer;
    Ok(response)
}

fn call(
    tool: Tool,
    args: Value,
    kernel: &mut Kernel,
    retained: Option<&mut Option<RetainedPreflight>>,
    catalog: Catalog,
) -> Outcome<Value> {
    use crate::native::equivalence::proof_receipt;
    let _proofs = proof_receipt::request_scope();
    let previous_hits = proof_receipt::hits();
    let mut result = match tool {
        Tool::Overview => overview::run(args, kernel, retained),
        Tool::AliasCExport => with_args(args, |args| {
            kernel.agent_write(|kernel| case_alias::alias(kernel, args))
        }),
        Tool::Nodes => with_args(args, |args| nodes(args, kernel)),
        Tool::Describe => with_args(args, |args| describe(args, catalog)),
        Tool::InspectCHeader => with_args(args, |args| inspect_c_header(args, kernel)),
        Tool::Apply => with_args(args, |args: Apply| {
            let discarding = args.draft == DraftMode::Discard;
            let edit = |kernel: &mut Kernel| {
                guard_snapshot(kernel, args.revision, args.snapshot_sha256.as_deref())?;
                apply(args, kernel)
            };
            if discarding {
                edit(kernel)
            } else {
                kernel.agent_write(edit)
            }
        }),
        Tool::Deliver => kernel.agent_write(|kernel| delivery::deliver(args, kernel, retained)),
        Tool::Build => with_args(args, |args| {
            kernel.agent_write(|kernel| build(args, kernel))
        }),
        Tool::Verify => with_args(args, |args| match args {
            VerificationRequest::ApiCase { api_case } => api_cases::observe_case(kernel, api_case),
            VerificationRequest::Saved(saved) => verify(kernel, saved),
        }),
        Tool::Review => with_args(args, |args: Review| {
            if args.allow_toolchain_change && args.baseline_evidence.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "allow_toolchain_change requires an approved baseline_evidence file",
                ));
            }
            if args.reuse && args.base_commit.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "review reuse requires a Git base_commit",
                ));
            }
            let baseline = match (args.base.as_deref(), args.base_commit.as_deref()) {
                (Some(name), None) => Baseline::Snapshot(name),
                (None, Some(reference)) => Baseline::Git(reference),
                _ => {
                    return Err(failure(
                        "invalid_arguments",
                        None,
                        "select base or base_commit",
                    ));
                }
            };
            kernel.review(
                baseline,
                args.revision,
                Projection {
                    section: args.section,
                    after: args.after,
                    target: args.target,
                    base_predicate: args.base_predicate,
                    domain: args.domain,
                    compare_baseline: args.compare_baseline,
                    reuse: args.reuse,
                    example_scope: args.example_scope,
                },
                args.baseline_evidence.as_deref(),
                args.allow_toolchain_change,
            )
        }),
        Tool::Recover => with_args(args, |args: Recover| {
            kernel.agent_write(|kernel| {
                let receipt = kernel.recover(
                    args.revision,
                    args.retain_example.as_ref(),
                    args.preserve_reference.as_deref(),
                    args.repair_independent,
                )?;
                Ok(json!(receipt))
            })
        }),
    };
    let hits = proof_receipt::hits() - previous_hits;
    if hits != 0
        && let Ok(Value::Object(response)) = &mut result
        && let Some(approval) = proof_receipt::approval()
    {
        response.insert("reused_solver_checks".into(), json!(hits));
        response.insert("approved_proof_receipt_sha256".into(), json!(approval));
    }
    result
}

fn guard_snapshot(kernel: &Kernel, revision: u32, expected: Option<&str>) -> Outcome<()> {
    let Some(expected) = expected else {
        return Ok(());
    };
    if !is_sha256(expected) {
        return Err(failure(
            "invalid_arguments",
            None,
            "snapshot_sha256 requires a lowercase SHA-256 from overview",
        ));
    }
    kernel.require_revision(revision)?;
    if kernel.snapshot_sha256()? != expected {
        return Err(failure(
            "stale_snapshot",
            None,
            "the current snapshot differs from the inspected base; review overview before retrying",
        ));
    }
    Ok(())
}

fn describe(args: Describe, catalog: Catalog) -> Outcome<Value> {
    let (name, detail) = match args {
        Describe::Edit { edit, field } => return describe_item(SchemaItem::Edit, edit, field),
        Describe::Node { kind, field } => return describe_item(SchemaItem::Node, kind, field),
        Describe::Tool { tool, detail } => (tool, detail),
        Describe::Reference { reference: target } => return reference::describe(&target),
        Describe::Guide { .. } => return Ok(json!({"nodes": catalog::node_guide()})),
    };
    tools(detail.unwrap_or(catalog))
        .as_array()
        .expect("the catalog is an array")
        .iter()
        .find(|tool| tool["name"] == name)
        .cloned()
        .ok_or_else(|| failure("unknown_tool", None, name))
}

fn describe_item(item: SchemaItem, name: String, field: Option<Vec<String>>) -> Outcome<Value> {
    let (selector, unknown_item) = match item {
        SchemaItem::Node => ("kind", "unknown_node_kind"),
        SchemaItem::Edit => ("edit", "unknown_edit"),
    };
    let schema = item.schema(&name, field.as_deref()).map_err(|error| match error {
        SchemaLookupError::UnknownItem => failure(unknown_item, None, &name),
        SchemaLookupError::UnknownField => failure("unknown_schema_field", None,
            "select a nonempty path to a declared object property; describe the enclosing field if it has several forms"),
    })?;
    let mut result = json!({(selector):name});
    if let Some(field) = field {
        result["field"] = json!(field);
        result["fieldSchema"] = schema;
    } else {
        result["inputSchema"] = schema;
    }
    Ok(result)
}

fn with_args<T: serde::de::DeserializeOwned>(
    args: Value,
    handler: impl FnOnce(T) -> Outcome<Value>,
) -> Outcome<Value> {
    if request_shape::has_unsafe_integer(&args) {
        return Err(failure(
            "inexact_json_integer",
            None,
            format!(
                "JSON integers must be within ±{MAX_EXACT_JSON_INTEGER}; use a decimal string for fields that support a wider integer"
            ),
        ));
    }
    let decoded = serde_json::from_value(args)
        .map_err(|error| failure("invalid_arguments", None, error.to_string()))?;
    handler(decoded)
}

fn node_view(node: &Node, file_sizes_only: bool) -> Value {
    let Node::Requirement {
        inputs,
        files,
        streams,
        ..
    } = node
    else {
        return json!(node);
    };
    if !file_sizes_only
        || (files.is_none()
            && streams.is_none()
            && !inputs.iter().any(|input| input.ty().is_borrowed_bytes()))
    {
        return json!(node);
    }
    // Keep requirement metadata on the ordinary serialization path, with
    // fixture contents removed before serialization. Payloads are shared.
    let mut metadata = node.clone();
    let Node::Requirement {
        files: omitted_files,
        streams: omitted_streams,
        inputs: omitted_inputs,
        ..
    } = &mut metadata
    else {
        unreachable!("cloned requirement");
    };
    *omitted_files = None;
    *omitted_streams = None;
    omitted_inputs.clear();
    let mut view = json!(metadata);
    if let Some(files) = files {
        let setup: BTreeMap<_, _> = files
            .setup
            .iter()
            .map(|(name, value)| (name, value.len()))
            .collect();
        let expect: BTreeMap<_, _> = files
            .expect
            .iter()
            .map(|(name, value)| (name, value.as_ref().map(|bytes| bytes.len())))
            .collect();
        view["file_sizes"] = json!({"setup":setup,"expect":expect});
    }
    if let Some(streams) = streams {
        let sizes: BTreeMap<_, _> = streams
            .channels()
            .map(|(stream, expected)| (stream.name(), expected.expected_bytes()))
            .chain(
                streams
                    .stdin
                    .as_ref()
                    .map(|contents| ("stdin", contents.len())),
            )
            .collect();
        view["stream_sizes"] = json!(sizes);
        let projected: Vec<_> = streams
            .channels()
            .filter(|(_, expected)| expected.is_json())
            .map(|(stream, _)| stream.name())
            .collect();
        if !projected.is_empty() {
            view["json_streams"] = json!(projected);
        }
    }
    if !inputs.is_empty() {
        view["inputs"] = json!(
            inputs
                .iter()
                .map(|input| match input {
                    Input::Bytes(bytes) => json!({"byte_count":bytes.len()}),
                    Input::Output { output } if output.expected.is_none() => {
                        json!({"output_bytes":output.initial.len(),"output_checked":false})
                    }
                    Input::Output { output } => json!({"output_bytes":output.initial.len()}),
                    other => json!(other),
                })
                .collect::<Vec<_>>()
        );
    }
    view
}

fn node_row(id: Id, node: &Node, file_sizes_only: bool) -> Value {
    let mut row = json!({"id":id});
    row["node"] = node_view(node, file_sizes_only);
    row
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
    if (args.incoming_context || args.incoming_kind.is_some()) && args.incoming_to.is_none() {
        return Err(failure(
            "invalid_arguments",
            None,
            "incoming_context and incoming_kind require incoming_to",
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
    if args.draft && (args.subtrees.is_some() || paged) {
        return Err(failure(
            "invalid_arguments",
            None,
            "draft node queries need an explicit list of IDs",
        ));
    }
    cursor(args.after)?;
    let graph = if args.draft {
        kernel.draft()?
    } else {
        kernel.committed()
    };
    let read = |id| {
        graph
            .nodes
            .get(&id)
            .ok_or_else(|| failure("missing_node", id, "node does not exist"))
    };
    let mut selected = Vec::with_capacity(args.ids.len());
    for id in args.ids {
        selected.push(node_row(id, read(id)?, args.file_sizes_only));
    }
    let mut incoming = None;
    if let Some(target) = args.incoming_to {
        read(target)?;
        let index = graph.incoming();
        let edges = index.to(target);
        let start = args.after.map_or(0, |after| {
            edges.partition_point(|edge| edge.source <= after)
        });
        let mut neighbors: Vec<_> = edges[start..]
            .iter()
            .filter(|edge| args.incoming_kind.is_none_or(|kind| edge.kind == kind))
            .map(|edge| (edge.source, edge.kind))
            .take(PAGE + 1)
            .collect();
        let next = page(&mut neighbors);
        let sources: Vec<_> = neighbors
            .into_iter()
            .map(|(id, kind)| {
                let mut source = json!({"id":id,"kind":kind});
                if args.incoming_context {
                    source["node"] = node_view(&graph.nodes[&id], args.file_sizes_only);
                    source["parent"] = json!(index.parent(id).map(|parent| {
                        node_row(parent, &graph.nodes[&parent], args.file_sizes_only)
                    }));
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
        Some(subtree_page(
            graph,
            &query,
            items,
            subtree_budget,
            args.file_sizes_only,
        ))
    } else {
        None
    };
    let mut result = json!({"revision":graph.revision,"nodes":selected,"incoming":incoming,"subtree":one_subtree});
    if args.draft {
        result["draft"] = json!(true);
    }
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
            pages.push(subtree_page(
                graph,
                query,
                items,
                limit,
                args.file_sizes_only,
            ));
        }
        result["subtrees"] = json!(pages);
    }
    Ok(result)
}

// A committed subtree has unique IDs. Put the page key first for heap ordering.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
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
    // Keep one additional match to detect a continuation.
    let capacity = budget + 1;
    let mut contained = BinaryHeap::<SubtreeItem>::with_capacity(capacity);
    while let Some((id, parent, depth)) = pending.pop() {
        let node = &graph.nodes[&id];
        if query.after.is_none_or(|after| id > after)
            && query
                .matching
                .as_ref()
                .is_none_or(|matching| matching.includes(node))
        {
            let item = SubtreeItem { id, parent };
            if contained.len() < capacity {
                contained.push(item);
            } else if let Some(mut largest) =
                contained.peek_mut().filter(|largest| item.id < largest.id)
            {
                *largest = item;
            }
        }
        if query.max_depth.is_none_or(|limit| depth < limit) {
            node.children(|child, _| pending.push((child, Some(id), depth + 1)));
        }
    }
    Ok(contained.into_sorted_vec())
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
    file_sizes_only: bool,
) -> Value {
    let next = (contained.len() > page_size).then(|| contained[page_size - 1].id);
    let nodes: Vec<_> = contained
        .into_iter()
        .take(page_size)
        .map(|SubtreeItem { id, parent }| {
            let mut row = node_row(id, &graph.nodes[&id], file_sizes_only);
            if query.matching.is_some() {
                row["parent"] =
                    json!(parent.map(|id| node_row(id, &graph.nodes[&id], file_sizes_only)));
            }
            row
        })
        .collect();
    json!({"root":query.root,"nodes":nodes,"next_after":next})
}

fn request_cursor<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<Id>, D::Error> {
    let Some(id) = Option::<Id>::deserialize(deserializer)? else {
        return Err(serde::de::Error::custom(
            "omit after for the first page. A null next_after ends pagination",
        ));
    };
    Ok(Some(id))
}

fn cursor(after: Option<Id>) -> Outcome<std::ops::Bound<Id>> {
    match after {
        Some(Id(0)) => Err(failure(
            "invalid_arguments",
            None,
            "cursor must be a positive ID",
        )),
        Some(id) => Ok(Excluded(id)),
        None => Ok(Unbounded),
    }
}

fn page<T>(items: &mut Vec<(Id, T)>) -> Option<Id> {
    if items.len() > PAGE {
        items.pop();
        return items.last().map(|(id, _)| *id);
    }
    None
}

fn output_path(kernel: &Kernel, output: &str) -> Outcome<PathBuf> {
    if !request_shape::valid_output_name(output) {
        return Err(failure(
            "invalid_output",
            None,
            "use a new executable filename in the project directory",
        ));
    }
    Ok(kernel.directory().join(output))
}

fn build(args: Build, kernel: &Kernel) -> Outcome<Value> {
    match (args.revision, args.snapshot_sha256.as_deref()) {
        (Some(revision), Some(expected)) => guard_snapshot(kernel, revision, Some(expected))?,
        (Some(revision), None) => kernel.require_revision(revision)?,
        (None, Some(_)) => {
            return Err(failure(
                "invalid_arguments",
                None,
                "snapshot_sha256 requires the revision from overview",
            ));
        }
        (None, None) => {}
    }
    let destination = output_path(kernel, &args.output)?;
    Ok(json!(native::compile(
        kernel.committed(),
        &destination,
        args.artifact
    )?))
}
