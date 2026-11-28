//! Hold one verified native artifact and its draft for approval in the same MCP connection.
use super::{ReleaseArtifact, require_output_available, valid_sha256};
use crate::{
    kernel::{Failure, Kernel, Outcome, VerifiedRelease, failure},
    model::Graph,
    review::release_policy::{self, Preflight},
};
use serde_json::{Value, json};
use std::path::PathBuf;

pub(crate) struct RetainedPreflight {
    pub(super) draft: Graph,
    pub(super) release: VerifiedRelease,
    pub(super) artifact: ReleaseArtifact,
    pub(super) preflight: Preflight,
    pub(super) policy: String,
    pub(super) output: PathBuf,
    pub(super) preview: Value,
}

pub(super) fn preflight_requires_session() -> Failure {
    failure(
        "mcp_session_required",
        None,
        "retain or publish a prepared preflight on a continuing MCP connection",
    )
}

pub(super) fn require_policy(expected: &str) -> Outcome<()> {
    if !release_policy::load()?.is_some_and(|policy| policy.sha256 == expected) {
        return Err(failure(
            "release_policy_changed",
            None,
            "the approval changed during release verification",
        ));
    }
    Ok(())
}

impl RetainedPreflight {
    pub(super) fn confirm(
        slot: Option<&mut Option<Self>>,
        kernel: &mut Kernel,
        expected: &str,
    ) -> Outcome<Value> {
        let slot = slot.ok_or_else(preflight_requires_session)?;
        if !valid_sha256(expected) {
            return Err(failure(
                "invalid_arguments",
                None,
                "use the lowercase preflight SHA-256",
            ));
        }
        let pending = slot
            .as_ref()
            .filter(|pending| pending.preflight.sha256 == expected)
            .ok_or_else(|| {
                failure(
                    "preflight_not_retained",
                    None,
                    "retain the approved preview in this session",
                )
            })?;
        kernel.require_revision(pending.draft.revision)?;
        if kernel.draft().is_ok() {
            return Err(failure(
                "transaction_active",
                None,
                "finish the active transaction first",
            ));
        }
        require_output_available(&pending.output)?;
        require_policy(&pending.policy)?;
        if pending.artifact.binary.sha256()? != pending.preflight.artifact_sha256 {
            return Err(failure(
                "release_preflight_changed",
                None,
                "the retained artifact changed after verification",
            ));
        }
        let Self {
            draft,
            release,
            artifact,
            preflight,
            output,
            mut preview,
            ..
        } = slot.take().expect("the retained request matched");
        let (commit, probe) = kernel.finish_detached_release(draft, release)?;
        let receipt = preview
            .as_object_mut()
            .expect("preflight receipt is an object");
        receipt.remove("candidate_revision");
        receipt.remove("retained_preflight");
        preview["revision"] = json!(commit.revision);
        if artifact.publish(&output, Some(&preflight.artifact_sha256), &mut preview) {
            preview["artifact"]["status"] = json!("published");
            if let Some(probe) = probe {
                preview["native_probe"] = json!(probe);
            }
        } else {
            let receipt = preview
                .as_object_mut()
                .expect("preflight receipt is an object");
            for field in [
                "preflight_sha256",
                "preflight_allocation_nonce",
                "native_probe",
                "baseline_evidence",
            ] {
                receipt.remove(field);
            }
        }
        Ok(preview)
    }
}
