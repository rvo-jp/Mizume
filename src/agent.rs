mod api_usage;
mod case_alias;
mod catalog;
mod preflight;
mod release_selection;

pub(crate) use catalog::{Catalog, tools};
pub(crate) use preflight::RetainedPreflight;

use crate::{
    call_policy::CallPolicy,
    check::MAX_DEPTH,
    diagnostic::{DraftReceipt, summarize_native_failures},
    effects::EffectIndex,
    identity::{AllocationMode, Tag},
    kernel::{EditChecks, Kernel, Outcome, ReleaseChecks, VerifiedRelease, failure},
    model::{BYTE_LIMIT, EdgeKind, FileEffect, Graph, Id, Input, Literal, Node},
    native,
    protocol::{Reply, Request, execute},
    refactor::{IdOrName, PublicMigration, resolve_module},
    review::{
        Baseline, ExampleScope, Projection, Section as ReviewSection,
        plan::MAX_REQUIREMENT_REVISIONS,
        proofs,
        release_policy::retention_unavailable,
        verification::{Verify, add_proof_reuse_counts, verify},
    },
};
use preflight::{preflight_requires_session, require_policy};
use release_selection::{ReleaseSelection, select_release};
use serde::{Deserialize, Serializer, ser::SerializeMap};
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsStr,
    ops::Bound::{Excluded, Unbounded},
    path::{Path, PathBuf},
};

const PAGE: usize = 20;
const MAX_NAMES: usize = 32;
const MAX_NODES: usize = 32;
const MAX_SUBTREES: usize = 8;
const SUBTREE_PAGE: usize = 64;
const MAX_SUBTREE_PAGE: usize = 128;
const OVERVIEW_PARAMETER_BYTES: usize = 2 * 1024;
const OVERVIEW_NODE_BYTES: usize = 12 * 1024;
const MAX_EDITS: usize = 256;
const OUTPUT_NAME_PATTERN: &str = "^[A-Za-z0-9_-][A-Za-z0-9_.-]*$";
const PAGE_CURSOR_DESCRIPTION: &str = "Omit for the first page. Use a positive next_after to continue. A null next_after ends pagination.";

#[derive(Deserialize, PartialEq, Eq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum OverviewView {
    PublicApi,
    PublicCApi,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum VerificationRequest {
    ApiCase { api_case: api_usage::NativeCase },
    Saved(Verify),
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct Overview {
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
    file_effect: Option<FileEffect>,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
    module: Option<IdOrName>,
    #[serde(default)]
    #[schemars(length(max = MAX_NAMES))]
    names: Vec<String>,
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

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Apply {
    revision: u32,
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
    draft: DraftMode,
    #[serde(default)]
    diagnostics: ResponseDetail,
    #[serde(default)]
    receipt: ResponseDetail,
    #[serde(skip)]
    retargeted: Option<native::RetargetedCExamples>,
    edits: Vec<Request>,
}

#[derive(Clone, Copy, Default, Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum ResponseDetail {
    #[default]
    Full,
    Summary,
}

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq)]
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
    #[schemars(regex(pattern = OUTPUT_NAME_PATTERN))]
    output: String,
    #[serde(default)]
    artifact: native::Artifact,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Deliver {
    revision: u32,
    #[serde(default)]
    retain_preflight: bool,
    snapshot_sha256: Option<String>,
    call_policy: Option<CallPolicy>,
    public_migration: Option<PublicMigration>,
    edits: Vec<Request>,
    output: String,
    #[serde(default)]
    dry_run: bool,
    expected_preflight_sha256: Option<String>,
    preflight_allocation_nonce: Option<Tag>,
    selection: Option<ReleaseSelection>,
    preserve_from: Option<String>,
    baseline_evidence: Option<String>,
    allow_toolchain_change: Option<bool>,
    plan_from: Option<String>,
    #[serde(default)]
    revise_requirements: Vec<Id>,
    revise_requirements_for: Option<Id>,
    artifact: Option<native::DeliveryArtifact>,
    max_fold_buffer_bytes: Option<u32>,
    fold_lookup_budget_bytes: Option<u32>,
    fold_parallel_lanes: Option<u8>,
    #[serde(default)]
    export_library_evidence: bool,
    #[serde(default)]
    diagnostics: ResponseDetail,
    #[serde(default)]
    receipt: ResponseDetail,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConfirmPreflight {
    publish_preflight_sha256: String,
}

impl Deliver {
    fn apply_release_policy(
        &mut self,
        policy: &crate::review::release_policy::Policy,
    ) -> Outcome<()> {
        use crate::review::release_policy::{conflict, pin};
        pin(&mut self.artifact, Some(&policy.artifact), "artifact")?;
        pin(
            &mut self.max_fold_buffer_bytes,
            policy.max_fold_buffer_bytes.as_ref(),
            "max_fold_buffer_bytes",
        )?;
        pin(
            &mut self.fold_lookup_budget_bytes,
            policy.fold_lookup_budget_bytes.as_ref(),
            "fold_lookup_budget_bytes",
        )?;
        pin(
            &mut self.fold_parallel_lanes,
            policy.fold_parallel_lanes.as_ref(),
            "fold_parallel_lanes",
        )?;
        pin(
            &mut self.preserve_from,
            policy.preserve_from.as_ref(),
            "preserve_from",
        )?;
        pin(
            &mut self.baseline_evidence,
            policy.baseline_evidence.as_ref(),
            "baseline_evidence",
        )?;
        pin(
            &mut self.allow_toolchain_change,
            Some(&policy.allow_toolchain_change),
            "allow_toolchain_change",
        )?;
        pin(&mut self.plan_from, policy.plan_from.as_ref(), "plan_from")?;
        pin(
            &mut self.revise_requirements_for,
            policy.revise_requirements_for.as_ref(),
            "revise_requirements_for",
        )?;
        if !self.revise_requirements.is_empty() {
            let mut requested = self.revise_requirements.clone();
            let mut expected = policy.revise_requirements.clone();
            requested.sort_unstable();
            expected.sort_unstable();
            if requested != expected {
                return Err(conflict("revise_requirements"));
            }
        }
        self.revise_requirements
            .clone_from(&policy.revise_requirements);
        Ok(())
    }
}

struct Publication<'a> {
    path: &'a Path,
    dry_run: bool,
    retain_preflight: bool,
    expected_preflight_sha256: Option<&'a str>,
    preflight_allocation_nonce: Option<Tag>,
    policy_sha256: Option<&'a str>,
    native_probe: Option<&'a native::release_probe::Approval>,
    native_headers: &'a [native::c_interface::approval::Approval],
    history_independent: &'a [Id],
    preserve_from: Option<&'a str>,
    baseline_evidence: Option<&'a str>,
    allow_toolchain_change: bool,
    plan_from: Option<&'a str>,
    revise_requirements: &'a BTreeSet<Id>,
    revise_requirements_for: Option<Id>,
    artifact: native::DeliveryArtifact,
    max_fold_buffer_bytes: Option<u32>,
    fold_options: native::FoldOptions,
    export_library_evidence: bool,
}

impl Publication<'_> {
    fn allocation_mode(&self) -> AllocationMode {
        if self.expected_preflight_sha256.is_some() {
            AllocationMode::Replay(self.preflight_allocation_nonce)
        } else if self.dry_run && self.policy_sha256.is_some() {
            AllocationMode::Preview
        } else {
            AllocationMode::Fresh
        }
    }

    fn require_current_policy(&self) -> Outcome<()> {
        self.policy_sha256.map_or(Ok(()), require_policy)
    }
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
    expecting = "an empty object or one tool, edit, or kind selector"
)]
enum Describe {
    Edit { edit: String },
    Node { kind: String },
    Tool { tool: Option<String> },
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
    #[schemars(regex(pattern = OUTPUT_NAME_PATTERN))]
    output: String,
    #[schemars(extend("anyOf" = json!([{"pattern":crate::history::COMMIT_ID_PATTERN},{"const":"HEAD"}])))]
    preserve_from: String,
    example_entry: Option<Id>,
}

fn inspect_c_header(args: InspectCHeader, kernel: &Kernel) -> Outcome<Value> {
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
            output_path(kernel, &release.output)?;
            native::shared_library_name(OsStr::new(&release.output))?;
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

pub fn call(
    name: &str,
    args: Value,
    kernel: &mut Kernel,
    retained: Option<&mut Option<RetainedPreflight>>,
) -> Option<Outcome<Value>> {
    use crate::native::equivalence::proof_receipt;
    let _proofs = proof_receipt::request_scope();
    let previous_hits = proof_receipt::hits();
    let selection_request = (name == "deliver"
        && args
            .get("selection")
            .is_some_and(|selection| !selection.is_null())
        && args.get("retain_preflight").and_then(Value::as_bool) == Some(true))
    .then(|| crate::review::release_policy::request_digest(&args));
    let mut result = match name {
        "overview" => with_args(args, |args: Overview| {
            let include_snapshot_sha256 = args.include_snapshot_sha256;
            let mut response = overview(args, kernel)?;
            if include_snapshot_sha256 {
                response["snapshot_sha256"] = json!(kernel.snapshot_sha256()?);
            }
            Ok(response)
        }),
        "alias_c_export" => with_args(args, |args| case_alias::alias(kernel, args)),
        "nodes" => with_args(args, |args| nodes(args, kernel)),
        "describe" => with_args(args, describe),
        "inspect_c_header" => with_args(args, |args| inspect_c_header(args, kernel)),
        "apply" => with_args(args, |args: Apply| {
            guard_snapshot(kernel, args.revision, args.snapshot_sha256.as_deref())?;
            apply(args, kernel, None)
        }),
        "deliver" if args.get("publish_preflight_sha256").is_some() => {
            with_args(args, |request: ConfirmPreflight| {
                RetainedPreflight::confirm(retained, kernel, &request.publish_preflight_sha256)
            })
        }
        "deliver" => with_args(args, |mut args: Deliver| {
            guard_snapshot(kernel, args.revision, args.snapshot_sha256.as_deref())?;
            let release_policy = crate::review::release_policy::load()?;
            if let Some(policy) = &release_policy {
                args.apply_release_policy(&policy.fields)?;
            }
            if let Some(digest) = &args.expected_preflight_sha256
                && (args.dry_run || release_policy.is_none() || !valid_sha256(digest))
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "use a lowercase SHA-256 from a release preflight to publish under a host release policy",
                ));
            }
            if args.preflight_allocation_nonce.is_some() && args.expected_preflight_sha256.is_none()
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "preflight_allocation_nonce requires expected_preflight_sha256",
                ));
            }
            let artifact = args.artifact.unwrap_or_default();
            if !artifact.valid_fold_buffer_cap(args.max_fold_buffer_bytes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "max_fold_buffer_bytes requires an executable and 1 to {BYTE_LIMIT} bytes"
                    ),
                ));
            }
            if !artifact.valid_fold_lookup_budget(args.fold_lookup_budget_bytes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "fold_lookup_budget_bytes requires an executable",
                ));
            }
            if !artifact.valid_fold_parallel_lanes(args.fold_parallel_lanes) {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "fold_parallel_lanes requires an executable and 1 to {} lanes",
                        native::fold_parallel::MAX_LANES
                    ),
                ));
            }
            let allow_toolchain_change = args.allow_toolchain_change.unwrap_or_default();
            if allow_toolchain_change && args.baseline_evidence.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "allow_toolchain_change requires an approved baseline_evidence file",
                ));
            }
            if args.export_library_evidence && !matches!(artifact, native::DeliveryArtifact::Dylib)
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "library evidence requires artifact:dylib",
                ));
            }
            if args.baseline_evidence.is_some() && args.preserve_from.is_none() {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "baseline evidence requires an approved preserve_from commit",
                ));
            }
            let revisions = BTreeSet::from_iter(args.revise_requirements.iter().copied());
            if revisions.len() != args.revise_requirements.len()
                || revisions.len() > MAX_REQUIREMENT_REVISIONS
                || (!revisions.is_empty() && args.revise_requirements_for.is_some())
                || ((!revisions.is_empty() || args.revise_requirements_for.is_some())
                    && (args.preserve_from.is_none() || args.plan_from.is_none()))
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    format!(
                        "with preserve_from and plan_from, choose up to {MAX_REQUIREMENT_REVISIONS} distinct revise_requirements IDs or one revise_requirements_for target"
                    ),
                ));
            }
            let path = output_path(kernel, &args.output)?;
            require_output_available(&path)?;
            let edits = Apply {
                revision: args.revision,
                snapshot_sha256: None,
                call_policy: args.call_policy,
                public_migration: args.public_migration,
                verify: true,
                reuse: false,
                repair_from_base: false,
                draft: DraftMode::Atomic,
                diagnostics: args.diagnostics,
                receipt: args.receipt,
                retargeted: None,
                edits: args.edits,
            };
            let publication = Publication {
                path: &path,
                dry_run: args.dry_run,
                retain_preflight: args.retain_preflight,
                expected_preflight_sha256: args.expected_preflight_sha256.as_deref(),
                preflight_allocation_nonce: args.preflight_allocation_nonce,
                policy_sha256: release_policy.as_ref().map(|policy| policy.sha256.as_str()),
                native_probe: release_policy
                    .as_ref()
                    .and_then(|policy| policy.fields.native_probe.as_ref()),
                native_headers: release_policy
                    .as_ref()
                    .map_or(&[], |policy| policy.fields.native_headers.as_slice()),
                history_independent: release_policy
                    .as_ref()
                    .map_or(&[], |policy| policy.fields.history_independent.as_slice()),
                preserve_from: args.preserve_from.as_deref(),
                baseline_evidence: args.baseline_evidence.as_deref(),
                allow_toolchain_change,
                plan_from: args.plan_from.as_deref(),
                revise_requirements: &revisions,
                revise_requirements_for: args.revise_requirements_for,
                artifact,
                max_fold_buffer_bytes: args.max_fold_buffer_bytes,
                fold_options: native::FoldOptions {
                    lookup_budget: args.fold_lookup_budget_bytes,
                    max_lanes: args.fold_parallel_lanes,
                },
                export_library_evidence: args.export_library_evidence,
            };
            let keep = if args.retain_preflight {
                let slot = retained.ok_or_else(preflight_requires_session)?;
                let retain_native = release_policy
                    .as_ref()
                    .is_some_and(|policy| policy.fields.retain_native_preflight);
                if !publication.dry_run
                    || publication.policy_sha256.is_none()
                    || publication
                        .native_probe
                        .is_some_and(|probe| !probe.retain_preflight)
                    || (!publication.native_headers.is_empty() && !retain_native)
                    || !publication.history_independent.is_empty()
                    || publication.baseline_evidence.is_some()
                {
                    return Err(retention_unavailable());
                }
                Some(slot)
            } else {
                None
            };
            if let Some(selection) = args.selection {
                let retained_selection = keep
                    .map(|slot| {
                        selection_request
                            .as_deref()
                            .map(|hash| (slot, hash))
                            .ok_or_else(|| {
                                failure(
                                    "invalid_arguments",
                                    None,
                                    "send the retained selection as named arguments",
                                )
                            })
                    })
                    .transpose()?;
                return select_release(kernel, edits, publication, selection, retained_selection);
            }
            apply_checked(edits, kernel, Some(publication), keep, |_, _| Ok(()))
        }),
        "build" => with_args(args, |args| build(args, kernel)),
        "verify" => with_args(args, |args| match args {
            VerificationRequest::ApiCase { api_case } => api_usage::observe_case(kernel, api_case),
            VerificationRequest::Saved(saved) => verify(kernel, saved),
        }),
        "review" => with_args(args, |args: Review| {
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
                    compare_baseline: args.compare_baseline,
                    reuse: args.reuse,
                    example_scope: args.example_scope,
                },
                args.baseline_evidence.as_deref(),
                args.allow_toolchain_change,
            )
        }),
        "recover" => with_args(args, |args: Recover| {
            let receipt = kernel.recover(
                args.revision,
                args.retain_example.as_ref(),
                args.preserve_reference.as_deref(),
                args.repair_independent,
            )?;
            Ok(json!(receipt))
        }),
        _ => return None,
    };
    let hits = proof_receipt::hits() - previous_hits;
    if hits != 0
        && let Ok(Value::Object(response)) = &mut result
        && let Some(approval) = proof_receipt::approval()
    {
        response.insert("reused_solver_checks".into(), json!(hits));
        response.insert("approved_proof_receipt_sha256".into(), json!(approval));
    }
    Some(result)
}

fn valid_sha256(digest: &str) -> bool {
    digest.len() == 64
        && digest
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn guard_snapshot(kernel: &Kernel, revision: u32, expected: Option<&str>) -> Outcome<()> {
    let Some(expected) = expected else {
        return Ok(());
    };
    if !valid_sha256(expected) {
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

fn describe(args: Describe) -> Outcome<Value> {
    let name = match args {
        Describe::Edit { edit } => {
            let schema = catalog::item_schema("op", &edit)
                .ok_or_else(|| failure("unknown_edit", None, edit.clone()))?;
            return Ok(json!({"edit":edit,"inputSchema":schema}));
        }
        Describe::Node { kind } => {
            let schema = catalog::item_schema("kind", &kind)
                .ok_or_else(|| failure("unknown_node_kind", None, kind.clone()))?;
            return Ok(json!({"kind":kind,"inputSchema":schema}));
        }
        Describe::Tool { tool: Some(name) } => name,
        Describe::Tool { tool: None } => return Ok(json!({"nodes": catalog::node_guide()})),
    };
    let mut catalog = tools(Catalog::Full);
    let tool = catalog
        .as_array_mut()
        .expect("the catalog is an array")
        .iter_mut()
        .find(|tool| tool["name"] == name)
        .ok_or_else(|| failure("unknown_tool", None, name.clone()))?;
    Ok(std::mem::take(tool))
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
            .then(|| EffectIndex::build(graph, args.include_file_paths));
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
        if let Some(index) = &effects {
            summary["file_effects"] = json!(index.report(function));
            if let Some(paths) = &index.paths {
                summary["file_paths"] = json!({
                    "read":paths.page(function, FileEffect::Read),
                    "write":paths.page(function, FileEffect::Write),
                });
            }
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
            } if roots_only => json!({
                "id":id,"kind":"module","name":name,"function_count":functions.len(),
                "export_count":exports.len()
            }),
            Node::RecordType { name, fields } if roots_only => json!({
                "id":id,"kind":"record_type","name":name,"field_count":fields.len()
            }),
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
    if args.case_decision || args.for_call.is_some() {
        let mut missing = names.clone();
        let candidates: Vec<_> = graph
            .nodes
            .iter()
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
    let mut roots: Vec<_> = graph
        .nodes
        .range_from(after)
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
        let mut budget = OVERVIEW_PARAMETER_BYTES;
        for (id, summary) in &mut roots {
            let Node::Function { params, .. } = &graph.nodes[id] else {
                continue;
            };
            if let Some((parameters, bytes)) = overview_parameters(graph, params, budget) {
                summary["parameters"] = Value::Array(parameters);
                budget -= bytes;
            }
        }
    }
    result["roots"] = Value::Array(roots.into_iter().map(|(_, root)| root).collect());
    if args.include_node_guide {
        result["node_guide"] = json!(catalog::node_guide());
    }
    Ok(result)
}

fn overview_parameters(graph: &Graph, params: &[Id], budget: usize) -> Option<(Vec<Value>, usize)> {
    let mut bytes = b",\"parameters\":[]".len();
    if bytes > budget {
        return None;
    }
    let mut parameters = Vec::new();
    for id in params {
        let Node::Parameter { name, ty } = &graph.nodes[id] else {
            unreachable!("a committed function has only parameter nodes in params");
        };
        if name.len() > budget - bytes {
            return None;
        }
        let parameter = json!({"name":name,"type":ty});
        bytes += parameter.to_string().len() + usize::from(!parameters.is_empty());
        if bytes > budget {
            return None;
        }
        parameters.push(parameter);
    }
    Some((parameters, bytes))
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

fn node_view(node: &Node, file_sizes_only: bool) -> Value {
    let Node::Requirement { inputs, files, .. } = node else {
        return json!(node);
    };
    if !file_sizes_only
        || (files.is_none() && !inputs.iter().any(|input| input.ty().is_borrowed_bytes()))
    {
        return json!(node);
    }
    // Keep requirement metadata on the ordinary serialization path, with
    // fixture contents removed before serialization. Payloads are shared.
    let mut metadata = node.clone();
    let Node::Requirement {
        files: omitted_files,
        inputs: omitted_inputs,
        ..
    } = &mut metadata
    else {
        unreachable!("cloned requirement");
    };
    *omitted_files = None;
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

fn apply(args: Apply, kernel: &mut Kernel, publication: Option<Publication<'_>>) -> Outcome<Value> {
    apply_checked(args, kernel, publication, None, |_, _| Ok(()))
}

fn apply_checked(
    args: Apply,
    kernel: &mut Kernel,
    publication: Option<Publication<'_>>,
    retained: Option<&mut Option<RetainedPreflight>>,
    check: impl FnOnce(&Kernel, &mut Value) -> Outcome<()>,
) -> Outcome<Value> {
    let mode = args.draft;
    if matches!(mode, DraftMode::Resume | DraftMode::Discard)
        && (args.verify
            || args.reuse
            || args.repair_from_base
            || args.call_policy.is_some()
            || args.public_migration.is_some())
    {
        return Err(failure(
            "invalid_arguments",
            None,
            "a held draft uses the checks provided with its initial edit",
        ));
    }
    if mode == DraftMode::Discard {
        if !args.edits.is_empty() {
            return Err(failure(
                "invalid_edit_count",
                None,
                "discard requires an empty edit list",
            ));
        }
        kernel.resume_checks(args.revision)?;
        kernel.rollback()?;
        return Ok(json!({"revision":args.revision,"discarded":true}));
    }
    let edits_empty = args.edits.is_empty();
    if (edits_empty && publication.is_none() && mode != DraftMode::Resume)
        || args.edits.len() > MAX_EDITS
    {
        return Err(failure(
            "invalid_edit_count",
            None,
            format!("send 1 to {MAX_EDITS} edits"),
        ));
    }
    if args
        .edits
        .iter()
        .any(|edit| matches!(edit, Request::PlanCBytePipeline(_)))
        && (args.edits.len() != 1
            || publication.is_some()
            || mode != DraftMode::Atomic
            || args.verify)
    {
        return Err(failure(
            "invalid_pipeline_plan",
            None,
            "prepare a byte pipeline plan as a sole apply edit, then approve it before delivery",
        ));
    }
    let completes_with_examples = args.edits.split_last().is_some_and(|(last, preceding)| {
        let function = match last {
            Request::CompleteCall { function, .. } | Request::CompleteAffine { function, .. } => {
                *function
            }
            Request::CompleteIntegerHoles(spec) => spec.function,
            _ => return false,
        };
        preceding
            .iter()
            .all(|edit| is_direct_acceptance_example(edit, function))
    });
    let restores_fields = matches!(args.edits.as_slice(), [Request::RestoreResultFields { .. }]);
    let verified_edit = restores_fields
        || completes_with_examples
        || matches!(
            args.edits.as_slice(),
            [Request::RepairLiteral {}
                | Request::RepairFromSnapshot { .. }
                | Request::MergeLiterals { .. }
                | Request::CompleteDispatch { .. }
                | Request::CompleteIntegerHoles(_)]
        );
    if verified_edit && mode != DraftMode::Atomic {
        return Err(failure(
            "invalid_arguments",
            None,
            "a verified repair or merge runs as a standalone atomic edit",
        ));
    }
    if args.reuse && (!args.verify || verified_edit) {
        return Err(failure(
            "invalid_arguments",
            None,
            "reuse requires verify:true on ordinary structural edits",
        ));
    }
    if args.repair_from_base && (!args.verify || verified_edit) {
        return Err(failure(
            "invalid_arguments",
            None,
            "repair_from_base requires verify:true on ordinary structural edits",
        ));
    }
    for (index, edit) in args.edits.iter().enumerate() {
        if !verified_edit
            && !matches!(
                edit,
                Request::Insert { .. }
                    | Request::Replace { .. }
                    | Request::Remove { .. }
                    | Request::SetEntry { .. }
                    | Request::SetRequirementRetained { .. }
                    | Request::ExportFunction { .. }
                    | Request::DeriveExample(_)
                    | Request::DeriveCompatibilityPredicate(_)
                    | Request::InheritReferenceExamples(_)
                    | Request::EnforceFilePolicy { .. }
                    | Request::EnforceCallScope { .. }
                    | Request::EnforceParameterFlow { .. }
                    | Request::ImplementDelegation { .. }
                    | Request::ImplementFileReductions(_)
                    | Request::ExtractParameter { .. }
                    | Request::PropagateParameter(_)
                    | Request::ChangeCallArgument(_)
                    | Request::IntroduceVariant(_)
                    | Request::PackParameters(_)
                    | Request::ExposeReturnDetails(_)
                    | Request::BindCArgument(_)
                    | Request::InheritCExamples { .. }
                    | Request::ImportCHeader { .. }
                    | Request::UpdateNativeArchive { .. }
                    | Request::ExportCHeader { .. }
                    | Request::DeclareCContracts { .. }
                    | Request::RetainCObservations { .. }
                    | Request::ExportCBytePipelines(_)
                    | Request::PlanCBytePipeline(_)
            )
        {
            let mut diagnostics = failure(
                "invalid_edit",
                None,
                "expected a supported structural edit or a sole verified synthesis, repair, or merge edit; see describe for the complete schema",
            );
            diagnostics[0].edit = Some(index);
            return Err(diagnostics);
        }
    }
    let checks = if mode == DraftMode::Resume {
        kernel.resume_checks(args.revision)?
    } else {
        let checks = EditChecks {
            verify: args.verify,
            reuse: args.reuse,
            repair_from_base: args.repair_from_base,
            policy: args.call_policy,
            migration: args
                .public_migration
                .or_else(|| match args.edits.as_slice() {
                    [Request::IntroduceVariant(spec)] => Some(spec.clone()),
                    _ => None,
                }),
        };
        if mode == DraftMode::Keep {
            kernel.begin_held(args.revision, checks.clone())?;
        } else {
            kernel.begin(args.revision)?;
        }
        checks
    };
    let mut applied = 0;
    let mut result = (|| {
        let mut response = json!({});
        let mut inserted = Vec::new();
        let mut refactorings = Vec::new();
        for (index, edit) in args.edits.into_iter().enumerate() {
            match execute(edit, kernel) {
                Ok(result) => {
                    applied += 1;
                    let summary = match result {
                        Reply::Inserted { id } => {
                            inserted.push(json!({"edit":index,"id":id}));
                            None
                        }
                        Reply::BoundArgument(report) => {
                            inserted.push(json!({"edit":index,"id":report.id}));
                            (report.inherited_examples.is_some()
                                || report.delegation_requirement.is_some())
                            .then(|| json!(report))
                        }
                        Reply::Refactoring(report) => Some(report),
                        Reply::VerifiedEdit(report) => {
                            response = report;
                            None
                        }
                        Reply::Empty {} => None,
                        Reply::Query(_) => unreachable!("edit batch only executes edits"),
                    };
                    if let Some(mut summary) = summary {
                        summary["edit"] = json!(index);
                        refactorings.push(summary);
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
        response["inserted"] = json!(inserted);
        if !refactorings.is_empty() {
            response["refactorings"] = json!(refactorings);
        }
        let (commit, staged) = if let Some(publication) = &publication {
            let StagedRelease {
                release,
                artifact,
                verified_requirements,
            } = stage_release(kernel, &checks, publication, !edits_empty)?;
            response["verified_requirements"] = json!(verified_requirements);
            let diff = kernel.diff(None)?;
            match args.receipt {
                ResponseDetail::Full => response["changes"] = json!(diff),
                ResponseDetail::Summary => response["change_counts"] = diff.counts(),
            }
            let preflight = publication
                .policy_sha256
                .filter(|_| publication.dry_run || publication.expected_preflight_sha256.is_some())
                .map(|policy| {
                    let digest = release.probe.as_ref().map_or_else(
                        || artifact.binary.sha256(),
                        |probe| Ok(probe.artifact_sha256.clone()),
                    )?;
                    kernel.fingerprint_release(
                        kernel.draft()?,
                        &release,
                        policy,
                        publication.path,
                        digest,
                    )
                })
                .transpose()?;
            if let Some(expected) = publication.expected_preflight_sha256
                && preflight
                    .as_ref()
                    .is_none_or(|actual| actual.sha256 != expected)
            {
                return Err(failure(
                    "release_preflight_changed",
                    None,
                    "the program, release policy, output name, or artifact changed; preflight the current candidate again",
                ));
            }
            check(kernel, &mut response)?;
            publication.require_current_policy()?;
            if let Some(slot) = retained {
                let preflight = preflight.expect("retention requires an approved preflight");
                merge_commit_receipt(&mut response, release.receipt());
                summarize_edit_receipt(args.receipt, &mut response);
                let draft = kernel.detach_release_draft()?;
                return Ok(RetainedPreflight::record(
                    slot,
                    publication,
                    draft,
                    release,
                    artifact,
                    preflight,
                    response,
                ));
            }
            let (commit, probe) = kernel.finish_release(release, publication.dry_run)?;
            (commit, Some((publication, artifact, probe, preflight)))
        } else {
            let observations = if restores_fields || (checks.verify && !verified_edit) {
                Some(verify_edits(
                    kernel,
                    &checks,
                    &mut response,
                    args.retargeted.as_ref(),
                )?)
            } else {
                None
            };
            let verified_proofs = if checks.verify || verified_edit {
                kernel.verify_draft_proofs(checks.reuse && !verified_edit)?
            } else {
                proofs::Verified::default()
            };
            check(kernel, &mut response)?;
            let mut commit = kernel.commit(checks.policy.as_ref(), checks.migration.as_ref())?;
            commit.proofs = verified_proofs;
            if let Some(observations) = observations {
                kernel.remember_verification(observations);
            }
            (commit, None)
        };
        merge_commit_receipt(&mut response, &commit);
        let dry_run = publication.as_ref().is_some_and(|release| release.dry_run);
        if dry_run {
            response["revision"] = json!(args.revision);
            response["candidate_revision"] = json!(commit.revision);
        }
        if checks.reuse {
            add_proof_reuse_counts(
                &mut response,
                commit.proofs.reused_result_equivalence,
                commit.proofs.reused_postconditions,
            );
        }
        if let Some((publication, artifact, probe, preflight)) = staged {
            if artifact.report(
                publication,
                probe.as_ref(),
                preflight
                    .as_ref()
                    .map(|value| value.artifact_sha256.as_str()),
                &mut response,
            ) && let Some(preflight) = preflight
            {
                add_preflight_receipt(&mut response, &preflight);
            }
        }
        summarize_edit_receipt(args.receipt, &mut response);
        Ok(response)
    })();
    if let Err(diagnostics) = &mut result {
        if mode == DraftMode::Atomic {
            kernel.rollback().expect("failed apply retains its draft");
        } else if let Some(first) = diagnostics.first_mut() {
            let draft = kernel.draft().expect("failed apply retains its draft");
            first.draft = Some(DraftReceipt {
                revision: args.revision,
                next_id: draft.next_id,
                applied_edits: applied,
            });
        }
        if matches!(args.diagnostics, ResponseDetail::Summary) {
            summarize_native_failures(diagnostics);
        }
    }
    result
}

fn merge_commit_receipt(response: &mut Value, commit: &crate::kernel::Commit) {
    response
        .as_object_mut()
        .expect("edit receipt is an object")
        .append(json!(commit).as_object_mut().expect("commit is an object"));
}

fn add_preflight_receipt(
    response: &mut Value,
    preflight: &crate::review::release_policy::Preflight,
) {
    response["preflight_sha256"] = json!(preflight.sha256);
    if let Some(nonce) = preflight.preflight_allocation_nonce {
        response["preflight_allocation_nonce"] = json!(nonce);
    }
}

fn summarize_edit_receipt(detail: ResponseDetail, response: &mut Value) {
    if matches!(detail, ResponseDetail::Summary) {
        for (requirements, count) in [
            ("verified_requirements", "verified_requirements_count"),
            (
                "verified_result_equivalence",
                "verified_result_equivalence_count",
            ),
            ("verified_postconditions", "verified_postconditions_count"),
        ] {
            if let Some(confirmed) = response.as_object_mut().unwrap().remove(requirements) {
                response[count] = json!(
                    confirmed
                        .as_array()
                        .expect("verified requirements are IDs")
                        .len()
                );
            }
        }
    }
}

struct StagedRelease {
    release: VerifiedRelease,
    artifact: ReleaseArtifact,
    verified_requirements: Vec<Id>,
}

struct ReleaseArtifact {
    binary: native::VerifiedArtifact,
    library_evidence: Option<crate::review::evidence::Evidence>,
}

impl ReleaseArtifact {
    fn publish(&self, path: &Path, digest: Option<&str>, response: &mut Value) -> bool {
        if let Err(diagnostics) = self.binary.publish(path, digest) {
            response["artifact"] =
                json!({"status":"failed","output":path,"diagnostics":diagnostics});
            return false;
        }
        true
    }

    fn report(
        &self,
        publication: &Publication<'_>,
        probe: Option<&native::release_probe::Receipt>,
        reported_sha256: Option<&str>,
        response: &mut Value,
    ) -> bool {
        if let Some(cap) = publication.max_fold_buffer_bytes {
            response["max_fold_buffer_bytes"] = json!(cap);
        }
        if let Some(lookup) = self.binary.fold_lookup_receipt() {
            response["fold_lookup"] = json!(lookup);
        }
        if let Some(parallel) = self.binary.fold_parallel_receipt() {
            response["fold_parallel"] = json!(parallel);
        }
        if let Some(digest) = publication.policy_sha256 {
            response["release_policy_sha256"] = json!(digest);
        }

        let path = publication.path;
        // The graph has already been committed. A conflicting output must not undo it.
        if !publication.dry_run {
            let digest =
                reported_sha256.or_else(|| probe.map(|probe| probe.artifact_sha256.as_str()));
            if !self.publish(path, digest, response) {
                return false;
            }
        }
        if let Some(evidence) = &self.library_evidence {
            response["baseline_evidence"] = json!(evidence);
        }
        if let Some(probe) = probe {
            let mut receipt = json!(probe);
            if publication.dry_run {
                receipt.as_object_mut().unwrap().remove("event_contract");
            }
            response["native_probe"] = receipt;
        }
        let status = if publication.dry_run {
            "verified"
        } else {
            "published"
        };
        response["artifact"] = json!({"status":status,"output":path});
        if let Some(digest) = reported_sha256 {
            response["artifact"]["sha256"] = json!(digest);
        }
        true
    }
}

fn stage_release(
    kernel: &Kernel,
    checks: &EditChecks,
    publication: &Publication<'_>,
    advance: bool,
) -> Outcome<StagedRelease> {
    if publication.retain_preflight {
        let candidate = kernel.draft()?;
        if (candidate.has_native_imports() && publication.native_headers.is_empty())
            || (native::equivalence::proof_receipt::approval().is_some()
                && proofs::has_checks(candidate))
        {
            return Err(retention_unavailable());
        }
    }
    let (prepared, checked) = kernel.prepare_release(
        checks.policy.as_ref(),
        checks.migration.as_ref(),
        ReleaseChecks {
            allocation: publication.allocation_mode(),
            native_headers: publication.native_headers,
            native_probe: publication.native_probe,
            baseline: publication.preserve_from,
            baseline_evidence: publication.baseline_evidence,
            allow_toolchain_change: publication.allow_toolchain_change,
            plan: publication.plan_from,
            revise_requirements: publication.revise_requirements,
            revise_requirements_for: publication.revise_requirements_for,
            retain_preflight: publication.retain_preflight,
        },
        advance,
    )?;
    let (verified, binary) = native::verified_artifact(
        checked,
        publication.path,
        publication.artifact,
        publication.export_library_evidence,
        publication.max_fold_buffer_bytes,
        publication.fold_options,
    )?;
    let library_evidence = publication
        .export_library_evidence
        .then(|| kernel.release_library_evidence(&prepared, &binary))
        .transpose()?;
    let release = kernel.verify_release(
        prepared,
        &binary,
        &verified,
        publication.native_probe,
        publication.history_independent,
    )?;
    Ok(StagedRelease {
        release,
        artifact: ReleaseArtifact {
            binary,
            library_evidence,
        },
        verified_requirements: verified.native,
    })
}

fn require_output_available(path: &Path) -> Outcome<()> {
    match std::fs::symlink_metadata(path) {
        Ok(_) => Err(failure(
            "output_exists",
            None,
            "choose a new executable filename",
        )),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(failure("output_failed", None, error.to_string())),
    }
}

fn output_path(kernel: &Kernel, output: &str) -> Outcome<PathBuf> {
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
    Ok(kernel.directory().join(output))
}

fn is_direct_acceptance_example(edit: &Request, target: Id) -> bool {
    match edit {
        Request::DeriveExample(spec) => spec.retained_direct_for(target),
        Request::Insert {
            node:
                Node::Requirement {
                    targets,
                    retained: true,
                    expected_result: Some(_),
                    substitute: None,
                    ..
                },
        } => targets.as_slice() == [target],
        _ => false,
    }
}

fn verify_edits(
    kernel: &mut Kernel,
    checks: &EditChecks,
    response: &mut Value,
    retargeted: Option<&native::RetargetedCExamples>,
) -> Outcome<native::Observations> {
    let mut report = kernel.verify_graph(kernel.draft()?, checks.reuse, retargeted)?;
    let mut passed = report.passed_requirements_with_proofs(proofs::has_checks(kernel.draft()?));
    if let Err(diagnostics) = &mut passed
        && checks.repair_from_base
    {
        let base = kernel.committed();
        let (repair, _) =
            native::snapshot_repair::propose_from_base(kernel.draft()?, base, &report).map_err(
                |details| {
                    let mut combined = std::mem::take(diagnostics);
                    combined.extend(details);
                    combined
                },
            )?;
        let restorations: Vec<_> = repair
            .nodes()
            .iter()
            .map(|&id| (id, base.nodes[&id].clone()))
            .collect();
        drop(report);
        for (id, restored) in restorations {
            kernel.replace(id, restored)?;
        }
        report = kernel.verify_graph(kernel.draft()?, checks.reuse, retargeted)?;
        passed = report.passed_requirements();
        response["snapshot_repair"] = json!(repair);
    }
    response["verified_requirements"] = json!(passed?);
    if retargeted.is_some() {
        response["verified_alias_examples_count"] = json!(report.retargeted_check_count());
    }
    if !report.pending_file_effects.is_empty() {
        response["pending_file_effects"] = json!(report.pending_file_effects);
    }
    if !report.pending_delegations.is_empty() {
        response["pending_delegations"] = json!(report.pending_delegations);
    }
    if checks.reuse {
        report.add_reuse_counts(response);
    }
    Ok(report.into_observations())
}

fn build(args: Build, kernel: &Kernel) -> Outcome<Value> {
    let destination = output_path(kernel, &args.output)?;
    let graph = kernel.committed();
    native::compile(graph, &destination, args.artifact)?;
    Ok(json!({"revision":graph.revision,"output":destination}))
}
