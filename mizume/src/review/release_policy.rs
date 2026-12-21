//! Enforce publication conditions provided by the release environment.
use crate::{
    digest::{encode_sha256, sha256_hex},
    history::valid_oid,
    identity::Tag,
    kernel::{Outcome, failure},
    model::{Graph, Id},
    native::{
        DeliveryArtifact, FoldOptions, MAX_HISTORY_EXPORTS, c_interface::approval, release_probe,
    },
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
    path::{Path, PathBuf},
};

const MAX_POLICY_BYTES: u64 = 16 * 1024;

pub(crate) struct Loaded {
    pub(crate) fields: Policy,
    pub(crate) file: PolicyFile,
}

#[derive(Clone)]
pub(crate) struct PolicyFile {
    path: PathBuf,
    sha256: String,
}

impl PolicyFile {
    pub(crate) fn sha256(&self) -> &str {
        &self.sha256
    }

    pub(crate) fn require_current(&self) -> Outcome<()> {
        if sha256_hex(read_policy_bytes(&self.path)?) != self.sha256 {
            return Err(failure(
                "release_policy_changed",
                None,
                "the approval changed during release verification or publication",
            ));
        }
        Ok(())
    }
}

pub(crate) struct Preflight {
    pub(crate) sha256: String,
    pub(crate) preflight_allocation_nonce: Option<Tag>,
}

impl Preflight {
    pub(crate) fn new(
        base: &Graph,
        candidate: &Graph,
        approval_sha256: &str,
        output_name: &OsStr,
        artifact_sha256: &str,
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
        digest.update(artifact_sha256);
        digest.update(output_name.as_encoded_bytes());
        Ok(Self {
            sha256: encode_sha256(digest.finalize().into()),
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
        self.sha256 = encode_sha256(digest.finalize().into());
        self
    }
}

pub(crate) fn request_digest(args: &serde_json::Value) -> String {
    sha256_hex(args.to_string())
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
    load_file(Path::new(&path)).map(Some)
}

pub(crate) fn load_file(path: &Path) -> Outcome<Loaded> {
    let bytes = read_policy_bytes(path)?;
    let fields: Policy =
        serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))?;
    fields.validate()?;
    Ok(Loaded {
        fields,
        file: PolicyFile {
            path: path.to_owned(),
            sha256: sha256_hex(bytes),
        },
    })
}

fn read_policy_bytes(path: &Path) -> Outcome<Vec<u8>> {
    let open_error = |error: std::io::Error| invalid(error.to_string());
    if !fs::metadata(path).map_err(open_error)?.is_file() {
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
    Ok(bytes)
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
        let folds = FoldOptions {
            lookup_budget: self.fold_lookup_budget_bytes,
            max_lanes: self.fold_parallel_lanes,
        };
        if let Some(message) = self
            .artifact
            .fold_limit_error(self.max_fold_buffer_bytes, folds)
        {
            return Err(invalid(message));
        }
        if [&self.preserve_from, &self.plan_from]
            .iter()
            .filter_map(|commit| commit.as_deref())
            .any(|commit| !valid_oid(commit))
        {
            return Err(invalid("pinned approvals need full Git commit IDs"));
        }
        validate_baseline(
            self.preserve_from.as_deref(),
            self.baseline_evidence.as_deref(),
            self.allow_toolchain_change,
        )
        .map_err(invalid)?;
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
            && (!self.artifact.is_library() || self.preserve_from.is_none())
        {
            return Err(invalid(
                "C export probe coverage requires a library and an approved baseline",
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
        if !approval::valid(&self.native_headers, self.artifact.is_library()) {
            return Err(invalid(
                "pin distinct archive and digest pairs with approved headers and one archive owner for each result source",
            ));
        }
        if self.retain_native_preflight && self.native_headers.is_empty() {
            return Err(invalid(
                "retaining a native preflight requires approved static archives and headers",
            ));
        }
        let histories = BTreeSet::from_iter(self.history_independent.iter().copied());
        if !histories.is_empty()
            && (!self.artifact.is_library()
                || self.preserve_from.is_none()
                || histories.contains(&Id(0))
                || histories.len() != self.history_independent.len()
                || histories.len() > MAX_HISTORY_EXPORTS)
        {
            return Err(invalid(
                "history_independent requires an approved baseline and up to eight distinct C export IDs",
            ));
        }
        requirement_revisions(
            &self.revise_requirements,
            self.revise_requirements_for,
            self.preserve_from
                .as_ref()
                .zip(self.plan_from.as_ref())
                .is_some(),
        )
        .map_err(invalid)?;
        Ok(())
    }
}

pub(crate) fn validate_baseline(
    baseline: Option<&str>,
    evidence: Option<&str>,
    allow_toolchain_change: bool,
) -> Result<(), &'static str> {
    if allow_toolchain_change && evidence.is_none() {
        return Err("allow_toolchain_change requires an approved baseline_evidence file");
    }
    if evidence.is_some() && baseline.is_none() {
        return Err("baseline evidence requires an approved preserve_from commit");
    }
    Ok(())
}

pub(crate) fn requirement_revisions(
    ids: &[Id],
    target: Option<Id>,
    has_baseline_and_plan: bool,
) -> Result<BTreeSet<Id>, String> {
    use super::plan::MAX_REQUIREMENT_REVISIONS;
    let revisions: BTreeSet<_> = ids.iter().copied().collect();
    if revisions.len() != ids.len()
        || revisions.len() > MAX_REQUIREMENT_REVISIONS
        || revisions.contains(&Id(0))
        || target == Some(Id(0))
        || (!revisions.is_empty() && target.is_some())
        || ((!revisions.is_empty() || target.is_some()) && !has_baseline_and_plan)
    {
        return Err(format!(
            "with preserve_from and plan_from, choose up to {MAX_REQUIREMENT_REVISIONS} distinct revise_requirements IDs or one revise_requirements_for target"
        ));
    }
    Ok(revisions)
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
