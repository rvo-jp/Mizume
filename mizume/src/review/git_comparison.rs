//! Bind a Git comparison and its recorded observations to the same source snapshot.
use super::{Comparison, Projection, evidence, plan};
use crate::{
    history,
    kernel::Outcome,
    model::{Graph, Id},
    native::VerifiedArtifact,
};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::Arc,
};

pub(crate) struct GitBaseline {
    path: PathBuf,
    commit: String,
    stored: Graph,
}

impl GitBaseline {
    pub(crate) fn load(path: &Path, reference: &str) -> Outcome<Self> {
        let (commit, stored) = history::snapshot_at(path, reference)?;
        Ok(Self {
            path: path.to_owned(),
            commit,
            stored,
        })
    }

    pub(crate) fn graph(&self) -> &Graph {
        &self.stored
    }

    pub(crate) fn compare(self, candidate: Arc<Graph>) -> Outcome<GitComparison> {
        Ok(GitComparison {
            path: self.path,
            commit: self.commit,
            comparison: Comparison::prepare(self.stored, candidate)?,
        })
    }
}

pub(crate) struct GitComparison {
    path: PathBuf,
    commit: String,
    comparison: Comparison,
}

pub(crate) struct RecordedEvidenceRequest<'a> {
    pub filename: &'a str,
    pub allow_toolchain_change: bool,
}

struct RecordedExamples {
    filename: String,
    evidence: evidence::Evidence,
}

impl RecordedExamples {
    fn receipt_input(&self) -> (&str, &evidence::Evidence) {
        (&self.filename, &self.evidence)
    }
}

impl GitComparison {
    pub(crate) fn commit(&self) -> &str {
        &self.commit
    }

    fn record(
        &self,
        request: Option<RecordedEvidenceRequest<'_>>,
    ) -> Outcome<Option<RecordedExamples>> {
        request
            .map(
                |RecordedEvidenceRequest {
                     filename,
                     allow_toolchain_change,
                 }| {
                    let evidence = evidence::load(
                        &self.path,
                        &self.commit,
                        filename,
                        self.comparison.historical(),
                        allow_toolchain_change,
                    )?;
                    Ok(RecordedExamples {
                        filename: filename.to_owned(),
                        evidence,
                    })
                },
            )
            .transpose()
    }

    pub(crate) fn render(
        &self,
        projection: Projection,
        evidence_request: Option<RecordedEvidenceRequest<'_>>,
    ) -> Outcome<Value> {
        let evidence = self.record(evidence_request)?;
        let mut report = self.comparison.render(
            projection,
            evidence.as_ref().map(RecordedExamples::receipt_input),
        )?;
        report["base_commit"] = json!(self.commit);
        Ok(report)
    }

    pub(crate) fn prepare_release(
        self,
        plan: Option<&plan::PreparedPlan>,
        explicit: &BTreeSet<Id>,
        target: Option<Id>,
        evidence_request: Option<RecordedEvidenceRequest<'_>>,
    ) -> Outcome<ReleaseComparison> {
        let evidence = self.record(evidence_request)?;
        let revisions = self.comparison.select_revisions(plan, explicit, target)?;
        self.comparison
            .require_verifier_approval(&self.commit, &revisions)?;
        Ok(ReleaseComparison {
            source: self,
            evidence,
            revisions,
            target,
        })
    }
}

pub(crate) struct ReleaseComparison {
    source: GitComparison,
    evidence: Option<RecordedExamples>,
    revisions: plan::Revisions,
    target: Option<Id>,
}

impl ReleaseComparison {
    pub(crate) fn revised_requirements(&self) -> &BTreeSet<Id> {
        &self.revisions.requirements
    }

    pub(crate) fn baseline(&self) -> (&str, &Graph) {
        (&self.source.commit, self.source.comparison.historical())
    }

    pub(crate) fn require_preservation(&self, verified: &VerifiedArtifact) -> Outcome<Value> {
        self.source.comparison.require_preservation(
            &self.source.commit,
            verified,
            &self.revisions,
            self.target,
            self.evidence.as_ref().map(RecordedExamples::receipt_input),
        )
    }
}
