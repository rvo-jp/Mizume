use crate::{
    call_policy::CallPolicy,
    check::{CheckedGraph, PendingDelegation, validate, validate_transition},
    diagnostic::{Diagnostic, RevisionConflict},
    effects::PendingFileEffects,
    identity::{self, TrackedIds},
    model::{ArchiveTargets, Graph, Id, Input, Node, PathPolicySource, ReturnValue, Substitution},
    native::{
        self, Observations, RetargetedCExamples, ReuseCounts, SessionEvidence, Verification,
        c_interface::approval, snapshot_repair,
    },
    refactor::{
        BindCArgument, BoundCArgument, BytePipelines, CallArgumentChange, CallArgumentReceipt,
        CompatibilityPredicate, ExportedPipeline, ExposeResultDetails, ExposedResultDetails,
        InheritedReferenceExamples, LiteralSelection, MigrationReceipt, PackParameters,
        PackedParameters, PublicMigration, ReferenceRecordExamples,
    },
    review::{
        Baseline, Comparison, Projection, Section, evidence, plan, proofs,
        release_policy::{Preflight, retention_unavailable},
        result_equivalence,
    },
    store::{SaveError, Store, fingerprint, load_snapshot},
};
use serde::{Deserialize, Serialize};
use std::{cell::OnceCell, collections::BTreeSet, path::Path, sync::Arc};

pub type Failure = Vec<Diagnostic>;
pub type Outcome<T> = Result<T, Failure>;

pub fn failure(
    code: &'static str,
    node: impl Into<Option<Id>>,
    message: impl Into<String>,
) -> Failure {
    vec![Diagnostic::new(code, node, message)]
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct DerivedExample {
    from_requirement: Id,
    function: Id,
    statement: String,
    inputs: Option<Vec<DerivedInput>>,
    expected_result: Option<ReturnValue>,
    substitute: Option<Substitution>,
    #[serde(default)]
    retained: bool,
}

impl DerivedExample {
    pub(crate) fn retained_direct_for(&self, target: Id) -> bool {
        self.function == target && self.retained && self.substitute.is_none()
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum DerivedInput {
    Original { from_input: usize },
    Value(Input),
}

pub struct Kernel {
    store: Store,
    committed: Arc<Graph>,
    draft: Option<Draft>,
    session_evidence: Option<SessionEvidence>,
    proof_evidence: Option<proofs::Evidence>,
    review_cache: Option<(String, Comparison)>,
}

struct Draft {
    graph: Graph,
    held_checks: Option<EditChecks>,
    verify_on_commit: bool,
}

#[derive(Clone)]
pub(crate) struct EditChecks {
    pub verify: bool,
    pub reuse: bool,
    pub repair_from_base: bool,
    pub policy: Option<CallPolicy>,
    pub migration: Option<PublicMigration>,
}

#[derive(Clone, Copy)]
pub(crate) enum BatchVerification {
    Ordinary,
    VerifiedEdit,
    RecheckExamples,
}

impl BatchVerification {
    pub(crate) fn is_specialized(self) -> bool {
        !matches!(self, Self::Ordinary)
    }

    fn runs_saved_examples(self, requested: bool) -> bool {
        match self {
            Self::Ordinary => requested,
            Self::VerifiedEdit => false,
            Self::RecheckExamples => true,
        }
    }
}

struct CheckedExamples {
    receipt: EditVerification,
    observations: Observations,
    repaired: Option<Graph>,
}

#[derive(Serialize)]
pub(crate) struct EditVerification {
    verified_requirements: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    snapshot_repair: Option<snapshot_repair::Repair>,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_alias_examples_count: Option<usize>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pending_file_effects: Vec<PendingFileEffects>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pending_delegations: Vec<PendingDelegation>,
    #[serde(flatten)]
    reuse: Option<ReuseCounts>,
}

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

pub(crate) struct PreparedRelease {
    commit: PreparedCommit,
    comparison: Option<(String, Comparison)>,
    probe: native::release_probe::Prepared,
    baseline_evidence: Option<(String, evidence::Evidence)>,
    plan: Option<plan::PreparedPlan>,
    revisions: plan::Revisions,
    revision_target: Option<Id>,
}

pub(crate) struct VerifiedRelease {
    commit: PreparedCommit,
    pub(crate) probe: Option<native::release_probe::Receipt>,
}

impl VerifiedRelease {
    pub(crate) fn receipt(&self) -> &Commit {
        &self.commit.receipt
    }
}

struct PreparedCommit {
    receipt: Commit,
    preflight_allocation_nonce: Option<identity::Tag>,
    tracked_ids: Option<TrackedIds>,
    // The prepared commit belongs to a single immutable release candidate.
    // Once needed, use its saved form for all receipts and baseline checks.
    saved_graph: OnceCell<Arc<Graph>>,
}

fn project_open_error(error: std::io::Error) -> Failure {
    let code = if error.kind() == std::io::ErrorKind::WouldBlock {
        "project_busy"
    } else {
        "open_failed"
    };
    failure(code, None, error.to_string())
}

impl Kernel {
    pub fn open(path: &Path) -> Outcome<Self> {
        Self::open_store(Store::open(path))
    }

    pub(crate) fn open_agent(path: &Path) -> Outcome<Self> {
        Self::open_store(Store::open_agent(path))
    }

    fn open_store(store: std::io::Result<Store>) -> Outcome<Self> {
        let mut store = store.map_err(project_open_error)?;
        let committed = store
            .load_initial()
            .map_err(|error| failure("load_failed", None, error.to_string()))?;
        validate(&committed)?;
        Ok(Self {
            store,
            committed: Arc::new(committed),
            draft: None,
            session_evidence: None,
            proof_evidence: None,
            review_cache: None,
        })
    }

    pub(crate) fn refresh_agent_snapshot(&mut self) -> Outcome<bool> {
        if self.draft.is_some() {
            return Err(failure(
                "transaction_active",
                None,
                "finish or discard the held draft before opening a new view",
            ));
        }
        if self.store.holds_session_lock() {
            return Ok(false);
        }
        let fresh = Self::open_agent(self.store.path())?;
        if self.committed == fresh.committed {
            self.store = fresh.store;
            return Ok(false);
        }
        *self = fresh;
        Ok(true)
    }

    pub(crate) fn agent_write<T>(
        &mut self,
        operation: impl FnOnce(&mut Self) -> Outcome<T>,
    ) -> Outcome<T> {
        let scoped = self.store.begin_request().map_err(project_open_error)?;
        let result = operation(self);
        if scoped {
            self.store.finish_request();
        }
        result
    }

    pub fn committed(&self) -> &Graph {
        &self.committed
    }

    pub(crate) fn snapshot_sha256(&self) -> Outcome<String> {
        fingerprint(self.committed())
            .map_err(|error| failure("snapshot_fingerprint_failed", None, error.to_string()))
    }

    pub(crate) fn record_proofs(&self) -> Outcome<native::equivalence::proof_receipt::Receipt> {
        if !proofs::has_checks(&self.committed) {
            return Err(failure(
                "no_proof_requirements",
                None,
                "retain a result equivalence or postcondition before recording proofs",
            ));
        }
        native::equivalence::proof_receipt::record(|| {
            proofs::verify(self.store.path(), &self.committed, None).map(|_| ())
        })
    }

    pub(crate) fn track_ids(&mut self) -> Outcome<u32> {
        let revision = self.committed.revision;
        if self.committed.tracked_ids.is_some() {
            return Ok(revision);
        }
        let identities = TrackedIds::start(Id(self.committed.next_id))?;
        self.begin(revision)?;
        self.draft_mut()?.tracked_ids = Some(identities);
        Ok(self.commit(None, None)?.revision)
    }

    pub(crate) fn verify_graph<'a>(
        &self,
        graph: &'a Graph,
        reuse: bool,
        retargeted: Option<&RetargetedCExamples>,
    ) -> Outcome<Verification<'a>> {
        let evidence = self.session_evidence.as_ref().filter(|_| reuse);
        native::verify_in_session(graph, evidence, retargeted)
    }

    fn check_edit_examples(
        &self,
        checks: &EditChecks,
        retargeted: Option<&RetargetedCExamples>,
    ) -> Outcome<CheckedExamples> {
        let draft = self.draft()?;
        let mut report = self.verify_graph(draft, checks.reuse, retargeted)?;
        let has_proofs = proofs::has_checks(draft);
        let mut passed = report.passed_requirements_with_proofs(has_proofs);
        let mut repaired = None;
        let mut snapshot_repair = None;
        if let Err(diagnostics) = &mut passed
            && checks.repair_from_base
        {
            let mut proof_batch = proofs::ProofBatch::new(self.store.path());
            let mut check = |candidate: &Graph| {
                self.verify_repair_candidate(candidate, checks.reuse, &mut proof_batch)
            };
            let check_candidate =
                has_proofs.then_some(&mut check as &mut dyn FnMut(&Graph) -> Outcome<bool>);
            let (repair, _) = snapshot_repair::propose_from_base(
                draft,
                &self.committed,
                &report,
                check_candidate,
            )
            .map_err(|details| {
                let mut combined = std::mem::take(diagnostics);
                combined.extend(details);
                combined
            })?;
            let trial = repaired.insert(draft.clone());
            for &id in repair.nodes() {
                trial.nodes.insert(id, self.committed.nodes[&id].clone());
            }
            report = self.verify_graph(trial, checks.reuse, retargeted)?;
            passed = report.passed_requirements();
            snapshot_repair = Some(repair);
        }
        let receipt = EditVerification {
            verified_requirements: passed?,
            snapshot_repair,
            verified_alias_examples_count: retargeted.map(|_| report.retargeted_check_count()),
            pending_file_effects: std::mem::take(&mut report.pending_file_effects),
            pending_delegations: std::mem::take(&mut report.pending_delegations),
            reuse: checks.reuse.then(|| report.reuse_counts()),
        };
        Ok(CheckedExamples {
            receipt,
            observations: report.into_observations(),
            repaired,
        })
    }

    pub(crate) fn remember_verification(&mut self, observed: Observations) {
        self.session_evidence = SessionEvidence::new(Arc::clone(&self.committed), observed);
    }

    pub(crate) fn proof_context(&self, reuse: bool) -> proofs::CheckContext<'_> {
        proofs::CheckContext::new(
            self.store.path(),
            &self.committed,
            self.proof_evidence(reuse),
        )
    }

    pub(crate) fn remember_proof_checks(
        &mut self,
        equality: &[result_equivalence::Check],
        postconditions: &[proofs::Check],
    ) {
        self.proof_evidence =
            proofs::Evidence::new(Arc::clone(&self.committed), equality, postconditions);
    }

    fn proof_evidence(&self, reuse: bool) -> Option<&proofs::Evidence> {
        self.proof_evidence.as_ref().filter(|_| reuse)
    }

    fn verify_repair_candidate(
        &self,
        draft: &Graph,
        reuse: bool,
        batch: &mut proofs::ProofBatch<'_>,
    ) -> Outcome<bool> {
        let candidate = self.prepare_proof_candidate(draft)?;
        match batch
            .context(&candidate, self.proof_evidence(reuse))
            .verify()
        {
            Ok(_) => Ok(true),
            Err(diagnostics) if diagnostics.iter().all(Diagnostic::failed_candidate_check) => {
                Ok(false)
            }
            Err(diagnostics) => Err(diagnostics),
        }
    }

    pub(crate) fn verify_draft_proofs(&self, reuse: bool) -> Outcome<proofs::Verified> {
        self.verify_edit_proofs(self.draft()?, reuse)
    }

    fn verify_edit_proofs(&self, draft: &Graph, reuse: bool) -> Outcome<proofs::Verified> {
        if !proofs::has_checks(draft) {
            return Ok(proofs::Verified::default());
        }
        let candidate = self.prepare_proof_candidate(draft)?;
        proofs::verify(self.store.path(), &candidate, self.proof_evidence(reuse))
    }

    fn prepare_proof_candidate(&self, draft: &Graph) -> Outcome<Graph> {
        validate(draft)?;
        let mut candidate = draft.clone();
        candidate.tracked_ids = identity::after_edits(draft, Id(self.committed.next_id))?;
        Ok(candidate)
    }

    pub(crate) fn git_snapshot(&self, reference: &str) -> Outcome<(String, Graph)> {
        let resolved;
        let reference = if reference == "HEAD" {
            resolved = crate::history::head(self.directory())?;
            resolved.as_str()
        } else {
            reference
        };
        crate::history::snapshot_at(self.store.path(), reference)
    }

    pub fn directory(&self) -> &Path {
        self.store.directory()
    }

    pub fn draft(&self) -> Outcome<&Graph> {
        Ok(&self.draft.as_ref().ok_or_else(no_transaction)?.graph)
    }

    fn draft_mut(&mut self) -> Outcome<&mut Graph> {
        Ok(&mut self.draft.as_mut().ok_or_else(no_transaction)?.graph)
    }

    pub fn begin(&mut self, revision: u32) -> Outcome<()> {
        self.begin_from(revision, None)
    }

    pub(crate) fn begin_from(&mut self, revision: u32, shared: Option<&Graph>) -> Outcome<()> {
        self.check_begin(revision)?;
        let source = shared.unwrap_or(self.committed.as_ref());
        debug_assert_eq!(source.revision, revision);
        self.draft = Some(Draft {
            graph: source.clone(),
            held_checks: None,
            verify_on_commit: false,
        });
        Ok(())
    }

    fn check_begin(&self, revision: u32) -> Outcome<()> {
        self.require_no_draft()?;
        self.require_revision(revision)
    }

    pub(crate) fn require_no_draft(&self) -> Outcome<()> {
        if self.draft.is_some() {
            return Err(active_transaction());
        }
        Ok(())
    }

    pub(crate) fn require_revision(&self, revision: u32) -> Outcome<()> {
        if revision != self.committed.revision {
            let current = self.committed.revision;
            let mut diagnostic = Diagnostic::new(
                "stale_revision",
                None,
                format!("current revision is {current}"),
            );
            diagnostic.revision = Some(RevisionConflict {
                requested: revision,
                current,
            });
            return Err(vec![diagnostic]);
        }
        Ok(())
    }

    pub(crate) fn begin_held(&mut self, revision: u32, checks: EditChecks) -> Outcome<()> {
        self.begin(revision)?;
        self.draft.as_mut().expect("a draft was opened").held_checks = Some(checks);
        Ok(())
    }

    pub(crate) fn resume_checks(&self, revision: u32) -> Outcome<EditChecks> {
        self.held_checks(revision).cloned()
    }

    pub(crate) fn discard_held(&mut self, revision: u32) -> Outcome<()> {
        self.held_checks(revision)?;
        self.rollback()
    }

    fn held_checks(&self, revision: u32) -> Outcome<&EditChecks> {
        self.require_revision(revision)?;
        self.draft
            .as_ref()
            .and_then(|draft| draft.held_checks.as_ref())
            .ok_or_else(|| {
                failure(
                    "no_held_draft",
                    None,
                    "start an edit with draft:keep in this session",
                )
            })
    }

    pub fn rollback(&mut self) -> Outcome<()> {
        self.draft.take().ok_or_else(no_transaction)?;
        Ok(())
    }

    pub fn insert(&mut self, node: Node) -> Outcome<Id> {
        insert_node(self.draft_mut()?, node)
    }

    pub(crate) fn implement_delegation(
        &mut self,
        requirement: Id,
        inherit_examples: bool,
    ) -> Outcome<crate::refactor::delegation::SynthesizedDelegations> {
        let committed = Arc::clone(&self.committed);
        crate::refactor::delegation::implement(
            self.draft_mut()?,
            &committed,
            requirement,
            inherit_examples,
        )
    }

    pub(crate) fn implement_byte_fold(
        &mut self,
        function: Id,
        update: Id,
    ) -> Outcome<crate::refactor::byte_fold::Implemented> {
        crate::refactor::byte_fold::implement(self.draft_mut()?, function, update)
    }

    pub(crate) fn implement_file_fold(
        &mut self,
        spec: crate::refactor::file_fold::FileFold,
    ) -> Outcome<crate::refactor::file_fold::ImplementedFold> {
        spec.apply(self.draft_mut()?)
    }

    pub(crate) fn implement_file_reductions(
        &mut self,
        reductions: crate::refactor::file_fold::FileReductions,
    ) -> Outcome<crate::refactor::file_fold::ImplementedFold> {
        reductions.apply(self.draft_mut()?)
    }

    pub(crate) fn inherit_c_examples(
        &mut self,
        id: Id,
        from_export: Option<Id>,
    ) -> Outcome<crate::refactor::InheritedCExamples> {
        let base = Arc::clone(&self.committed);
        let from = from_export.map(|source| (base.as_ref(), source));
        crate::refactor::inherit_c_examples(self.draft_mut()?, id, from)
    }

    pub(crate) fn import_c_header(
        &mut self,
        header: &str,
        imports: Vec<native::c_interface::ImportSpec>,
    ) -> Outcome<Vec<native::c_interface::DeclaredImport>> {
        let mut trial = self.draft()?.clone();
        let symbols: Vec<_> = imports.iter().map(|spec| spec.symbol.clone()).collect();
        let prototypes = crate::native::c_interface::inspect(self.directory(), header, &symbols)?;
        let mut declared = Vec::new();
        let mut replaced = BTreeSet::new();
        for (prototype, mut spec) in prototypes.iter().zip(imports) {
            let existing = spec.id;
            let wrapper = spec.wrapper.take();
            let node = crate::native::c_interface::bind(&trial, prototype, spec)?;
            let id = if let Some(id) = existing {
                if !matches!(trial.nodes.get(&id), Some(Node::CImport { .. }))
                    || !replaced.insert(id)
                {
                    return Err(failure(
                        "invalid_c_binding_target",
                        id,
                        "select a distinct existing C import",
                    ));
                }
                trial.nodes.insert(id, node);
                id
            } else {
                insert_node(&mut trial, node)?
            };
            let wrapper = wrapper
                .map(|wrapper| {
                    native::c_interface::contract::forward_import(&mut trial, id, wrapper)
                })
                .transpose()?;
            declared.push(native::c_interface::DeclaredImport {
                symbol: prototype.symbol.clone(),
                id,
                wrapper,
            });
        }
        validate(&trial)?;
        crate::native::c_interface::confirm(
            self.directory(),
            header,
            &trial,
            true,
            declared.iter().map(|import| import.id),
        )?;
        *self.draft_mut()? = trial;
        Ok(declared)
    }

    pub(crate) fn update_native_archive(
        &mut self,
        id: Id,
        header: &str,
        sha256: Option<String>,
        targets: Option<ArchiveTargets>,
        import_invalidations: Vec<native::c_interface::ImportInvalidation>,
    ) -> Outcome<usize> {
        let mut trial = self.draft()?.clone();
        let Some(prior @ Node::NativeArchive { name, .. }) = trial.nodes.get(&id) else {
            return Err(failure(
                "invalid_native_archive_reference",
                id,
                "select an existing native archive dependency",
            ));
        };
        let archive = Node::NativeArchive {
            name: name.clone(),
            sha256,
            targets,
        };
        let changed_version = prior != &archive;
        trial.nodes.insert(id, archive);
        native::c_interface::refresh_invalidations(
            &mut trial,
            id,
            changed_version,
            import_invalidations,
        )?;
        validate(&trial)?;
        let checked = native::c_interface::confirm_archive_imports(
            self.directory(),
            header,
            &trial,
            id,
            false,
        )?;
        *self.draft_mut()? = trial;
        Ok(checked)
    }

    pub(crate) fn export_c_header(
        &mut self,
        header: &str,
        exports: Vec<crate::native::c_interface::ExportSpec>,
    ) -> Outcome<Vec<(String, Id)>> {
        let mut trial = self.draft()?.clone();
        let symbols: Vec<_> = exports.iter().map(|spec| spec.symbol.clone()).collect();
        let prototypes = crate::native::c_interface::inspect(self.directory(), header, &symbols)?;
        let mut declared = Vec::new();
        for (prototype, spec) in prototypes.iter().zip(exports) {
            let node = crate::native::c_interface::bind_export(&trial, prototype, spec.function)?;
            let id = if let Some(id) = spec.id {
                if !matches!(trial.nodes.get(&id), Some(Node::CExport { symbol, result: None, .. }) if symbol == &spec.symbol)
                {
                    return Err(failure(
                        "invalid_c_binding_target",
                        id,
                        "select the existing scalar C export with this symbol",
                    ));
                }
                trial.nodes.insert(id, node);
                id
            } else {
                insert_node(&mut trial, node)?
            };
            declared.push((spec.symbol, id));
        }
        validate(&trial)?;
        crate::native::c_interface::confirm(
            self.directory(),
            header,
            &trial,
            false,
            declared.iter().map(|&(_, id)| id),
        )?;
        *self.draft_mut()? = trial;
        Ok(declared)
    }

    pub(crate) fn declare_c_contracts(
        &mut self,
        header: &str,
        module: String,
        contracts: Vec<native::c_interface::contract::ContractSpec>,
    ) -> Outcome<(Id, Vec<native::c_interface::contract::DeclaredContract>)> {
        let mut trial = self.draft()?.clone();
        let symbols: Vec<_> = contracts.iter().map(|spec| spec.symbol.clone()).collect();
        let prototypes = native::c_interface::inspect(self.directory(), header, &symbols)?;
        let declared = prototypes
            .iter()
            .zip(contracts)
            .map(|(prototype, spec)| {
                native::c_interface::contract::declare(&mut trial, prototype, spec)
            })
            .collect::<Outcome<Vec<_>>>()?;
        let functions: Vec<_> = declared.iter().map(|contract| contract.function).collect();
        let module = insert_node(
            &mut trial,
            Node::Module {
                name: module,
                functions: functions.clone(),
                exports: functions,
                records: Vec::new(),
                opaque_records: Vec::new(),
                contracts: Vec::new(),
                formats: Vec::new(),
            },
        )?;
        validate(&trial)?;
        native::c_interface::confirm(
            self.directory(),
            header,
            &trial,
            false,
            declared.iter().map(|contract| contract.export),
        )?;
        *self.draft_mut()? = trial;
        Ok((module, declared))
    }

    pub(crate) fn retain_c_observations(&mut self, filename: &str) -> Outcome<serde_json::Value> {
        let directory = self.store.directory().to_path_buf();
        crate::review::retain_library_observations(self.draft_mut()?, &directory, filename)
    }

    pub(crate) fn export_c_byte_pipelines(
        &mut self,
        pipelines: BytePipelines,
    ) -> Outcome<Vec<ExportedPipeline>> {
        let path = self.store.path().to_path_buf();
        pipelines.apply(self.draft_mut()?, &path)
    }

    pub(crate) fn plan_c_byte_pipeline(
        &mut self,
        plan: crate::refactor::PipelinePlan,
    ) -> Outcome<crate::refactor::PlannedPipeline> {
        let path = self.store.path().to_path_buf();
        plan.apply(self.draft_mut()?, &path)
    }

    pub(crate) fn complete_call(
        &mut self,
        function: Id,
        library: Id,
        byte_fold: bool,
        native_oracle: Option<crate::refactor::synthesis::Oracle>,
    ) -> Outcome<(crate::refactor::synthesis::Completion, Vec<Id>)> {
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        crate::refactor::synthesis::complete(
            draft,
            &self.committed,
            function,
            library,
            byte_fold,
            native_oracle,
            path,
        )
    }

    pub(crate) fn complete_affine(
        &mut self,
        function: Id,
        reference: Option<&str>,
    ) -> Outcome<(crate::refactor::affine::Completion, Vec<Id>)> {
        if let Some(reference) = reference {
            self.draft()?;
            let (commit, approved) = crate::history::snapshot_at(self.store.path(), reference)?;
            crate::refactor::affine::from_reference(self.draft_mut()?, function, &approved, commit)
        } else {
            crate::refactor::affine::complete(self.draft_mut()?, function)
        }
    }

    pub(crate) fn complete_integer_holes(
        &mut self,
        spec: crate::refactor::integer_holes::IntegerHoles,
    ) -> Outcome<(crate::refactor::integer_holes::Completion, Vec<Id>)> {
        self.draft()?;
        let path = self.store.path();
        let (commit, approved) = crate::history::snapshot_at(path, &spec.reference_commit)?;
        let first_fresh = Id(self.committed.next_id);
        crate::refactor::integer_holes::complete(
            &mut self.draft.as_mut().expect("a draft is open").graph,
            &approved,
            spec,
            commit,
            |candidate| {
                let mut graph = candidate.clone();
                graph.tracked_ids = identity::after_edits(candidate, first_fresh)?;
                proofs::verify(path, &graph, None).map(|_| ())
            },
        )
    }

    pub(crate) fn complete_pinned_result(
        &mut self,
        selection: crate::refactor::pinned_result::Selection,
    ) -> Outcome<crate::refactor::pinned_result::Completion> {
        let draft = self.draft.as_mut().ok_or_else(no_transaction)?;
        let completion = crate::refactor::pinned_result::complete(&mut draft.graph, selection)?;
        draft.verify_on_commit = true;
        Ok(completion)
    }

    pub(crate) fn complete_dispatch(
        &mut self,
        function: Id,
        library: Id,
        flag: Id,
        retain_delegation: Option<String>,
    ) -> Outcome<(crate::refactor::dispatch::Completion, Vec<Id>)> {
        crate::refactor::dispatch::complete(
            self.draft_mut()?,
            function,
            library,
            flag,
            retain_delegation,
        )
    }

    pub(crate) fn bind_file_paths(&mut self, source: PathPolicySource) -> Outcome<usize> {
        crate::effects::bind_file_paths(self.draft_mut()?, source)
    }

    pub(crate) fn enforce_file_policy(
        &mut self,
        requirement: Id,
    ) -> Outcome<crate::effects::routing::Routing> {
        crate::effects::routing::enforce(self.draft_mut()?, requirement)
    }

    pub(crate) fn enforce_call_scope(
        &mut self,
        requirement: Id,
    ) -> Outcome<crate::refactor::scope::ScopeRepair> {
        let base = Arc::clone(&self.committed);
        crate::refactor::scope::enforce(self.draft_mut()?, &base, requirement)
    }

    pub(crate) fn enforce_call_contracts(
        &mut self,
    ) -> Outcome<crate::refactor::call_contracts::CallRepairs> {
        let base = Arc::clone(&self.committed);
        crate::refactor::call_contracts::enforce(self.draft_mut()?, &base)
    }

    pub(crate) fn enforce_parameter_flow(
        &mut self,
        requirement: Id,
    ) -> Outcome<crate::refactor::parameter_flow::Repair> {
        let base = Arc::clone(&self.committed);
        crate::refactor::parameter_flow::enforce(self.draft_mut()?, &base, requirement)
    }

    pub(crate) fn enforce_parameter_flow_violations(
        &mut self,
    ) -> Outcome<Vec<crate::refactor::parameter_flow::Repair>> {
        let base = Arc::clone(&self.committed);
        crate::refactor::parameter_flow::enforce_violations(self.draft_mut()?, &base)
    }

    pub(crate) fn derive_example(&mut self, spec: DerivedExample) -> Outcome<Id> {
        let source = self
            .draft()?
            .nodes
            .get(&spec.from_requirement)
            .ok_or_else(|| missing_node(spec.from_requirement))?;
        let Node::Requirement {
            expected_result: Some(original_result),
            inputs: original_inputs,
            ..
        } = source
        else {
            return Err(failure(
                "expected_function_example",
                spec.from_requirement,
                "select a saved function return example",
            ));
        };
        let inputs = match spec.inputs {
            None => original_inputs.clone(),
            Some(inputs) => inputs
                .into_iter()
                .map(|input| match input {
                    DerivedInput::Value(value) => Ok(value),
                    DerivedInput::Original { from_input } => {
                        original_inputs.get(from_input).cloned().ok_or_else(|| {
                            failure(
                                "invalid_example_input",
                                spec.from_requirement,
                                format!("the source example has no input at index {from_input}"),
                            )
                        })
                    }
                })
                .collect::<Outcome<Vec<_>>>()?,
        };
        let expected_result = spec
            .expected_result
            .unwrap_or_else(|| original_result.clone());
        self.insert(Node::return_example(
            spec.statement,
            vec![spec.function],
            inputs,
            expected_result,
            spec.substitute,
            spec.retained,
        ))
    }

    pub(crate) fn derive_compatibility_predicate(
        &mut self,
        spec: CompatibilityPredicate,
    ) -> Outcome<Id> {
        spec.apply(self.draft_mut()?)
    }

    pub(crate) fn inherit_reference_examples(
        &mut self,
        spec: ReferenceRecordExamples,
    ) -> Outcome<InheritedReferenceExamples> {
        self.draft()?;
        let (commit, reference) = crate::history::reference_snapshot_at(
            self.store.path(),
            &spec.reference_commit,
            &spec.reference_snapshot,
        )?;
        let base = Arc::clone(&self.committed);
        spec.apply(self.draft_mut()?, &base, &reference, commit)
    }

    pub fn replace(&mut self, id: Id, node: Node) -> Outcome<()> {
        let graph = self.draft_mut()?;
        let old = graph.nodes.get(&id).ok_or_else(|| missing_node(id))?;
        if old.role() != node.role() {
            return Err(failure(
                "wrong_replacement_kind",
                id,
                "replacement must have the same node role",
            ));
        }
        if matches!(old, Node::Requirement { retained: true, .. }) && *old != node {
            return Err(retained_requirement(id));
        }
        native::c_interface::require_unchanged_invalidation(graph, id, old, &node)?;
        graph.nodes.insert(id, node);
        Ok(())
    }

    pub fn remove(&mut self, id: Id) -> Outcome<()> {
        let nodes = &mut self.draft_mut()?.nodes;
        match nodes.get(&id) {
            Some(Node::Requirement { retained: true, .. }) => Err(retained_requirement(id)),
            Some(_) => {
                nodes.remove(&id);
                Ok(())
            }
            None => Err(missing_node(id)),
        }
    }

    pub fn set_requirement_retained(&mut self, id: Id, value: bool) -> Outcome<()> {
        match self.draft_mut()?.nodes.get_mut(&id) {
            Some(Node::Requirement { retained, .. }) => {
                *retained = value;
                Ok(())
            }
            Some(_) => Err(failure(
                "expected_requirement",
                id,
                "select a requirement node",
            )),
            None => Err(missing_node(id)),
        }
    }

    pub(crate) fn export_function(&mut self, module: Id, function: Id) -> Outcome<()> {
        let graph = self.draft_mut()?;
        match graph.nodes.get(&module) {
            Some(Node::Module { .. }) => {}
            Some(_) => {
                return Err(failure(
                    "expected_module",
                    module,
                    "select a module to add the public function",
                ));
            }
            None => return Err(missing_node(module)),
        }
        match graph.nodes.get(&function) {
            Some(Node::Function { .. }) => {}
            Some(_) => {
                return Err(failure(
                    "expected_function",
                    function,
                    "select a function to export",
                ));
            }
            None => return Err(missing_node(function)),
        }
        let owner = graph.nodes.iter().find_map(|(&id, node)| {
            if id != module
                && matches!(node, Node::Module { functions, .. } if functions.contains(&function))
            {
                Some(id)
            } else {
                None
            }
        });
        if let Some(owner) = owner {
            return Err(failure(
                "function_owned_by_module",
                function,
                format!("function is already a member of module {owner}"),
            ));
        }
        let Some(Node::Module {
            functions, exports, ..
        }) = graph.nodes.get_mut(&module)
        else {
            unreachable!("the target module was checked above");
        };
        if !functions.contains(&function) {
            functions.push(function);
        }
        if !exports.contains(&function) {
            exports.push(function);
        }
        Ok(())
    }

    pub fn set_entry(&mut self, entry: Option<Id>) -> Outcome<()> {
        self.draft_mut()?.entry = entry;
        Ok(())
    }

    pub fn repair_literal(&mut self) -> Outcome<(crate::native::Applied, Vec<Id>)> {
        crate::native::repair_literal(self.draft_mut()?)
    }

    pub fn repair_from_snapshot(
        &mut self,
        name: &str,
        retain: Option<&crate::native::snapshot_repair::ReferenceExample>,
    ) -> Outcome<(crate::native::snapshot_repair::Repair, Vec<Id>)> {
        self.draft()?;
        let reference = self.repair_reference(name)?;
        crate::native::snapshot_repair::repair(self.draft_mut()?, &reference, retain)
    }

    pub(crate) fn restore_result_fields(
        &mut self,
        requirement: Id,
        reference_commit: &str,
    ) -> Outcome<result_equivalence::Repair> {
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        result_equivalence::restore_fields(path, draft, requirement, reference_commit)
    }

    pub(crate) fn repair_reference(&self, name: &str) -> Outcome<Graph> {
        self.neighbor_snapshot(name, "invalid_repair_reference")
    }

    pub(crate) fn review(
        &mut self,
        baseline: Baseline<'_>,
        revision: Option<u32>,
        projection: Projection,
        evidence_name: Option<&str>,
        allow_toolchain_change: bool,
    ) -> Outcome<serde_json::Value> {
        if let Some(revision) = revision {
            self.require_revision(revision)?;
        }
        if matches!(
            projection.section,
            Section::Equivalence | Section::Postcondition
        ) && !matches!(&baseline, Baseline::Git(reference) if *reference != "HEAD")
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "proof review requires an exact Git base_commit",
            ));
        }
        match baseline {
            Baseline::Snapshot(name) => {
                if evidence_name.is_some() {
                    return Err(evidence::invalid(
                        "recorded evidence requires an exact Git commit",
                    ));
                }
                let base = self.neighbor_snapshot(name, "invalid_review_base")?;
                Comparison::prepare(base, Arc::clone(&self.committed))?.render(projection, None)
            }
            Baseline::Git(reference) => {
                if evidence_name.is_some() && reference == "HEAD" {
                    return Err(evidence::invalid(
                        "recorded evidence requires an exact Git commit",
                    ));
                }
                let requested = if reference == "HEAD" {
                    crate::history::head(self.directory())?
                } else {
                    reference.to_ascii_lowercase()
                };
                if self
                    .review_cache
                    .as_ref()
                    .is_none_or(|(commit, _)| *commit != requested)
                {
                    let (commit, base) =
                        crate::history::snapshot_at(self.store.path(), &requested)?;
                    let prepared = Comparison::prepare(base, Arc::clone(&self.committed))?;
                    self.review_cache = Some((commit, prepared));
                }
                let (commit, prepared) = self.review_cache.as_ref().expect("review was prepared");
                let evidence = evidence_name
                    .map(|name| {
                        evidence::load(
                            self.store.path(),
                            commit,
                            name,
                            prepared.historical(),
                            allow_toolchain_change,
                        )
                        .map(|evidence| (name, evidence))
                    })
                    .transpose()?;
                let mut report = prepared.render(
                    projection,
                    evidence.as_ref().map(|(name, evidence)| (*name, evidence)),
                )?;
                report["base_commit"] = serde_json::json!(commit);
                Ok(report)
            }
        }
    }

    pub fn recover(
        &mut self,
        revision: Option<u32>,
        approval: Option<&crate::native::history_repair::Approval>,
        preserve_reference: Option<&str>,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        if repair_independent && (approval.is_some() || preserve_reference.is_some()) {
            return Err(failure(
                "invalid_recovery_policy",
                None,
                "independent proof recovery uses the saved result conditions",
            ));
        }
        let instruction = crate::native::history_repair::Instruction::validate(
            revision,
            approval,
            preserve_reference,
        )?;
        self.begin(revision.unwrap_or(self.committed.revision))?;
        let result = (|| {
            let default = matches!(&instruction, native::history_repair::Instruction::Default);
            let current = native::verify(&self.committed)?;
            if repair_independent {
                current.passed_requirements_with_proofs(true)?;
                return self.recover_from_proof(
                    failure(
                        "no_module_result_regression",
                        None,
                        "no retained module result regression",
                    ),
                    true,
                );
            }
            let mut proof_batch = proofs::ProofBatch::new(self.store.path());
            let mut check = |candidate: &Graph| {
                self.verify_repair_candidate(candidate, false, &mut proof_batch)
            };
            let check_candidate = proofs::has_checks(&self.committed)
                .then_some(&mut check as &mut dyn FnMut(&Graph) -> Outcome<bool>);
            let plan = match native::history_repair::propose(
                &self.committed,
                self.store.path(),
                instruction,
                &current,
                check_candidate,
            ) {
                Ok(plan) => plan,
                Err(errors)
                    if default
                        && matches!(errors.as_slice(), [item] if item.code == "no_failing_function_example")
                        && self.committed.nodes.values().any(|node| {
                            matches!(
                                node,
                                Node::Requirement {
                                    retained: true,
                                    preserve_result_from: Some(_),
                                    ..
                                }
                            )
                        })
                        && current.passed_requirements_with_proofs(true).is_ok() =>
                {
                    return self.recover_from_proof(errors, false);
                }
                Err(errors) => return Err(errors),
            };
            let receipt = plan.receipt;
            for (id, node) in plan.replacements {
                self.replace(id, node)?;
            }
            for (expected, example) in plan.examples {
                let id = self.insert(example)?;
                debug_assert_eq!(id, expected);
            }
            self.finish_recovery(RecoveryDetails::Snapshot(receipt))
        })();
        if result.is_err() {
            self.rollback().expect("failed recovery retains its draft");
        }
        result
    }

    fn recover_from_proof(
        &mut self,
        no_failed_examples: Failure,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        let checks = result_equivalence::check(
            &mut self.proof_context(false),
            result_equivalence::Selection::DirectFunctions,
        );
        let Err(failed) = result_equivalence::require(&checks) else {
            return self.recover_from_module_proof(no_failed_examples, repair_independent);
        };
        if repair_independent {
            return Err(failed);
        }
        let [problem] = failed.as_slice() else {
            return Err(failed);
        };
        let Some((requirement, function, reference)) = checks
            .iter()
            .filter_map(result_equivalence::Check::direct_regression)
            .find(|(requirement, _, _)| Some(*requirement) == problem.node)
        else {
            return Err(failed);
        };
        if !matches!(
            self.committed.nodes.get(&requirement),
            Some(Node::Requirement { retained: true, .. })
        ) {
            return Err(failed);
        }
        let anchor_commit = crate::history::History::open(self.store.path(), &self.committed)?
            .anchor()
            .to_owned();
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        let expression =
            result_equivalence::restore_expression(path, draft, requirement, function, reference)?;
        let (restoration, verified_requirements) = if let Some(restored) = expression {
            let passed = native::verify(self.draft()?)?.passed_requirements_with_proofs(true)?;
            (
                ProofRestoration::Expression {
                    restored_expression: restored,
                },
                passed,
            )
        } else {
            let (restored_affine_body, passed) = self.complete_affine(function, Some(reference))?;
            (
                ProofRestoration::Affine {
                    restored_affine_body,
                },
                passed,
            )
        };
        self.finish_proof_recovery(
            anchor_commit,
            Some(reference),
            restoration,
            verified_requirements,
        )
    }

    fn recover_from_module_proof(
        &mut self,
        no_failed_examples: Failure,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        let checks = result_equivalence::check(
            &mut self.proof_context(false),
            result_equivalence::Selection::ModulesUntilFailure,
        );
        let Err(failed) = result_equivalence::require(&checks) else {
            return Err(no_failed_examples);
        };
        let Some(regression) = checks
            .iter()
            .find_map(result_equivalence::Check::module_regression)
        else {
            return Err(failed);
        };
        let anchor_commit = crate::history::History::open(self.store.path(), &self.committed)?
            .anchor()
            .to_owned();
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        let (reference, restoration) = if repair_independent {
            let restored_expressions = result_equivalence::restore_independent_module_expressions(
                path, draft, regression,
            )?;
            (
                None,
                ProofRestoration::Independent {
                    restored_expressions,
                },
            )
        } else {
            let Some(restored_expression) =
                result_equivalence::restore_module_expression(path, draft, &regression)?
            else {
                return Err(failed);
            };
            (
                Some(regression.commit),
                ProofRestoration::Expression {
                    restored_expression,
                },
            )
        };
        let passed = native::verify(self.draft()?)?.passed_requirements_with_proofs(true)?;
        self.finish_proof_recovery(anchor_commit, reference.as_deref(), restoration, passed)
    }

    fn finish_proof_recovery(
        &mut self,
        anchor_commit: String,
        reference: Option<&str>,
        restoration: ProofRestoration,
        verified_requirements: Vec<Id>,
    ) -> Outcome<RecoveryReceipt> {
        self.finish_recovery(RecoveryDetails::Proof(ProofRecovery {
            anchor_commit,
            reference_commit: reference.map(str::to_owned),
            restoration,
            verified_requirements,
        }))
    }

    fn finish_recovery(&mut self, recovery: RecoveryDetails) -> Outcome<RecoveryReceipt> {
        let proofs = self.verify_draft_proofs(false)?;
        let anchor = match &recovery {
            RecoveryDetails::Snapshot(receipt) => &receipt.anchor_commit,
            RecoveryDetails::Proof(receipt) => &receipt.anchor_commit,
        };
        let current = self.store.load().map_err(|_| {
            failure(
                "history_anchor_changed",
                None,
                "could not re-read the locked snapshot",
            )
        })?;
        if current != *self.committed || crate::history::head(self.directory())? != *anchor {
            return Err(failure(
                "history_anchor_changed",
                None,
                "the snapshot or Git HEAD changed during recovery",
            ));
        }
        Ok(RecoveryReceipt {
            recovery,
            revision: self.commit(None, None)?.revision,
            proofs,
        })
    }

    pub fn merge_literals(
        &mut self,
        base: &str,
        incoming: &str,
    ) -> Outcome<(crate::refactor::merge::Merge, Vec<Id>)> {
        self.draft()?;
        let base = self.neighbor_snapshot(base, "invalid_merge_reference")?;
        let incoming = self.neighbor_snapshot(incoming, "invalid_merge_reference")?;
        crate::refactor::merge::merge(self.draft_mut()?, &base, &incoming)
    }

    pub(crate) fn import_module(
        &mut self,
        pin: &crate::module_import::ModuleSnapshot,
        name: &str,
    ) -> Outcome<crate::module_import::ImportedModule> {
        self.draft()?;
        let source = self.module_snapshot(pin, name)?;
        crate::module_import::copy(&source, name, self.draft_mut()?)
    }

    pub(crate) fn assemble_component(
        &mut self,
        file: &str,
        symbols: &[Id],
    ) -> Outcome<crate::component::Assembly> {
        let mut trial = self.draft()?.clone();
        let path = self.neighbor_file(file, ".component.json", "invalid_component_file")?;
        let component = std::fs::File::open(path)
            .map_err(|error| failure("invalid_component_file", None, error.to_string()))
            .and_then(|file| {
                serde_json::from_reader::<_, crate::component::Component>(file)
                    .map_err(|error| failure("invalid_component_file", None, error.to_string()))
            })?;
        let mut lineage = vec![file.to_owned()];
        let assembled = component.install(&mut trial, symbols, |source, name| {
            self.component_dependency(source, name, &mut lineage)
        })?;
        *self.draft_mut()? = trial;
        Ok(assembled)
    }

    fn component_dependency(
        &self,
        source: &crate::component::ModuleSource,
        name: &str,
        lineage: &mut Vec<String>,
    ) -> Outcome<Graph> {
        use crate::component::ModuleSource;

        match source {
            ModuleSource::Snapshot(pin) => self.module_snapshot(pin, name),
            ModuleSource::Component(pin) => Ok(self.pinned_component(pin, lineage, false)?.graph),
        }
    }

    fn pinned_component(
        &self,
        pin: &crate::component::ComponentPin,
        lineage: &mut Vec<String>,
        capture_declarations: bool,
    ) -> Outcome<crate::component::ComponentSnapshot> {
        let path =
            self.neighbor_file(&pin.component, ".component.json", "invalid_component_file")?;
        if !crate::digest::is_sha256(&pin.sha256) {
            return Err(failure(
                "invalid_component_file",
                None,
                "use a lowercase SHA-256 for the dependency component",
            ));
        }
        if lineage.contains(&pin.component) || lineage.len() >= 32 {
            let mut path = lineage.join(" -> ");
            path.push_str(" -> ");
            path.push_str(&pin.component);
            return Err(failure(
                "invalid_component_dependency_chain",
                None,
                format!("component chain must be acyclic and contain at most 32 files: {path}"),
            ));
        }
        let bytes = std::fs::read(path)
            .map_err(|error| failure("invalid_component_file", None, error.to_string()))?;
        if crate::digest::sha256_hex(&bytes) != pin.sha256 {
            return Err(failure(
                "component_source_changed",
                None,
                format!("{} does not match the specified SHA-256", pin.component),
            ));
        }
        let component: crate::component::Component = serde_json::from_slice(&bytes)
            .map_err(|error| failure("invalid_component_file", None, error.to_string()))?;
        let symbols = if capture_declarations {
            component.declarations()
        } else {
            Vec::new()
        };
        lineage.push(pin.component.clone());
        let mut graph = Graph::default();
        let assembled = component.install(&mut graph, &symbols, |source, name| {
            self.component_dependency(source, name, lineage)
        });
        lineage.pop();
        Ok(crate::component::ComponentSnapshot {
            graph,
            declarations: assembled?.symbols,
        })
    }

    pub(crate) fn update_module(
        &mut self,
        name: &str,
        from: &crate::component::ModuleSource,
        to: &crate::component::ModuleSource,
    ) -> Outcome<crate::module_import::UpdatedModule> {
        use crate::component::ModuleSource;

        self.draft()?;
        match (from, to) {
            (ModuleSource::Snapshot(from), ModuleSource::Snapshot(to)) => {
                let from = self.module_snapshot(from, name)?;
                let to = self.module_snapshot(to, name)?;
                crate::module_import::update(&from, &to, name, self.draft_mut()?)
            }
            (ModuleSource::Component(from), ModuleSource::Component(to)) => {
                let mut lineage = Vec::new();
                let from = self.pinned_component(from, &mut lineage, true)?;
                let to = self.pinned_component(to, &mut lineage, true)?;
                crate::module_import::update_component(&from, &to, name, self.draft_mut()?)
            }
            _ => Err(failure(
                "module_update_source_mismatch",
                None,
                "use two snapshots with shared IDs or two versions of the same component",
            )),
        }
    }

    fn module_snapshot(
        &self,
        pin: &crate::module_import::ModuleSnapshot,
        name: &str,
    ) -> Outcome<Graph> {
        use crate::module_import::{PinScope, fingerprint};

        let path = self.neighbor_snapshot_path(&pin.snapshot, "invalid_module_snapshot")?;
        if !crate::digest::is_sha256(&pin.sha256) || self.store.path() == path {
            return Err(failure(
                "invalid_module_snapshot",
                None,
                "use a separate snapshot and a lowercase SHA-256",
            ));
        }
        let mismatch = || {
            failure(
                "module_snapshot_changed",
                None,
                "the selected content does not match the specified SHA-256",
            )
        };
        match pin.scope {
            PinScope::Snapshot => crate::store::load_pinned_snapshot(&path, &pin.sha256)
                .map_err(|error| failure("load_failed", None, error.to_string()))?
                .ok_or_else(mismatch),
            PinScope::Module => {
                let graph = load_snapshot(&path)
                    .map_err(|error| failure("load_failed", None, error.to_string()))?;
                if fingerprint(&graph, name)? == pin.sha256 {
                    Ok(graph)
                } else {
                    Err(mismatch())
                }
            }
        }
    }

    fn neighbor_snapshot(&self, name: &str, invalid_code: &'static str) -> Outcome<Graph> {
        load_snapshot(&self.neighbor_snapshot_path(name, invalid_code)?)
            .map_err(|err| failure("load_failed", None, err.to_string()))
    }

    fn neighbor_snapshot_path(
        &self,
        name: &str,
        invalid_code: &'static str,
    ) -> Outcome<std::path::PathBuf> {
        self.neighbor_file(name, ".spg.json", invalid_code)
    }

    fn neighbor_file(
        &self,
        name: &str,
        suffix: &str,
        invalid_code: &'static str,
    ) -> Outcome<std::path::PathBuf> {
        if !name.ends_with(suffix)
            || Path::new(name).file_name().and_then(|s| s.to_str()) != Some(name)
        {
            return Err(failure(
                invalid_code,
                None,
                format!("use a {suffix} filename in the project directory"),
            ));
        }
        Ok(self.directory().join(name))
    }

    pub fn change_call_argument(
        &mut self,
        change: CallArgumentChange,
    ) -> Outcome<CallArgumentReceipt> {
        change.apply(self.draft_mut()?)
    }

    pub(crate) fn reorder_parameters(
        &mut self,
        reorder: crate::refactor::ReorderParameters,
    ) -> Outcome<crate::refactor::ReorderedParameters> {
        reorder.apply(self.draft_mut()?)
    }

    pub(crate) fn propagate_parameter(
        &mut self,
        propagation: crate::refactor::parameter_flow::Propagation,
    ) -> Outcome<crate::refactor::parameter_flow::Propagated> {
        propagation.apply(self.draft_mut()?)
    }

    pub fn extract_parameter(
        &mut self,
        function: Id,
        literal: LiteralSelection,
        name: String,
    ) -> Outcome<(Id, usize)> {
        crate::refactor::extract_parameter(self.draft_mut()?, function, literal, name)
    }

    pub fn introduce_variant(&mut self, spec: PublicMigration) -> Outcome<(Id, Id, usize)> {
        crate::refactor::introduce_variant(self.draft_mut()?, spec)
    }

    pub(crate) fn scaffold_sum_match(
        &mut self,
        hole: Id,
        binding: Id,
    ) -> Outcome<crate::refactor::sum_match::ScaffoldedMatch> {
        crate::refactor::sum_match::scaffold(self.draft_mut()?, hole, binding)
    }

    pub(crate) fn extend_sum(
        &mut self,
        spec: crate::refactor::sum_match::ExtendSum,
    ) -> Outcome<crate::refactor::sum_match::ExtendedSum> {
        spec.apply(self.draft_mut()?)
    }

    pub(crate) fn pack_parameters(&mut self, spec: PackParameters) -> Outcome<PackedParameters> {
        spec.apply(self.draft_mut()?)
    }

    pub(crate) fn expose_return_details(
        &mut self,
        spec: ExposeResultDetails,
    ) -> Outcome<ExposedResultDetails> {
        let base = Arc::clone(&self.committed);
        spec.apply(self.draft_mut()?, &base)
    }

    pub fn bind_c_argument(&mut self, spec: BindCArgument) -> Outcome<BoundCArgument> {
        spec.apply(self.draft_mut()?)
    }

    pub fn diff(&self, base: Option<&Path>) -> Outcome<Diff> {
        match base {
            Some(path) => {
                let base = load_snapshot(path)
                    .map_err(|error| failure("load_failed", None, error.to_string()))?;
                validate(&base)?;
                Ok(Diff::between(&base, &self.committed))
            }
            None => Ok(Diff::between(&self.committed, self.draft()?)),
        }
    }

    pub fn commit(
        &mut self,
        policy: Option<&CallPolicy>,
        migration: Option<&PublicMigration>,
    ) -> Outcome<Commit> {
        if self.needs_commit_verification() {
            let checks = EditChecks {
                verify: true,
                reuse: false,
                repair_from_base: false,
                policy: policy.cloned(),
                migration: migration.cloned(),
            };
            let (commit, _) =
                self.finish_edit(&checks, BatchVerification::Ordinary, None, |_| Ok(()))?;
            return Ok(commit);
        }
        self.save_validated_draft(policy, migration)
    }

    fn needs_commit_verification(&self) -> bool {
        self.draft
            .as_ref()
            .is_some_and(|draft| draft.verify_on_commit)
    }

    fn save_validated_draft(
        &mut self,
        policy: Option<&CallPolicy>,
        migration: Option<&PublicMigration>,
    ) -> Outcome<Commit> {
        let (prepared, checked) =
            self.prepare_commit(policy, migration, true, identity::AllocationMode::Fresh)?;
        proofs::require_portable_postconditions(&self.committed, checked.graph())?;
        self.save_commit(prepared)
    }

    pub(crate) fn finish_edit(
        &mut self,
        checks: &EditChecks,
        verification: BatchVerification,
        retargeted: Option<&RetargetedCExamples>,
        check: impl FnOnce(&Self) -> Outcome<()>,
    ) -> Outcome<(Commit, Option<EditVerification>)> {
        let verify = checks.verify || self.needs_commit_verification();
        let mut examples = verification
            .runs_saved_examples(verify)
            .then(|| self.check_edit_examples(checks, retargeted))
            .transpose()?;
        let previous =
            if let Some(repaired) = examples.as_mut().and_then(|output| output.repaired.take()) {
                Some(std::mem::replace(self.draft_mut()?, repaired))
            } else {
                None
            };
        let result = (|| {
            let proofs = if verify || verification.is_specialized() {
                self.verify_draft_proofs(checks.reuse && !verification.is_specialized())?
            } else {
                proofs::Verified::default()
            };
            check(self)?;
            let mut commit =
                self.save_validated_draft(checks.policy.as_ref(), checks.migration.as_ref())?;
            commit.proofs = proofs;
            let receipt = examples.map(|output| {
                self.remember_verification(output.observations);
                output.receipt
            });
            Ok((commit, receipt))
        })();
        if result.is_err()
            && let Some(previous) = previous
        {
            // Keep edits supplied by the caller. A refused repair is only a trial.
            self.draft
                .as_mut()
                .expect("failed edit retains its draft")
                .graph = previous;
        }
        result
    }

    fn prepared_graph(&self, commit: &PreparedCommit, draft: &Graph) -> Arc<Graph> {
        Arc::clone(commit.saved_graph.get_or_init(|| {
            if commit.receipt.revision == self.committed.revision {
                return Arc::clone(&self.committed);
            }
            let mut saved = draft.clone();
            saved.tracked_ids = commit.tracked_ids.clone();
            saved.revision = commit.receipt.revision;
            Arc::new(saved)
        }))
    }

    pub(crate) fn release_library_evidence(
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

    pub(crate) fn prepare_release(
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

    pub(crate) fn verify_release(
        &self,
        mut prepared: PreparedRelease,
        artifact: &native::VerifiedArtifact,
        verified: &native::VerifiedRequirements,
        probe: Option<&native::release_probe::Approval>,
        history_independent: &[Id],
    ) -> Outcome<VerifiedRelease> {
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
        Ok(VerifiedRelease {
            commit: prepared.commit,
            probe,
        })
    }

    pub(crate) fn fingerprint_release(
        &self,
        draft: &Graph,
        release: &VerifiedRelease,
        approval_sha256: &str,
        output: &Path,
        artifact: &native::VerifiedArtifact,
    ) -> Outcome<Preflight> {
        let changed = || {
            failure(
                "release_preflight_changed",
                None,
                "the saved base no longer matches this session; reopen the project and preflight again",
            )
        };
        if !self.store.is_current(&self.committed) {
            return Err(changed());
        }
        let candidate = self.prepared_graph(&release.commit, draft);
        Preflight::new(
            &self.committed,
            &candidate,
            approval_sha256,
            output
                .file_name()
                .expect("validated release output filename"),
            artifact.sha256(),
            release.commit.preflight_allocation_nonce,
        )
    }

    pub(crate) fn detach_release_draft(&mut self) -> Outcome<Graph> {
        if self
            .draft
            .as_ref()
            .is_some_and(|draft| draft.held_checks.is_some())
        {
            return Err(active_transaction());
        }
        self.draft
            .take()
            .map(|draft| draft.graph)
            .ok_or_else(no_transaction)
    }

    pub(crate) fn finish_detached_release(
        &mut self,
        draft: Graph,
        release: VerifiedRelease,
    ) -> Outcome<(Commit, Option<native::release_probe::Receipt>)> {
        self.check_begin(draft.revision)?;
        self.draft = Some(Draft {
            graph: draft,
            held_checks: None,
            verify_on_commit: false,
        });
        let result = self.finish_release(release, false);
        if result.is_err() {
            self.rollback().expect("a failed release retains its draft");
        }
        result
    }

    pub(crate) fn finish_release(
        &mut self,
        release: VerifiedRelease,
        dry_run: bool,
    ) -> Outcome<(Commit, Option<native::release_probe::Receipt>)> {
        let commit = if dry_run || release.commit.receipt.revision == self.committed.revision {
            self.require_current_snapshot()?;
            self.rollback()?;
            release.commit.receipt
        } else {
            self.save_commit(release.commit)?
        };
        Ok((commit, release.probe))
    }

    pub(crate) fn require_current_snapshot(&self) -> Outcome<()> {
        if self.store.is_current(&self.committed) {
            Ok(())
        } else {
            Err(saved_snapshot_changed())
        }
    }

    fn prepare_commit(
        &self,
        policy: Option<&CallPolicy>,
        migration: Option<&PublicMigration>,
        advance: bool,
        allocation: identity::AllocationMode,
    ) -> Outcome<(PreparedCommit, CheckedGraph<'_>)> {
        let draft = self.draft()?;
        let checked = validate_transition(&self.committed, draft)?;
        let checked_calls = policy
            .map(|p| p.check(&self.committed, draft))
            .transpose()?;
        let verified_migration = migration
            .map(|m| m.check(&self.committed, draft))
            .transpose()?;
        let (revision, tracked_ids, preflight_allocation_nonce) = if advance {
            let revision = self.committed.revision.checked_add(1).ok_or_else(|| {
                failure(
                    "revision_exhausted",
                    None,
                    "no more revisions are available",
                )
            })?;
            let (tracked_ids, nonce) =
                identity::prepare_allocations(&self.committed, draft, allocation)?;
            (revision, tracked_ids, nonce)
        } else {
            (
                self.committed.revision,
                self.committed.tracked_ids.clone(),
                None,
            )
        };
        let prepared = PreparedCommit {
            receipt: Commit {
                revision,
                checked_calls,
                verified_migration,
                preservation: None,
                planned_requirements: None,
                native_headers: Vec::new(),
                history_independent: Vec::new(),
                proofs: proofs::Verified::default(),
            },
            tracked_ids,
            preflight_allocation_nonce,
            saved_graph: OnceCell::new(),
        };
        Ok((prepared, checked))
    }

    fn save_commit(&mut self, prepared: PreparedCommit) -> Outcome<Commit> {
        let mut draft = self.draft.take().expect("active transaction was validated");
        let candidate = &mut draft.graph;
        let prior_ids = std::mem::replace(&mut candidate.tracked_ids, prepared.tracked_ids);
        candidate.revision = prepared.receipt.revision;
        if let Err(error) = self.store.save(&self.committed, candidate) {
            candidate.revision = self.committed.revision;
            candidate.tracked_ids = prior_ids;
            self.draft = Some(draft);
            return Err(match error {
                SaveError::SnapshotChanged => saved_snapshot_changed(),
                SaveError::Io(error) => failure("save_failed", None, error.to_string()),
            });
        }
        self.committed = Arc::new(draft.graph);
        self.review_cache = None;
        Ok(prepared.receipt)
    }
}

fn saved_snapshot_changed() -> Failure {
    failure(
        "saved_snapshot_changed",
        None,
        "the saved graph changed outside this session; reopen the project before committing or publishing",
    )
}

#[derive(Serialize)]
pub struct Commit {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) native_headers: Vec<approval::Receipt>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) history_independent: Vec<native::HistoryReceipt>,
    pub revision: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub checked_calls: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verified_migration: Option<MigrationReceipt>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) preservation: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) planned_requirements: Option<serde_json::Value>,
    #[serde(flatten)]
    pub(crate) proofs: proofs::Verified,
}

#[derive(Serialize)]
pub struct RecoveryReceipt {
    #[serde(flatten)]
    recovery: RecoveryDetails,
    revision: u32,
    #[serde(flatten)]
    proofs: proofs::Verified,
}

#[derive(Serialize)]
#[serde(untagged)]
enum RecoveryDetails {
    Snapshot(native::history_repair::Recovery),
    Proof(ProofRecovery),
}

#[derive(Serialize)]
struct ProofRecovery {
    anchor_commit: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    reference_commit: Option<String>,
    #[serde(flatten)]
    restoration: ProofRestoration,
    verified_requirements: Vec<Id>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum ProofRestoration {
    Expression {
        restored_expression: result_equivalence::ExpressionRepair,
    },
    Independent {
        restored_expressions: Vec<result_equivalence::ModuleExpressionRepair>,
    },
    Affine {
        restored_affine_body: crate::refactor::affine::Completion,
    },
}

pub(crate) fn insert_node(draft: &mut Graph, node: Node) -> Outcome<Id> {
    let id = Id(draft.next_id);
    draft.next_id = draft
        .next_id
        .checked_add(1)
        .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
    draft.nodes.insert(id, node);
    Ok(id)
}

fn active_transaction() -> Failure {
    failure(
        "transaction_active",
        None,
        "finish the active transaction first",
    )
}

fn no_transaction() -> Failure {
    failure("no_transaction", None, "begin a transaction first")
}

fn retained_requirement(id: Id) -> Failure {
    failure(
        "retained_requirement",
        id,
        "use set_requirement_retained with retained:false before revising this requirement",
    )
}

fn missing_node(id: Id) -> Failure {
    failure("missing_node", id, "node does not exist")
}

#[derive(Default, Serialize)]
pub struct Diff {
    pub(crate) added: Vec<Id>,
    pub(crate) removed: Vec<Id>,
    pub(crate) updated: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    entry: Option<EntryChange>,
}

impl Diff {
    pub(crate) fn only_additions(&self) -> bool {
        self.removed.is_empty() && self.updated.is_empty() && self.entry.is_none()
    }

    pub(crate) fn counts(&self) -> serde_json::Value {
        serde_json::json!({
            "added":self.added.len(), "removed":self.removed.len(), "updated":self.updated.len(),
            "entry_changed":self.entry.is_some(),
        })
    }

    pub(crate) fn between(before: &Graph, after: &Graph) -> Self {
        let mut diff = Self::default();
        for (&id, node) in after.nodes.in_unshared_pages(&before.nodes) {
            match before.nodes.get(&id) {
                None => diff.added.push(id),
                Some(previous) if previous != node => diff.updated.push(id),
                Some(_) => {}
            }
        }
        diff.removed.extend(
            before
                .nodes
                .in_unshared_pages(&after.nodes)
                .map(|(&id, _)| id)
                .filter(|id| !after.nodes.contains_key(id)),
        );
        if before.entry != after.entry {
            diff.entry = Some(EntryChange {
                before: before.entry,
                after: after.entry,
            });
        }
        diff
    }
}

#[derive(Serialize)]
struct EntryChange {
    before: Option<Id>,
    after: Option<Id>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn held_draft_keeps_its_checks_when_saving_or_detaching_fails() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("program.spg.json");
        let mut kernel = Kernel::open(&path).unwrap();
        kernel
            .begin_held(
                0,
                EditChecks {
                    verify: true,
                    reuse: true,
                    repair_from_base: true,
                    policy: None,
                    migration: None,
                },
            )
            .unwrap();
        let module = kernel
            .insert(Node::Module {
                name: "example".to_owned(),
                functions: Vec::new(),
                exports: Vec::new(),
                records: Vec::new(),
                opaque_records: Vec::new(),
                contracts: Vec::new(),
                formats: Vec::new(),
            })
            .unwrap();

        let failure = kernel.detach_release_draft().err().unwrap();
        assert_eq!(failure[0].code, "transaction_active");
        std::fs::create_dir(&path).unwrap();
        let failure = kernel.commit(None, None).err().unwrap();
        assert_eq!(failure[0].code, "save_failed");
        assert_eq!(kernel.committed().revision, 0);
        assert!(!kernel.committed().nodes.contains_key(&module));
        assert!(kernel.draft().unwrap().nodes.contains_key(&module));
        let checks = kernel.resume_checks(0).unwrap();
        assert!(checks.verify && checks.reuse && checks.repair_from_base);

        std::fs::remove_dir(&path).unwrap();
        assert_eq!(kernel.commit(None, None).unwrap().revision, 1);
        assert!(kernel.committed().nodes.contains_key(&module));
        assert_eq!(
            kernel.resume_checks(1).err().unwrap()[0].code,
            "no_held_draft"
        );
    }
}
