//! Prepare release requests and publish their verified results.
mod preflight;
mod selection;

pub(super) use preflight::RetainedPreflight;
use preflight::preflight_requires_session;
use selection::{ReleaseSelection, select_release};

use super::protocol::Request;
use super::{
    DraftMode, MAX_EDITS, ResponseDetail,
    edits::{merge_receipt, public_migration, run_edit_batch, summarize_edit_receipt},
    guard_snapshot, output_path,
    request_shape::{self, EditBatch},
    with_args,
};
use crate::{
    call_policy::CallPolicy,
    digest::is_sha256,
    history::COMMIT_ID_PATTERN,
    identity::{AllocationMode, Tag},
    kernel::{
        CommittedRelease, EditChecks, Kernel, Outcome, ReleaseChecks, VerifiedRelease, failure,
    },
    model::{BYTE_LIMIT, Id},
    native,
    refactor::PublicMigration,
    review::{
        plan::MAX_REQUIREMENT_REVISIONS,
        proofs,
        release_policy::{self, PolicyFile, Preflight, retention_unavailable},
    },
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::path::Path;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct Deliver {
    revision: u32,
    #[serde(default)]
    #[schemars(
        description = "With dry_run, keep one verified candidate and artifact in this MCP connection, including the winner of a host-approved selection."
    )]
    retain_preflight: bool,
    #[schemars(default, schema_with = "request_shape::snapshot_fingerprint")]
    snapshot_sha256: Option<String>,
    call_policy: Option<CallPolicy>,
    public_migration: Option<PublicMigration>,
    #[schemars(with = "Vec<Value>", length(max = MAX_EDITS))]
    edits: Vec<Request>,
    #[schemars(schema_with = "request_shape::schema_for_output_name")]
    output: String,
    #[serde(default)]
    dry_run: bool,
    #[schemars(default, schema_with = "request_shape::sha256_schema")]
    expected_preflight_sha256: Option<String>,
    #[schemars(default, with = "String", length(max = Tag::ENCODED_LEN), regex(pattern = r"^[A-Za-z0-9_-]{21}[AQgw]$"))]
    preflight_allocation_nonce: Option<Tag>,
    #[schemars(default, with = "ReleaseSelection")]
    selection: Option<ReleaseSelection>,
    #[schemars(regex(pattern = COMMIT_ID_PATTERN))]
    preserve_from: Option<String>,
    baseline_evidence: Option<String>,
    allow_toolchain_change: Option<bool>,
    #[schemars(regex(pattern = COMMIT_ID_PATTERN))]
    plan_from: Option<String>,
    #[serde(default)]
    #[schemars(length(max = MAX_REQUIREMENT_REVISIONS), extend("uniqueItems" = true))]
    revise_requirements: Vec<Id>,
    revise_requirements_for: Option<Id>,
    #[schemars(default, with = "native::DeliveryArtifact")]
    artifact: Option<native::DeliveryArtifact>,
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    max_fold_buffer_bytes: Option<u32>,
    fold_lookup_budget_bytes: Option<u32>,
    #[schemars(range(min = 1, max = native::MAX_FOLD_LANES))]
    fold_parallel_lanes: Option<u8>,
    #[serde(default)]
    #[schemars(
        description = "Export evidence for a library. Set artifact to dylib or static_archive if the host policy has not fixed it."
    )]
    export_library_evidence: bool,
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
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct ConfirmPreflight {
    #[schemars(
        schema_with = "request_shape::sha256_schema",
        description = "Send this field alone to publish the retained preflight from this connection."
    )]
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
    expected_preflight_sha256: Option<&'a str>,
    policy: Option<&'a PolicyFile>,
    checks: ReleaseChecks<'a>,
    history_independent: &'a [Id],
    artifact: native::DeliveryArtifact,
    max_fold_buffer_bytes: Option<u32>,
    fold_options: native::FoldOptions,
    export_library_evidence: bool,
}

impl Publication<'_> {
    fn has_approved_plan(&self) -> bool {
        self.policy.is_some() && self.checks.plan.is_some()
    }

    fn policy_sha256(&self) -> Option<&str> {
        self.policy.map(PolicyFile::sha256)
    }

    fn require_current_policy(&self) -> Outcome<()> {
        self.policy.map_or(Ok(()), PolicyFile::require_current)
    }
}

struct ReleaseEdits {
    revision: u32,
    edits: Vec<Request>,
    checks: EditChecks,
    diagnostics: ResponseDetail,
    receipt: ResponseDetail,
}

pub(super) fn deliver(
    args: Value,
    kernel: &mut Kernel,
    retained: Option<&mut Option<RetainedPreflight>>,
) -> Outcome<Value> {
    if args.get("publish_preflight_sha256").is_some() {
        return with_args(args, |request: ConfirmPreflight| {
            RetainedPreflight::confirm(retained, kernel, &request.publish_preflight_sha256)
        });
    }
    let selection_request = (args
        .get("selection")
        .is_some_and(|selection| !selection.is_null())
        && args.get("retain_preflight").and_then(Value::as_bool) == Some(true))
    .then(|| release_policy::request_digest(&args));
    with_args(args, |mut args: Deliver| {
        guard_snapshot(kernel, args.revision, args.snapshot_sha256.as_deref())?;
        let release_policy = release_policy::load()?;
        if let Some(policy) = &release_policy {
            args.apply_release_policy(&policy.fields)?;
        }
        if let Some(digest) = &args.expected_preflight_sha256
            && (args.dry_run || release_policy.is_none() || !is_sha256(digest))
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "use a lowercase SHA-256 from a release preflight to publish under a host release policy",
            ));
        }
        if let Some(message) = request_shape::unbound_preflight_nonce(
            args.preflight_allocation_nonce.is_some(),
            args.expected_preflight_sha256.is_some(),
        ) {
            return Err(failure("invalid_arguments", None, message));
        }
        let artifact = args.artifact.unwrap_or_default();
        let fold_options = native::FoldOptions {
            lookup_budget: args.fold_lookup_budget_bytes,
            max_lanes: args.fold_parallel_lanes,
        };
        if let Some(message) = artifact.fold_limit_error(args.max_fold_buffer_bytes, fold_options) {
            return Err(failure("invalid_arguments", None, message));
        }
        if args.export_library_evidence && !artifact.is_library() {
            return Err(failure(
                "invalid_arguments",
                None,
                "library evidence requires artifact:dylib or artifact:static_archive",
            ));
        }
        let allow_toolchain_change = args.allow_toolchain_change.unwrap_or_default();
        release_policy::validate_baseline(
            args.preserve_from.as_deref(),
            args.baseline_evidence.as_deref(),
            allow_toolchain_change,
        )
        .map_err(|message| failure("invalid_arguments", None, message))?;
        let revisions = release_policy::requirement_revisions(
            &args.revise_requirements,
            args.revise_requirements_for,
            args.preserve_from
                .as_ref()
                .zip(args.plan_from.as_ref())
                .is_some(),
        )
        .map_err(|message| failure("invalid_arguments", None, message))?;
        let path = output_path(kernel, &args.output)?;
        require_output_available(&path)?;
        let edits = ReleaseEdits {
            revision: args.revision,
            checks: EditChecks {
                verify: true,
                reuse: false,
                repair_from_base: false,
                policy: args.call_policy,
                migration: public_migration(args.public_migration, &args.edits),
            },
            diagnostics: args.diagnostics,
            receipt: args.receipt,
            edits: args.edits,
        };
        let policy = release_policy.as_ref().map(|policy| &policy.file);
        let expected_preflight_sha256 = args.expected_preflight_sha256.as_deref();
        let allocation = if expected_preflight_sha256.is_some() {
            AllocationMode::Replay(args.preflight_allocation_nonce)
        } else if args.dry_run && policy.is_some() {
            AllocationMode::Preview
        } else {
            AllocationMode::Fresh
        };
        let publication = Publication {
            path: &path,
            dry_run: args.dry_run,
            expected_preflight_sha256,
            policy,
            checks: ReleaseChecks {
                allocation,
                native_probe: release_policy
                    .as_ref()
                    .and_then(|policy| policy.fields.native_probe.as_ref()),
                native_headers: release_policy
                    .as_ref()
                    .map_or(&[], |policy| policy.fields.native_headers.as_slice()),
                baseline: args.preserve_from.as_deref(),
                baseline_evidence: args.baseline_evidence.as_deref(),
                allow_toolchain_change,
                plan: args.plan_from.as_deref(),
                revise_requirements: &revisions,
                revise_requirements_for: args.revise_requirements_for,
                retain_preflight: args.retain_preflight,
            },
            history_independent: release_policy
                .as_ref()
                .map_or(&[], |policy| policy.fields.history_independent.as_slice()),
            artifact,
            max_fold_buffer_bytes: args.max_fold_buffer_bytes,
            fold_options,
            export_library_evidence: args.export_library_evidence,
        };
        let keep = if args.retain_preflight {
            let slot = retained.ok_or_else(preflight_requires_session)?;
            let retain_native = release_policy
                .as_ref()
                .is_some_and(|policy| policy.fields.retain_native_preflight);
            if !publication.dry_run
                || publication.policy.is_none()
                || publication
                    .checks
                    .native_probe
                    .is_some_and(|probe| !probe.retain_preflight)
                || (!publication.checks.native_headers.is_empty() && !retain_native)
                || !publication.history_independent.is_empty()
                || publication.checks.baseline_evidence.is_some()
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
        EditBatch::Deliver.validate(&edits.edits, &edits.checks)?;
        kernel.begin(edits.revision)?;
        let advance = !edits.edits.is_empty();
        run_edit_batch(
            kernel,
            edits.edits,
            DraftMode::Atomic,
            edits.diagnostics,
            |kernel, response| {
                finish(
                    kernel,
                    &edits.checks,
                    &publication,
                    keep,
                    edits.receipt,
                    advance,
                    response,
                )
            },
        )
    })
}

fn finish(
    kernel: &mut Kernel,
    checks: &EditChecks,
    publication: &Publication<'_>,
    retained: Option<&mut Option<RetainedPreflight>>,
    detail: ResponseDetail,
    advance: bool,
    mut response: Value,
) -> Outcome<Value> {
    let StagedRelease {
        release,
        artifact,
        verified_requirements,
    } = stage_release(kernel, checks, publication, advance)?;
    response["verified_requirements"] = json!(verified_requirements);
    let diff = kernel.diff(None)?;
    match detail {
        ResponseDetail::Full => response["changes"] = json!(diff),
        ResponseDetail::Summary => response["change_counts"] = diff.counts(),
    }
    let preflight = publication
        .policy_sha256()
        .filter(|_| publication.dry_run || publication.expected_preflight_sha256.is_some())
        .map(|policy| {
            kernel.fingerprint_release(
                kernel.draft()?,
                &release,
                policy,
                publication.path,
                &artifact.binary,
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
    publication.require_current_policy()?;
    if let Some(slot) = retained {
        let preflight = preflight.expect("retention requires an approved preflight");
        merge_receipt(&mut response, release.receipt());
        summarize_edit_receipt(detail, &mut response);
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
    artifact.describe_build(publication, &mut response);
    let complete = if publication.dry_run {
        kernel.discard_release_draft()?;
        merge_receipt(&mut response, release.receipt());
        response["revision"] = json!(kernel.committed().revision);
        response["candidate_revision"] = json!(release.receipt().revision);
        artifact.describe_preview(publication.path, release.probe.as_ref(), &mut response);
        true
    } else {
        let (commit, saved) = kernel.commit_release(release)?;
        merge_receipt(&mut response, &commit);
        let placement = artifact.publish(publication.path, publication.policy, &saved);
        artifact.describe_publication(publication.path, placement, &mut response)
    };
    if complete && let Some(preflight) = preflight {
        add_preflight_receipt(&mut response, &preflight);
    }
    summarize_edit_receipt(detail, &mut response);
    Ok(response)
}

fn add_preflight_receipt(response: &mut Value, preflight: &Preflight) {
    response["preflight_sha256"] = json!(preflight.sha256);
    if let Some(nonce) = preflight.preflight_allocation_nonce {
        response["preflight_allocation_nonce"] = json!(nonce);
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
    fn publish<'a>(
        &self,
        path: &Path,
        policy: Option<&PolicyFile>,
        release: &'a CommittedRelease,
    ) -> Outcome<Option<&'a native::release_probe::Receipt>> {
        self.binary
            .publish(path, || policy.map_or(Ok(()), PolicyFile::require_current))?;
        Ok(release.probe())
    }

    fn describe_build(&self, publication: &Publication<'_>, response: &mut Value) {
        if let Some(cap) = publication.max_fold_buffer_bytes {
            response["max_fold_buffer_bytes"] = json!(cap);
        }
        if let Some(lookup) = self.binary.fold_lookup_receipt() {
            response["fold_lookup"] = json!(lookup);
        }
        if let Some(parallel) = self.binary.fold_parallel_receipt() {
            response["fold_parallel"] = json!(parallel);
        }
        if let Some(crc32) = self.binary.crc32_receipt() {
            response["crc32"] = json!(crc32);
        }
        if let Some(plan) = self.binary.crc32_builtin() {
            response["crc32_builtin"] = json!(plan);
        }
        if let Some(digest) = publication.policy_sha256() {
            response["release_policy_sha256"] = json!(digest);
        }
    }

    fn describe_preview(
        &self,
        path: &Path,
        probe: Option<&native::release_probe::Receipt>,
        response: &mut Value,
    ) {
        self.describe_observations(probe, response);
        if let Some(probe) = response.get_mut("native_probe") {
            probe
                .as_object_mut()
                .expect("a probe receipt is an object")
                .remove("event_contract");
        }
        response["artifact"] =
            json!({"status":"verified","output":path,"sha256":self.binary.sha256()});
    }

    fn describe_publication(
        &self,
        path: &Path,
        placement: Outcome<Option<&native::release_probe::Receipt>>,
        response: &mut Value,
    ) -> bool {
        let probe = match placement {
            Ok(probe) => probe,
            Err(diagnostics) => {
                response["artifact"] =
                    json!({"status":"failed","output":path,"diagnostics":diagnostics});
                return false;
            }
        };
        self.describe_observations(probe, response);
        response["artifact"] =
            json!({"status":"published","output":path,"sha256":self.binary.sha256()});
        true
    }

    fn describe_observations(
        &self,
        probe: Option<&native::release_probe::Receipt>,
        response: &mut Value,
    ) {
        if let Some(evidence) = &self.library_evidence {
            response["baseline_evidence"] = json!(evidence);
        }
        if let Some(probe) = probe {
            response["native_probe"] = json!(probe);
        }
    }
}

fn stage_release(
    kernel: &Kernel,
    checks: &EditChecks,
    publication: &Publication<'_>,
    advance: bool,
) -> Outcome<StagedRelease> {
    if publication.checks.retain_preflight {
        let candidate = kernel.draft()?;
        if (candidate.has_native_imports() && publication.checks.native_headers.is_empty())
            || ((!publication.artifact.is_library() || publication.checks.baseline.is_some())
                && native::crc32::may_select(candidate))
            || (native::equivalence::proof_receipt::approval().is_some()
                && proofs::has_checks(candidate))
        {
            return Err(retention_unavailable());
        }
    }
    let (prepared, checked) = kernel.prepare_release(
        checks.policy.as_ref(),
        checks.migration.as_ref(),
        publication.checks,
        advance,
    )?;
    let (verified, binary) = native::verified_artifact(
        checked,
        publication.path,
        publication.artifact,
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
        publication.checks.native_probe,
        publication.history_independent,
    )?;
    binary.require_unchanged()?;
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
