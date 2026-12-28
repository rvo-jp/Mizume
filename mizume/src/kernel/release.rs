//! Own the draft and native artifact that passed release verification.
use super::{Commit, Draft, EditChecks, Kernel, Outcome, PreparedCommit, failure, no_transaction};
use crate::{
    call_policy::CallPolicy,
    check::CheckedGraph,
    identity,
    model::{Graph, Id},
    native::{self, c_interface::approval},
    refactor::PublicMigration,
    review::{
        GitBaseline, RecordedEvidenceRequest, ReleaseComparison, evidence, plan, proofs,
        release_policy::{self, BoundPolicy, PolicyFile, Preflight, retention_unavailable},
    },
};
use serde::Serialize;
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::Arc,
};

pub(crate) struct ReleaseRequest<'a> {
    policy: &'a BoundPolicy,
    allocation: identity::AllocationMode,
    revisions: BTreeSet<Id>,
    export_library_evidence: bool,
    retain_preflight: bool,
}

impl<'a> ReleaseRequest<'a> {
    pub(crate) fn new(
        policy: &'a BoundPolicy,
        allocation: identity::AllocationMode,
        export_library_evidence: bool,
        retain_preflight: bool,
    ) -> Outcome<Self> {
        let settings = policy.settings();
        let invalid = |message: &str| failure("invalid_arguments", None, message);
        let artifact = settings.artifact.unwrap_or_default();
        if let Some(message) =
            artifact.fold_limit_error(settings.max_fold_buffer_bytes, settings.fold_options)
        {
            return Err(invalid(&message));
        }
        if export_library_evidence && !artifact.is_library() {
            return Err(invalid(
                "library evidence requires artifact:dylib or artifact:static_archive",
            ));
        }
        release_policy::validate_baseline(
            settings.preserve_from.as_deref(),
            settings.baseline_evidence.as_deref(),
            settings.allow_toolchain_change.unwrap_or_default(),
        )
        .map_err(invalid)?;
        let revisions = release_policy::requirement_revisions(
            &settings.revise_requirements,
            settings.revise_requirements_for,
            settings
                .preserve_from
                .as_ref()
                .zip(settings.plan_from.as_ref())
                .is_some(),
        )
        .map_err(|message| invalid(&message))?;
        Ok(Self {
            policy,
            allocation,
            revisions,
            export_library_evidence,
            retain_preflight,
        })
    }

    pub(crate) fn policy(&self) -> &BoundPolicy {
        self.policy
    }
}

struct PreparedRelease {
    commit: PreparedCommit,
    comparison: Option<ReleaseComparison>,
    probe: native::release_probe::Prepared,
    plan: Option<plan::PreparedPlan>,
}

pub(crate) struct ReleaseProduct {
    binary: native::VerifiedArtifact,
    library_evidence: Option<evidence::Evidence>,
    probe: Option<native::release_probe::Receipt>,
    output: PathBuf,
    policy: Option<PolicyFile>,
    max_fold_buffer_bytes: Option<u32>,
}

impl ReleaseProduct {
    pub(crate) fn output(&self) -> &Path {
        &self.output
    }

    pub(crate) fn sha256(&self) -> &str {
        self.binary.sha256()
    }

    pub(crate) fn policy_sha256(&self) -> Option<&str> {
        self.policy.as_ref().map(PolicyFile::sha256)
    }

    pub(crate) fn require_current_policy(&self) -> Outcome<()> {
        self.policy
            .as_ref()
            .map_or(Ok(()), PolicyFile::require_current)
    }

    pub(crate) fn max_fold_buffer_bytes(&self) -> Option<u32> {
        self.max_fold_buffer_bytes
    }

    pub(crate) fn probe(&self) -> Option<&native::release_probe::Receipt> {
        self.probe.as_ref()
    }

    pub(crate) fn metrics(&self) -> Option<&native::release_probe::Metrics> {
        self.probe.as_ref()?.metrics.as_ref()
    }

    pub(crate) fn library_evidence(&self) -> Option<&evidence::Evidence> {
        self.library_evidence.as_ref()
    }

    pub(crate) fn optimizations(&self) -> impl Serialize + '_ {
        self.binary.optimization_receipt()
    }

    pub(crate) fn is_unchanged(&self) -> Outcome<bool> {
        self.binary.is_unchanged()
    }

    pub(crate) fn require_unchanged(&self) -> Outcome<()> {
        self.binary.require_unchanged()
    }
}

/// An edit prefix for alternative candidates. Verification applies to each finished draft.
pub(crate) struct SharedReleaseDraft(Graph);

impl SharedReleaseDraft {
    pub(super) fn graph(&self) -> &Graph {
        &self.0
    }
}

pub(crate) struct VerifiedRelease {
    base: Arc<Graph>,
    draft: Draft,
    commit: PreparedCommit,
    product: ReleaseProduct,
    retention_checked: bool,
    verified_requirements: Vec<Id>,
}

impl VerifiedRelease {
    pub(crate) fn receipt(&self) -> &Commit {
        &self.commit.receipt
    }

    pub(crate) fn base_revision(&self) -> u32 {
        self.draft.graph.revision
    }

    pub(crate) fn product(&self) -> &ReleaseProduct {
        &self.product
    }

    pub(crate) fn verified_requirements(&self) -> &[Id] {
        &self.verified_requirements
    }

    pub(crate) fn diff(&self) -> super::Diff {
        super::Diff::between(&self.base, &self.draft.graph)
    }
}

/// Approval can refer only to the verification used to calculate this receipt.
pub(crate) struct PreflightedRelease {
    release: VerifiedRelease,
    receipt: Preflight,
}

impl PreflightedRelease {
    pub(crate) fn require_current_policy(&self) -> Outcome<()> {
        self.release.product.require_current_policy()
    }

    pub(crate) fn with_selection(
        mut self,
        arguments: &str,
        comparison: &serde_json::Value,
    ) -> Self {
        self.receipt = self.receipt.with_selection(arguments, comparison);
        self
    }

    pub(crate) fn into_parts(self) -> (VerifiedRelease, Preflight) {
        (self.release, self.receipt)
    }
}

/// A verified product whose candidate is saved or is the current saved revision.
pub(crate) struct CommittedRelease {
    revision: u32,
    product: ReleaseProduct,
}

impl CommittedRelease {
    pub(crate) fn revision(&self) -> u32 {
        self.revision
    }

    pub(crate) fn product(&self) -> &ReleaseProduct {
        &self.product
    }

    pub(crate) fn publish(&self) -> Outcome<()> {
        self.product.binary.publish(self.product.output(), || {
            self.product.require_current_policy()
        })
    }
}

impl Kernel {
    /// Verify the active release draft and move it out of the Kernel on success.
    /// Failure leaves the draft available to roll back. The output path comes
    /// from the release request's validated placement, and held edits stay active.
    pub(crate) fn stage_release(
        &mut self,
        checks: &EditChecks,
        release: &ReleaseRequest<'_>,
        output: &Path,
        advance: bool,
    ) -> Outcome<VerifiedRelease> {
        let settings = release.policy.settings();
        let artifact = settings.artifact.unwrap_or_default();
        let candidate = self.draft()?;
        if !advance && candidate != self.committed() {
            return Err(failure(
                "invalid_release_revision",
                None,
                "save an edited candidate before publishing its verified artifact",
            ));
        }
        if release.retain_preflight {
            if !release.policy.permits_retention()
                || (candidate.has_native_imports() && release.policy.native_headers().is_empty())
                || ((!artifact.is_library() || settings.preserve_from.is_some())
                    && native::crc32::may_select(candidate))
                || (native::equivalence::proof_receipt::approval().is_some()
                    && proofs::has_checks(candidate))
            {
                return Err(retention_unavailable());
            }
        }
        let (prepared, checked) = self.prepare_release(
            checks.policy.as_ref(),
            checks.migration.as_ref(),
            release,
            advance,
        )?;
        let (verified, binary) = native::verified_artifact(
            checked,
            output,
            artifact,
            settings.max_fold_buffer_bytes,
            settings.fold_options,
        )?;
        let library_evidence = release
            .export_library_evidence
            .then(|| self.release_library_evidence(&prepared, &binary))
            .transpose()?;
        let (commit, probe) = self.verify_release(
            prepared,
            &binary,
            &verified,
            release.policy.native_probe(),
            release.policy.history_independent(),
        )?;
        binary.require_unchanged()?;
        Ok(VerifiedRelease {
            base: Arc::clone(&self.committed),
            draft: self.take_release_draft()?,
            commit,
            product: ReleaseProduct {
                binary,
                library_evidence,
                probe,
                output: output.to_owned(),
                policy: release.policy.file().cloned(),
                max_fold_buffer_bytes: settings.max_fold_buffer_bytes,
            },
            retention_checked: release.retain_preflight,
            verified_requirements: verified.native,
        })
    }

    pub(crate) fn detach_shared_release_draft(&mut self) -> Outcome<SharedReleaseDraft> {
        self.take_release_draft()
            .map(|draft| SharedReleaseDraft(draft.graph))
    }

    fn take_release_draft(&mut self) -> Outcome<Draft> {
        if self
            .draft
            .as_ref()
            .is_some_and(|draft| draft.held_checks.is_some())
        {
            return Err(super::active_transaction());
        }
        self.draft.take().ok_or_else(no_transaction)
    }

    pub(crate) fn commit_release(
        &mut self,
        release: VerifiedRelease,
    ) -> Outcome<(Commit, CommittedRelease)> {
        self.check_begin(release.base_revision())?;
        if !Arc::ptr_eq(&self.committed, &release.base) {
            return Err(super::saved_snapshot_changed());
        }
        let commit = if release.commit.receipt.revision == self.committed.revision {
            self.require_current_snapshot()?;
            release.commit.receipt
        } else {
            self.draft = Some(release.draft);
            match self.save_commit(release.commit) {
                Ok(commit) => commit,
                Err(diagnostics) => {
                    self.rollback().expect("a failed save retains its draft");
                    return Err(diagnostics);
                }
            }
        };
        let saved = CommittedRelease {
            revision: commit.revision,
            product: release.product,
        };
        Ok((commit, saved))
    }

    pub(crate) fn retain_release(&self, release: VerifiedRelease) -> Outcome<PreflightedRelease> {
        if !release.retention_checked {
            return Err(retention_unavailable());
        }
        let receipt = self.fingerprint_release(&release)?;
        Ok(PreflightedRelease { release, receipt })
    }

    pub(crate) fn fingerprint_release(&self, release: &VerifiedRelease) -> Outcome<Preflight> {
        let changed = || {
            failure(
                "release_preflight_changed",
                None,
                "the saved base no longer matches this session; reopen the project and preflight again",
            )
        };
        if !Arc::ptr_eq(&self.committed, &release.base) || !self.store.is_current(&release.base) {
            return Err(changed());
        }
        let approval_sha256 = release
            .product
            .policy_sha256()
            .ok_or_else(retention_unavailable)?;
        let candidate = self.prepared_graph(&release.commit, &release.draft.graph);
        Preflight::new(
            &release.base,
            &candidate,
            approval_sha256,
            release
                .product
                .output()
                .file_name()
                .expect("validated release output filename"),
            release.product.sha256(),
            release.commit.preflight_allocation_nonce,
        )
    }

    fn release_library_evidence(
        &self,
        prepared: &PreparedRelease,
        artifact: &native::VerifiedArtifact,
    ) -> Outcome<evidence::Evidence> {
        let (digest, checked) = artifact.library_observations().ok_or_else(|| {
            evidence::invalid("record observations from a verified native library artifact")
        })?;
        let graph = self.prepared_graph(&prepared.commit, self.draft()?);
        evidence::Evidence::observe(
            &graph,
            checked,
            Some(native::LibraryFingerprint::standalone(digest.to_owned())),
        )
    }

    fn prepare_release(
        &self,
        policy: Option<&CallPolicy>,
        migration: Option<&PublicMigration>,
        release: &ReleaseRequest<'_>,
        advance: bool,
    ) -> Outcome<(PreparedRelease, CheckedGraph<'_>)> {
        let settings = release.policy.settings();
        let headers = release.policy.native_headers();
        let probe = release.policy.native_probe();
        let (mut commit, checked) =
            self.prepare_commit(policy, migration, advance, release.allocation)?;
        let draft = checked.graph();
        commit.receipt.native_headers = approval::confirm(self.directory(), draft, headers)?;
        // A verifier revision approves code without retiring the retained rule.
        // Classify selections against the approved plan before exempting any rules.
        let selects_revisions =
            settings.revise_requirements_for.is_some() || !release.revisions.is_empty();
        if !selects_revisions {
            proofs::require_preserved(&self.committed, draft, &release.revisions)?;
        }
        let check_results = proofs::has_checks(draft);
        let proposed = (settings.plan_from.is_some()
            || settings.preserve_from.is_some()
            || check_results
            || probe.is_some_and(native::release_probe::Approval::exports_event_contract))
        .then(|| self.prepared_graph(&commit, draft));
        let mut prepared = PreparedRelease {
            commit,
            comparison: None,
            probe: native::release_probe::Prepared::default(),
            plan: None,
        };
        if let Some(proposed) = &proposed {
            if let Some(reference) = settings.plan_from.as_deref() {
                let (commit, plan) = crate::history::snapshot_at(self.store.path(), reference)?;
                prepared.plan = Some(plan::prepare(commit, plan, proposed)?);
            }
            if let Some(reference) = settings.preserve_from.as_deref() {
                let baseline = GitBaseline::load(self.store.path(), reference)?;
                if release.retain_preflight
                    && ((headers.is_empty() && baseline.graph().has_native_imports())
                        || native::crc32::may_select(baseline.graph()))
                {
                    return Err(retention_unavailable());
                }
                prepared.comparison =
                    Some(baseline.compare(Arc::clone(proposed))?.prepare_release(
                        prepared.plan.as_ref(),
                        &release.revisions,
                        settings.revise_requirements_for,
                        settings.baseline_evidence.as_deref().map(|filename| {
                            RecordedEvidenceRequest {
                                filename,
                                allow_toolchain_change: settings
                                    .allow_toolchain_change
                                    .unwrap_or_default(),
                            }
                        }),
                    )?);
            }
        }
        if selects_revisions {
            let Some(comparison) = &prepared.comparison else {
                return Err(failure(
                    "invalid_requirement_revision",
                    settings.revise_requirements_for,
                    "select the approved baseline for these revisions",
                ));
            };
            proofs::require_preserved(&self.committed, draft, comparison.revised_requirements())?;
        }
        if let Some(probe) = probe {
            let baseline = prepared
                .comparison
                .as_ref()
                .map(ReleaseComparison::baseline);
            let candidate = proposed.as_deref().unwrap_or(draft);
            prepared.probe = probe.prepare(self.directory(), candidate, baseline)?;
        }
        if let Some(proposed) = proposed.filter(|_| check_results) {
            prepared.commit.receipt.proofs = proofs::verify(self.store.path(), &proposed, None)?;
        }
        Ok((prepared, checked))
    }

    fn verify_release(
        &self,
        mut prepared: PreparedRelease,
        artifact: &native::VerifiedArtifact,
        verified: &native::VerifiedRequirements,
        probe: Option<&native::release_probe::Approval>,
        history_independent: &[Id],
    ) -> Outcome<(PreparedCommit, Option<native::release_probe::Receipt>)> {
        if let Some(plan) = prepared.plan {
            prepared.commit.receipt.planned_requirements =
                Some(plan.verify(verified, &prepared.commit.receipt.proofs)?);
        }
        verified.require_resolved()?;
        if let Some(comparison) = prepared.comparison {
            prepared.commit.receipt.preservation = Some(comparison.require_preservation(artifact)?);
            if !history_independent.is_empty() {
                let (_, baseline) = comparison.baseline();
                prepared.commit.receipt.history_independent =
                    artifact.check_call_history(self.draft()?, baseline, history_independent)?;
            }
        }
        let probe = probe
            .map(|approval| artifact.check_release_probe(approval, prepared.probe))
            .transpose()?;
        Ok((prepared.commit, probe))
    }
}
