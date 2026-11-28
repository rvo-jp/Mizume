//! Enforce publication conditions provided by the release environment.
use crate::{
    history::valid_oid,
    identity::Tag,
    kernel::{Outcome, failure},
    model::{BYTE_LIMIT, Graph, Id},
    native::{DeliveryArtifact, MAX_HISTORY_EXPORTS, c_interface::approval, release_probe},
    store::fingerprint,
};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    env,
    ffi::OsStr,
    fs::{self, File},
    io::Read,
};

const MAX_POLICY_BYTES: u64 = 16 * 1024;

pub(crate) struct Loaded {
    pub(crate) fields: Policy,
    pub(crate) sha256: String,
}

pub(crate) struct Preflight {
    pub(crate) sha256: String,
    pub(crate) artifact_sha256: String,
    pub(crate) preflight_allocation_nonce: Option<Tag>,
}

impl Preflight {
    pub(crate) fn new(
        base: &Graph,
        candidate: &Graph,
        approval_sha256: &str,
        output_name: &OsStr,
        artifact_sha256: String,
        preflight_allocation_nonce: Option<Tag>,
    ) -> Outcome<Self> {
        let graph_sha256 = |graph| {
            fingerprint(graph)
                .map_err(|error| failure("release_fingerprint_failed", None, error.to_string()))
        };
        let mut digest = Sha256::new();
        digest.update(b"mizume-release-preflight-v2\n");
        for part in [graph_sha256(base)?, graph_sha256(candidate)?] {
            digest.update(part);
        }
        digest.update(approval_sha256);
        digest.update(&artifact_sha256);
        digest.update(output_name.as_encoded_bytes());
        Ok(Self {
            sha256: format!("{:x}", digest.finalize()),
            artifact_sha256,
            preflight_allocation_nonce,
        })
    }
    pub(crate) fn with_selection(
        mut self,
        arguments: &str,
        comparison: &serde_json::Value,
    ) -> Self {
        let mut digest = Sha256::new();
        digest.update(b"mizume-selected-release-preflight-v1\n");
        digest.update(&self.sha256);
        digest.update(arguments);
        digest.update(comparison.to_string());
        self.sha256 = format!("{:x}", digest.finalize());
        self
    }
}

pub(crate) fn request_digest(args: &serde_json::Value) -> String {
    format!("{:x}", Sha256::digest(args.to_string()))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Policy {
    format: u32,
    pub(crate) artifact: DeliveryArtifact,
    pub(crate) max_fold_buffer_bytes: Option<u32>,
    pub(crate) fold_lookup_budget_bytes: Option<u32>,
    pub(crate) fold_parallel_lanes: Option<u8>,
    pub(crate) preserve_from: Option<String>,
    pub(crate) baseline_evidence: Option<String>,
    #[serde(default)]
    pub(crate) allow_toolchain_change: bool,
    pub(crate) plan_from: Option<String>,
    #[serde(default)]
    pub(crate) revise_requirements: Vec<Id>,
    pub(crate) revise_requirements_for: Option<Id>,
    pub(crate) native_probe: Option<release_probe::Approval>,
    #[serde(default)]
    pub(crate) native_headers: Vec<approval::Approval>,
    #[serde(default)]
    pub(crate) retain_native_preflight: bool,
    #[serde(default)]
    pub(crate) history_independent: Vec<Id>,
}

pub(crate) fn load() -> Outcome<Option<Loaded>> {
    let Some(path) = env::var_os("MIZUME_RELEASE_POLICY") else {
        return Ok(None);
    };
    let open_error = |error: std::io::Error| invalid(error.to_string());
    if !fs::metadata(&path).map_err(open_error)?.is_file() {
        return Err(invalid("select a regular release policy JSON file"));
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(open_error)?
        .take(MAX_POLICY_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(open_error)?;
    if bytes.len() as u64 > MAX_POLICY_BYTES {
        return Err(invalid("the release policy must fit in 16 KiB"));
    }
    let fields: Policy =
        serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))?;
    fields.validate()?;
    Ok(Some(Loaded {
        fields,
        sha256: format!("{:x}", Sha256::digest(bytes)),
    }))
}

impl Policy {
    fn validate(&self) -> Outcome<()> {
        if self.format != 1
            || (self.preserve_from.is_none()
                && self.plan_from.is_none()
                && self.native_probe.is_none()
                && self.native_headers.is_empty()
                && self.max_fold_buffer_bytes.is_none()
                && self.fold_lookup_budget_bytes.is_none()
                && self.fold_parallel_lanes.is_none())
        {
            return Err(invalid(
                "use format 1 with an approved baseline, plan, native probe, header list, or fold resource limits",
            ));
        }
        if !self
            .artifact
            .valid_fold_buffer_cap(self.max_fold_buffer_bytes)
        {
            return Err(invalid(format!(
                "max_fold_buffer_bytes requires an executable and 1 to {BYTE_LIMIT} bytes"
            )));
        }
        if !self
            .artifact
            .valid_fold_lookup_budget(self.fold_lookup_budget_bytes)
        {
            return Err(invalid("fold_lookup_budget_bytes requires an executable"));
        }
        if !self
            .artifact
            .valid_fold_parallel_lanes(self.fold_parallel_lanes)
        {
            return Err(invalid(format!(
                "fold_parallel_lanes requires an executable and 1 to {} lanes",
                crate::native::fold_parallel::MAX_LANES
            )));
        }
        if [&self.preserve_from, &self.plan_from]
            .iter()
            .filter_map(|commit| commit.as_deref())
            .any(|commit| !valid_oid(commit))
        {
            return Err(invalid("pinned approvals need full Git commit IDs"));
        }
        if self.baseline_evidence.is_some() && self.preserve_from.is_none()
            || self.allow_toolchain_change && self.baseline_evidence.is_none()
        {
            return Err(invalid(
                "a pinned observation file needs a baseline approval, and a toolchain change needs that file",
            ));
        }
        if self
            .native_probe
            .as_ref()
            .is_some_and(|probe| !probe.valid())
        {
            return Err(invalid(
                "choose absolute paths and lowercase SHA-256 values for approved probe executables",
            ));
        }
        if self
            .native_probe
            .as_ref()
            .is_some_and(|probe| !probe.valid_events())
        {
            return Err(invalid(
                "provide valid event traces and views before requesting an event contract export",
            ));
        }
        if self
            .native_probe
            .as_ref()
            .is_some_and(|probe| !probe.valid_coverage())
        {
            return Err(invalid(
                "select one C resource, import, or module for export coverage before following exports",
            ));
        }
        if self
            .native_probe
            .as_ref()
            .is_some_and(|probe| probe.uses_export_coverage())
            && (self.artifact != DeliveryArtifact::Dylib || self.preserve_from.is_none())
        {
            return Err(invalid(
                "C export probe coverage requires a shared library and an approved baseline",
            ));
        }
        if self.preserve_from.is_none()
            && self
                .native_probe
                .as_ref()
                .is_some_and(|probe| probe.preserves_events())
        {
            return Err(invalid(
                "preserving event views requires an approved Git baseline",
            ));
        }
        if self
            .native_probe
            .as_ref()
            .is_some_and(|probe| !probe.valid_partitions(self.preserve_from.is_some()))
        {
            return Err(invalid(
                "partition observations require a JSON file at the approved Git baseline",
            ));
        }
        if !approval::valid(
            &self.native_headers,
            self.artifact == DeliveryArtifact::Dylib,
        ) {
            return Err(invalid(
                "pin distinct archives with approved header files and valid, unique result sources for shared-library exports",
            ));
        }
        if self.retain_native_preflight && self.native_headers.is_empty() {
            return Err(invalid(
                "retaining a native preflight requires approved static archives and headers",
            ));
        }
        let histories = BTreeSet::from_iter(self.history_independent.iter().copied());
        if !histories.is_empty()
            && (self.artifact != DeliveryArtifact::Dylib
                || self.preserve_from.is_none()
                || histories.contains(&Id(0))
                || histories.len() != self.history_independent.len()
                || histories.len() > MAX_HISTORY_EXPORTS)
        {
            return Err(invalid(
                "history_independent requires an approved baseline and up to eight distinct C export IDs",
            ));
        }
        let revisions: BTreeSet<_> = self.revise_requirements.iter().copied().collect();
        if revisions.len() != self.revise_requirements.len()
            || revisions.len() > super::plan::MAX_REQUIREMENT_REVISIONS
            || revisions.contains(&Id(0))
            || self.revise_requirements_for == Some(Id(0))
            || (!revisions.is_empty() && self.revise_requirements_for.is_some())
            || ((!revisions.is_empty() || self.revise_requirements_for.is_some())
                && (self.preserve_from.is_none() || self.plan_from.is_none()))
        {
            return Err(invalid(
                "pin the baseline and plan with distinct revision IDs or one approved target",
            ));
        }
        Ok(())
    }
}

pub(crate) fn pin<T: Clone + PartialEq>(
    request: &mut Option<T>,
    pinned: Option<&T>,
    field: &str,
) -> Outcome<()> {
    if request.as_ref().is_some_and(|value| Some(value) != pinned) {
        return Err(conflict(field));
    }
    *request = pinned.cloned();
    Ok(())
}

pub(crate) fn conflict(field: &str) -> crate::kernel::Failure {
    failure(
        "release_policy_conflict",
        None,
        format!("{field} conflicts with the pinned release policy"),
    )
}

pub(crate) fn retention_unavailable() -> crate::kernel::Failure {
    failure(
        "preflight_retention_unavailable",
        None,
        "retain a preview without external observation files or approved solver receipts. Static native dependencies and native probes require host opt-in",
    )
}

fn invalid(message: impl Into<String>) -> crate::kernel::Failure {
    failure("invalid_release_policy", None, message)
}
