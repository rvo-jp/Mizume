//! Hold one verified native artifact and its draft for approval in the same MCP connection.
use super::{Publication, add_preflight_receipt, require_output_available};
use crate::{
    digest::is_sha256,
    kernel::{
        CommittedRelease, Failure, Kernel, Outcome, PreflightedRelease, ReleaseProduct,
        VerifiedRelease, failure,
    },
    review::release_policy::{PolicyFile, Preflight},
};
use serde_json::{Value, json};

pub(in crate::agent) struct RetainedPreflight {
    phase: Phase,
    preflight: Preflight,
    policy: PolicyFile,
    preview: Value,
}

enum Phase {
    Verified(Box<VerifiedRelease>),
    PendingPublication(CommittedRelease),
}

impl Phase {
    fn revision(&self) -> u32 {
        match self {
            Self::Verified(release) => release.base_revision(),
            Self::PendingPublication(release) => release.revision(),
        }
    }

    fn product(&self) -> &ReleaseProduct {
        match self {
            Self::Verified(release) => release.product(),
            Self::PendingPublication(release) => release.product(),
        }
    }
}

pub(super) fn preflight_requires_session() -> Failure {
    failure(
        "mcp_session_required",
        None,
        "retain or publish a prepared preflight on a continuing MCP connection",
    )
}

impl RetainedPreflight {
    pub(super) fn record(
        slot: &mut Option<Self>,
        publication: &Publication<'_>,
        preflight: PreflightedRelease,
        mut preview: Value,
    ) -> Value {
        let (release, preflight) = preflight.into_parts();
        preview["revision"] = json!(release.base_revision());
        preview["candidate_revision"] = json!(release.receipt().revision);
        release.product().describe_build(publication, &mut preview);
        release.product().describe_preview(&mut preview);
        add_preflight_receipt(&mut preview, &preflight);
        preview["retained_preflight"] = json!(true);
        *slot = Some(Self {
            phase: Phase::Verified(Box::new(release)),
            preflight,
            policy: publication
                .policy
                .expect("retention requires a policy")
                .clone(),
            preview: preview.clone(),
        });
        preview
    }

    pub(super) fn confirm(
        slot: Option<&mut Option<Self>>,
        kernel: &mut Kernel,
        expected: &str,
    ) -> Outcome<Value> {
        let slot = slot.ok_or_else(preflight_requires_session)?;
        if !is_sha256(expected) {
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
        kernel.require_revision(pending.phase.revision())?;
        kernel.require_no_draft()?;
        require_output_available(pending.phase.product().output())?;
        pending.policy.require_current()?;
        if matches!(pending.phase, Phase::PendingPublication(_)) {
            kernel.require_current_snapshot()?;
        }
        if !pending.phase.product().is_unchanged()? {
            return Err(failure(
                "release_preflight_changed",
                None,
                "the retained artifact changed after verification",
            ));
        }
        Self::publish_verified(slot, kernel)
    }

    fn publish_verified(slot: &mut Option<Self>, kernel: &mut Kernel) -> Outcome<Value> {
        let mut pending = slot.take().expect("the retained request matched");
        if let Phase::Verified(release) = pending.phase {
            let (_, saved) = kernel.commit_release(*release)?;
            pending.phase = Phase::PendingPublication(saved);
        }
        let Phase::PendingPublication(saved) = &pending.phase else {
            unreachable!("verification was already committed")
        };
        let placement = saved.publish(Some(&pending.policy));
        let mut response = if placement.is_ok() {
            std::mem::take(&mut pending.preview)
        } else {
            pending.preview.clone()
        };
        let receipt = response
            .as_object_mut()
            .expect("preflight receipt is an object");
        receipt.remove("candidate_revision");
        receipt.remove("retained_preflight");
        response["revision"] = json!(saved.revision());
        if !saved.describe_publication(placement, &mut response) {
            let receipt = response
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
            response["artifact"]["retry_retained_publication"] = json!(true);
            *slot = Some(pending);
        }
        Ok(response)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        identity::AllocationMode,
        kernel::{EditChecks, ReleaseBuild, ReleaseChecks},
        model::Node,
        native,
    };
    use std::{collections::BTreeSet, fs, process::Command};

    #[test]
    fn a_blocked_output_can_publish_the_same_artifact_after_the_graph_is_saved() {
        let root = tempfile::tempdir().unwrap();
        let snapshot = root.path().join("program.spg.json");
        let mut kernel = Kernel::open(&snapshot).unwrap();
        kernel.begin(0).unwrap();
        let node = |value| serde_json::from_value::<Node>(value).unwrap();
        let body = kernel
            .insert(node(json!({"kind":"block","statements":[]})))
            .unwrap();
        let value = kernel
            .insert(node(json!({"kind":"i32","value":17})))
            .unwrap();
        let entry = kernel
            .insert(node(json!({"kind":"function","name":"main","params":[],
            "returns":"i32","body":body,"result":value})))
            .unwrap();
        kernel.set_entry(Some(entry)).unwrap();
        kernel.commit(None, None).unwrap();

        kernel.begin(1).unwrap();
        kernel
            .replace(value, node(json!({"kind":"i32","value":23})))
            .unwrap();
        kernel
            .insert(node(
                json!({"kind":"requirement","statement":"Return the new code",
            "targets":[entry],"retained":true,"inputs":[],"exit_code":23}),
            ))
            .unwrap();
        let output = kernel.directory().join("product");
        let policy_path = root.path().join("policy.json");
        let original_policy = br#"{"format":1,"artifact":"executable","max_fold_buffer_bytes":32}"#;
        fs::write(&policy_path, original_policy).unwrap();
        let policy = crate::review::release_policy::load_file(&policy_path)
            .unwrap()
            .file;
        let publication = Publication {
            dry_run: true,
            expected_preflight_sha256: None,
            policy: Some(&policy),
            checks: ReleaseChecks {
                allocation: AllocationMode::Preview,
                native_probe: None,
                native_headers: &[],
                baseline: None,
                baseline_evidence: None,
                allow_toolchain_change: false,
                plan: None,
                revise_requirements: &BTreeSet::new(),
                revise_requirements_for: None,
                retain_preflight: true,
            },
            build: ReleaseBuild {
                output: &output,
                history_independent: &[],
                artifact: native::DeliveryArtifact::Executable,
                max_fold_buffer_bytes: None,
                fold_options: native::FoldOptions::default(),
                export_library_evidence: false,
            },
        };
        let checks = EditChecks {
            verify: true,
            reuse: false,
            repair_from_base: false,
            policy: None,
            migration: None,
        };
        let error = kernel
            .stage_release(&checks, publication.checks, &publication.build, false)
            .err()
            .expect("an edited candidate must advance the saved revision");
        assert_eq!(error[0].code, "invalid_release_revision");
        let release = kernel
            .stage_release(&checks, publication.checks, &publication.build, true)
            .unwrap();
        let digest = release.product().sha256().to_owned();
        let foreign_dir = tempfile::tempdir().unwrap();
        let foreign_snapshot = foreign_dir.path().join("program.spg.json");
        fs::copy(&snapshot, &foreign_snapshot).unwrap();
        let other_project = Kernel::open(&foreign_snapshot).unwrap();
        let error = other_project
            .fingerprint_release(&release, policy.sha256())
            .err()
            .expect("revision equality cannot substitute a different base");
        assert_eq!(error[0].code, "release_preflight_changed");
        let preflight = kernel.retain_release(release, policy.sha256()).unwrap();
        let mut slot = None;
        let preview = RetainedPreflight::record(&mut slot, &publication, preflight, json!({}));
        let preflight_sha256 = preview["preflight_sha256"].as_str().unwrap();

        assert_eq!(preview["artifact"]["status"], "verified");
        assert_eq!(kernel.committed().revision, 1);
        assert!(!output.exists());

        kernel.begin(1).unwrap();
        kernel
            .replace(value, node(json!({"kind":"i32","value":99})))
            .unwrap();
        let blocked =
            RetainedPreflight::confirm(Some(&mut slot), &mut kernel, preflight_sha256).unwrap_err();
        assert_eq!(blocked[0].code, "transaction_active");
        kernel.rollback().unwrap();

        // Model an output created by another actor after the name was checked.
        require_output_available(&output).unwrap();
        fs::create_dir(&output).unwrap();
        let unsuccessful = RetainedPreflight::publish_verified(&mut slot, &mut kernel).unwrap();
        assert_eq!(unsuccessful["revision"], 2);
        assert_eq!(unsuccessful["artifact"]["status"], "failed");
        assert_eq!(unsuccessful["artifact"]["retry_retained_publication"], true);
        assert!(unsuccessful.get("preflight_sha256").is_none());
        assert!(output.is_dir());
        assert_eq!(slot.as_ref().unwrap().phase.revision(), 2);
        let saved = fs::read(&snapshot).unwrap();

        fs::remove_dir(&output).unwrap();
        let mut different: Value = serde_json::from_slice(&saved).unwrap();
        different["nodes"][value.0.to_string()]["value"] = json!(24);
        fs::write(&snapshot, serde_json::to_vec(&different).unwrap()).unwrap();
        assert_eq!(
            kernel.require_current_snapshot().unwrap_err()[0].code,
            "saved_snapshot_changed"
        );
        fs::write(&snapshot, &saved).unwrap();
        kernel.require_current_snapshot().unwrap();

        // Model a new approval becoming current after the last confirmation check.
        policy.require_current().unwrap();
        fs::write(
            &policy_path,
            br#"{"format":1,"artifact":"executable","max_fold_buffer_bytes":1}"#,
        )
        .unwrap();
        let refused = RetainedPreflight::publish_verified(&mut slot, &mut kernel).unwrap();
        assert_eq!(refused["revision"], 2);
        assert_eq!(refused["artifact"]["status"], "failed");
        assert_eq!(
            refused["artifact"]["diagnostics"][0]["code"],
            "release_policy_changed"
        );
        assert!(!output.exists());
        assert_eq!(fs::read(&snapshot).unwrap(), saved);

        fs::write(&policy_path, original_policy).unwrap();
        let published = RetainedPreflight::publish_verified(&mut slot, &mut kernel).unwrap();
        assert_eq!(published["revision"], 2);
        assert_eq!(published["preflight_sha256"], preview["preflight_sha256"]);
        assert_eq!(published["artifact"]["status"], "published");
        assert_eq!(published["artifact"]["sha256"], digest);
        assert_eq!(Command::new(&output).status().unwrap().code(), Some(23));
        assert_eq!(
            crate::digest::read_sha256(fs::File::open(&output).unwrap()).unwrap(),
            digest
        );
        assert_eq!(fs::read(&snapshot).unwrap(), saved);
        assert!(slot.is_none());
    }
}
