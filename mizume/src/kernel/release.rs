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
        Comparison, evidence, plan, proofs,
        release_policy::{PolicyFile, Preflight, retention_unavailable},
    },
};
use serde::Serialize;
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::Arc,
};

#[derive(Clone, Copy)]
pub(crate) struct ReleaseChecks<'a> {
    pub(crate) allocation: identity::AllocationMode,
    pub(crate) native_headers: &'a [approval::Approval],
    pub(crate) native_probe: Option<&'a native::release_probe::Approval>,
    pub(crate) baseline: Option<&'a str>,
    pub(crate) baseline_evidence: Option<&'a str>,
    pub(crate) allow_toolchain_change: bool,
    pub(crate) plan: Option<&'a str>,
    pub(crate) revise_requirements: &'a BTreeSet<Id>,
    pub(crate) revise_requirements_for: Option<Id>,
    pub(crate) retain_preflight: bool,
}

struct PreparedRelease {
    commit: PreparedCommit,
    comparison: Option<(String, Comparison)>,
    probe: native::release_probe::Prepared,
    baseline_evidence: Option<(String, evidence::Evidence)>,
    plan: Option<plan::PreparedPlan>,
    revisions: plan::Revisions,
    revision_target: Option<Id>,
}

pub(crate) struct ReleaseBuild<'a> {
    pub(crate) output: &'a Path,
    pub(crate) artifact: native::DeliveryArtifact,
    pub(crate) max_fold_buffer_bytes: Option<u32>,
    pub(crate) fold_options: native::FoldOptions,
    pub(crate) export_library_evidence: bool,
    pub(crate) history_independent: &'a [Id],
}

pub(crate) struct ReleaseProduct {
    binary: native::VerifiedArtifact,
    library_evidence: Option<evidence::Evidence>,
    probe: Option<native::release_probe::Receipt>,
    output: PathBuf,
}

impl ReleaseProduct {
    pub(crate) fn output(&self) -> &Path {
        &self.output
    }

    pub(crate) fn sha256(&self) -> &str {
        self.binary.sha256()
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
    policy: PolicyFile,
}

impl PreflightedRelease {
    pub(crate) fn with_selection(
        mut self,
        arguments: &str,
        comparison: &serde_json::Value,
    ) -> Self {
        self.receipt = self.receipt.with_selection(arguments, comparison);
        self
    }

    pub(crate) fn into_parts(self) -> (VerifiedRelease, Preflight, PolicyFile) {
        (self.release, self.receipt, self.policy)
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

    pub(crate) fn publish(&self, policy: Option<&PolicyFile>) -> Outcome<()> {
        self.product.binary.publish(self.product.output(), || {
            policy.map_or(Ok(()), PolicyFile::require_current)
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
        release: ReleaseChecks<'_>,
        build: &ReleaseBuild<'_>,
        advance: bool,
    ) -> Outcome<VerifiedRelease> {
        let candidate = self.draft()?;
        if !advance && candidate != self.committed() {
            return Err(failure(
                "invalid_release_revision",
                None,
                "save an edited candidate before publishing its verified artifact",
            ));
        }
        if release.retain_preflight {
            if (candidate.has_native_imports() && release.native_headers.is_empty())
                || ((!build.artifact.is_library() || release.baseline.is_some())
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
            build.output,
            build.artifact,
            build.max_fold_buffer_bytes,
            build.fold_options,
        )?;
        let library_evidence = build
            .export_library_evidence
            .then(|| self.release_library_evidence(&prepared, &binary))
            .transpose()?;
        let (commit, probe) = self.verify_release(
            prepared,
            &binary,
            &verified,
            release.native_probe,
            build.history_independent,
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
                output: build.output.to_owned(),
            },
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

    pub(crate) fn retain_release(
        &self,
        release: VerifiedRelease,
        approval: &PolicyFile,
    ) -> Outcome<PreflightedRelease> {
        let receipt = self.fingerprint_release(&release, approval.sha256())?;
        Ok(PreflightedRelease {
            release,
            receipt,
            policy: approval.clone(),
        })
    }

    pub(crate) fn fingerprint_release(
        &self,
        release: &VerifiedRelease,
        approval_sha256: &str,
    ) -> Outcome<Preflight> {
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
        release: ReleaseChecks<'_>,
        advance: bool,
    ) -> Outcome<(PreparedRelease, CheckedGraph<'_>)> {
        let (mut commit, checked) =
            self.prepare_commit(policy, migration, advance, release.allocation)?;
        let draft = checked.graph();
        commit.receipt.native_headers =
            approval::confirm(self.directory(), draft, release.native_headers)?;
        // A verifier revision approves code without retiring the retained rule.
        // Classify selections against the approved plan before exempting any rules.
        let selects_revisions =
            release.revise_requirements_for.is_some() || !release.revise_requirements.is_empty();
        if !selects_revisions {
            proofs::require_preserved(&self.committed, draft, release.revise_requirements)?;
        }
        let check_results = proofs::has_checks(draft);
        let proposed = (release.plan.is_some()
            || release.baseline.is_some()
            || check_results
            || release
                .native_probe
                .is_some_and(native::release_probe::Approval::exports_event_contract))
        .then(|| self.prepared_graph(&commit, draft));
        let mut prepared = PreparedRelease {
            commit,
            comparison: None,
            probe: native::release_probe::Prepared::default(),
            baseline_evidence: None,
            plan: None,
            revisions: plan::Revisions::default(),
            revision_target: release.revise_requirements_for,
        };
        if let Some(proposed) = &proposed {
            if let Some(reference) = release.plan {
                let (commit, plan) = crate::history::snapshot_at(self.store.path(), reference)?;
                prepared.plan = Some(plan::prepare(commit, plan, proposed)?);
            }
            if let Some(reference) = release.baseline {
                let (commit, baseline) = crate::history::snapshot_at(self.store.path(), reference)?;
                if release.retain_preflight
                    && ((release.native_headers.is_empty() && baseline.has_native_imports())
                        || native::crc32::may_select(&baseline))
                {
                    return Err(retention_unavailable());
                }
                let comparison = Comparison::prepare(baseline, Arc::clone(proposed))?;
                if let Some(name) = release.baseline_evidence {
                    let record = evidence::load(
                        self.store.path(),
                        &commit,
                        name,
                        comparison.historical(),
                        release.allow_toolchain_change,
                    )?;
                    prepared.baseline_evidence = Some((name.to_owned(), record));
                }
                prepared.revisions = comparison.select_revisions(
                    prepared.plan.as_ref(),
                    release.revise_requirements,
                    prepared.revision_target,
                )?;
                comparison.require_verifier_approval(&commit, &prepared.revisions)?;
                prepared.comparison = Some((commit, comparison));
            }
        }
        if selects_revisions {
            if prepared.comparison.is_none() {
                return Err(failure(
                    "invalid_requirement_revision",
                    prepared.revision_target,
                    "select the approved baseline for these revisions",
                ));
            }
            proofs::require_preserved(&self.committed, draft, &prepared.revisions.requirements)?;
        }
        if let Some(probe) = release.native_probe {
            let baseline = prepared
                .comparison
                .as_ref()
                .map(|(commit, comparison)| (commit.as_str(), comparison.historical()));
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
        if let Some((commit, comparison)) = prepared.comparison {
            prepared.commit.receipt.preservation = Some(
                comparison.require_preservation(
                    commit,
                    artifact,
                    &prepared.revisions,
                    prepared.revision_target,
                    prepared
                        .baseline_evidence
                        .as_ref()
                        .map(|(file, evidence)| (file.as_str(), evidence)),
                )?,
            );
            if !history_independent.is_empty() {
                prepared.commit.receipt.history_independent = artifact.check_call_history(
                    self.draft()?,
                    comparison.historical(),
                    history_independent,
                )?;
            }
        }
        let probe = probe
            .map(|approval| artifact.check_release_probe(approval, prepared.probe))
            .transpose()?;
        Ok((prepared.commit, probe))
    }
}
