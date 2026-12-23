use crate::{
    call_policy::CallPolicy,
    check::{CheckMode, analyze},
    kernel::{DerivedExample, Kernel, Outcome, failure},
    model::{ArchiveTargets, Graph, Id, Node, archive_targets},
    native,
    refactor::{
        BindCArgument, BoundCArgument, BytePipelines, CallArgumentChange, CompatibilityPredicate,
        ExposeResultDetails, LiteralSelection, PackParameters, PipelinePlan, PublicMigration,
        ReferenceRecordExamples, ReorderParameters,
    },
    review::{self, Verify},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Write},
    path::{Path, PathBuf},
};

// The agent catalog reflects structural edits. Session controls keep their wire
// formats, but are exposed through separate agent tools or the JSON Lines session.
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Request {
    #[schemars(skip)]
    Inspect {
        #[serde(default)]
        view: View,
        node: Option<Id>,
    },
    #[schemars(skip)]
    Check {
        #[serde(default)]
        view: View,
    },
    #[schemars(skip)]
    Begin {
        revision: u32,
    },
    Insert {
        node: Node,
    },
    Replace {
        id: Id,
        node: Node,
    },
    Remove {
        id: Id,
    },
    ImportModule {
        snapshot: String,
        module: String,
        #[schemars(regex(pattern = crate::digest::SHA256_PATTERN))]
        sha256: String,
        #[serde(default)]
        scope: crate::module_import::PinScope,
    },
    AssembleComponent {
        component: String,
        #[serde(default)]
        symbols: Vec<Id>,
    },
    UpdateModule {
        module: String,
        from: crate::component::ModuleSource,
        to: crate::component::ModuleSource,
    },
    ExportFunction {
        module: Id,
        function: Id,
    },
    DeriveExample(DerivedExample),
    DeriveCompatibilityPredicate(CompatibilityPredicate),
    InheritReferenceExamples(ReferenceRecordExamples),
    ImplementDelegation {
        requirement: Id,
        #[serde(default)]
        inherit_examples: bool,
    },
    ImplementByteFold {
        function: Id,
        update: Id,
    },
    ImplementFileFold(crate::refactor::file_fold::FileFold),
    ImplementFileReductions(crate::refactor::file_fold::FileReductions),
    CompleteCall {
        function: Id,
        library: Id,
        #[serde(default)]
        byte_fold: bool,
        native_oracle: Option<crate::refactor::synthesis::Oracle>,
    },
    /// Construct the wrapping i32 affine expression determined by retained examples.
    /// An approved reference commit can supply the observations and requires all-input
    /// equivalence. On insufficient examples the diagnostic requests an independent input.
    CompleteAffine {
        function: Id,
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        reference_commit: Option<String>,
    },
    CompleteIntegerHoles(crate::refactor::integer_holes::IntegerHoles),
    /// Fill public result Holes from retained pinned equations and record frames.
    CompletePinnedResult(crate::refactor::pinned_result::Selection),
    CompleteDispatch {
        function: Id,
        library: Id,
        flag: Id,
        retain_delegation: Option<String>,
    },
    /// Reapply an unconditional file-effect requirement after structural edits.
    /// Complete a path Hole when all its known effects permit a unique
    /// argument and at least one effect declares an argument role.
    /// If the guarded permissions determine one path for every combination
    /// of Boolean parameters, construct a conditional path value.
    EnforceFilePolicy {
        requirement: Id,
    },
    /// Define the direct file path holes governed by the named policies.
    /// The same policies determine each path after subsequent revisions.
    BindFilePaths(crate::model::PathPolicySource),
    EnforceCallScope {
        requirement: Id,
    },
    /// After structural edits, migrate calls through approved compatibility
    /// wrappers and repair unchanged argument-flow contracts together.
    /// Typed holes on approved argument paths can be completed. Use apply
    /// with verify:true to also run retained native examples.
    EnforceCallContracts {},
    /// Reapply one unchanged retained parameter-flow requirement to the draft.
    /// Supply its requirement ID. Other requirements still apply when the draft is checked.
    EnforceParameterFlow {
        requirement: Id,
    },
    /// Find and repair violated, unchanged argument-flow requirements after
    /// structural edits. Infer missing values only on approved argument paths.
    /// Changes are kept together after the structural checks pass.
    EnforceParameterFlows {},
    SetRequirementRetained {
        id: Id,
        retained: bool,
    },
    ExtractParameter {
        function: Id,
        literal: LiteralSelection,
        name: String,
    },
    /// Route selected source parameters through private calls to a target
    /// argument with a known prior literal. Set retain_parameter_flow to save
    /// that requirement for future edits.
    PropagateParameter(crate::refactor::parameter_flow::Propagation),
    IntroduceVariant(PublicMigration),
    PackParameters(PackParameters),
    /// Replace an expression hole with exhaustive branches for an in-scope sum binding.
    ScaffoldSumMatch {
        hole: Id,
        binding: Id,
    },
    /// Add a variant and update every exhaustive match over the selected sum atomically.
    ExtendSum(crate::refactor::sum_match::ExtendSum),
    ExposeReturnDetails(ExposeResultDetails),
    BindCArgument(BindCArgument),
    InheritCExamples {
        id: Id,
        from_export: Option<Id>,
    },
    ImportCHeader {
        header: String,
        #[schemars(length(min = 1, max = native::c_interface::MAX_SYMBOLS))]
        imports: Vec<native::c_interface::ImportSpec>,
    },
    UpdateNativeArchive {
        id: Id,
        header: String,
        sha256: Option<String>,
        #[serde(default, deserialize_with = "archive_targets")]
        targets: Option<ArchiveTargets>,
        #[serde(default)]
        import_invalidations: Vec<native::c_interface::ImportInvalidation>,
    },
    ExportCHeader {
        header: String,
        #[schemars(length(min = 1, max = native::c_interface::MAX_SYMBOLS))]
        exports: Vec<native::c_interface::ExportSpec>,
    },
    DeclareCContracts {
        header: String,
        module: String,
        #[schemars(length(min = 1, max = native::c_interface::MAX_SYMBOLS))]
        contracts: Vec<native::c_interface::contract::ContractSpec>,
    },
    RetainCObservations {
        observations: String,
    },
    ExportCBytePipelines(BytePipelines),
    PlanCBytePipeline(PipelinePlan),
    ChangeCallArgument(CallArgumentChange),
    /// Change private formal order and bind any positional call once.
    ReorderParameters(ReorderParameters),
    RepairLiteral {},
    MergeLiterals {
        base: String,
        incoming: String,
    },
    RepairFromSnapshot {
        reference: String,
        retain_example: Option<native::snapshot_repair::ReferenceExample>,
    },
    RestoreResultFields {
        requirement: Id,
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        reference_commit: String,
    },
    SetEntry {
        entry: EntrySelection,
    },
    #[schemars(skip)]
    Diff {
        base: Option<PathBuf>,
    },
    #[schemars(skip)]
    Commit {
        call_policy: Option<CallPolicy>,
        public_migration: Option<PublicMigration>,
    },
    #[schemars(skip)]
    Rollback {},
    #[schemars(skip)]
    Compile {
        output: PathBuf,
        #[serde(default)]
        artifact: native::Artifact,
    },
    #[schemars(skip)]
    Verify(Verify),
}

#[derive(Default, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum View {
    #[default]
    Committed,
    Draft,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(super) enum EntrySelection {
    Function(Id),
    Clear(()),
}

impl View {
    fn graph<'a>(&self, kernel: &'a Kernel) -> Outcome<&'a Graph> {
        match self {
            Self::Committed => Ok(kernel.committed()),
            Self::Draft => kernel.draft(),
        }
    }
}

pub(crate) fn session(
    path: &Path,
    mut input: impl BufRead,
    mut output: impl Write,
) -> io::Result<bool> {
    let mut kernel = match Kernel::open(path) {
        Ok(kernel) => kernel,
        Err(diagnostics) => {
            write_response(&mut output, Err(diagnostics))?;
            return Ok(false);
        }
    };
    let mut line = Vec::new();
    while input.read_until(b'\n', &mut line)? != 0 {
        let response = serde_json::from_slice(&line)
            .map_err(|error| failure("malformed_request", None, error.to_string()))
            .and_then(|request| execute(request, &mut kernel));
        write_response(&mut output, response)?;
        line.clear();
    }
    Ok(true)
}

fn write_response(output: &mut impl Write, response: Outcome<Reply>) -> io::Result<()> {
    let body = match response {
        Ok(result) => json!({ "ok": true, "result": result }),
        Err(diagnostics) => json!({ "ok": false, "diagnostics": diagnostics }),
    };
    serde_json::to_writer(&mut *output, &body)?;
    writeln!(output)?;
    output.flush()
}

/// The JSON Lines session returns the payload directly. Batch calls also use
/// its role to assemble an edit receipt with the correct edit index.
#[derive(Serialize)]
#[serde(untagged)]
pub(super) enum Reply {
    Empty {},
    Inserted { id: Id },
    BoundArgument(BoundCArgument),
    Refactoring(Value),
    VerifiedEdit(Value),
    Query(Value),
}

impl Reply {
    fn refactoring(report: impl Serialize) -> Self {
        Self::Refactoring(json!(report))
    }
}

pub(super) fn execute(request: Request, kernel: &mut Kernel) -> Outcome<Reply> {
    let reply = match request {
        Request::Inspect { view, node } => {
            let graph = view.graph(kernel)?;
            match node {
                Some(id) => {
                    let node = graph
                        .nodes
                        .get(&id)
                        .ok_or_else(|| failure("missing_node", id, "node does not exist"))?;
                    Reply::Query(json!({ "revision": graph.revision, "id": id, "node": node }))
                }
                None => Reply::Query(json!(graph)),
            }
        }
        Request::Check { view } => {
            Reply::Query(json!(analyze(view.graph(kernel)?, CheckMode::Query)))
        }
        Request::Begin { revision } => {
            kernel.begin(revision)?;
            Reply::Empty {}
        }
        Request::Insert { node } => Reply::Inserted {
            id: kernel.insert(node)?,
        },
        Request::Replace { id, node } => {
            kernel.replace(id, node)?;
            Reply::Empty {}
        }
        Request::Remove { id } => {
            kernel.remove(id)?;
            Reply::Empty {}
        }
        Request::DeriveExample(spec) => Reply::Inserted {
            id: kernel.derive_example(spec)?,
        },
        Request::DeriveCompatibilityPredicate(spec) => Reply::Inserted {
            id: kernel.derive_compatibility_predicate(spec)?,
        },
        Request::InheritReferenceExamples(spec) => {
            Reply::refactoring(kernel.inherit_reference_examples(spec)?)
        }
        Request::InheritCExamples { id, from_export } => {
            Reply::refactoring(kernel.inherit_c_examples(id, from_export)?)
        }
        Request::EnforceCallScope { requirement } => {
            Reply::refactoring(kernel.enforce_call_scope(requirement)?)
        }
        Request::EnforceCallContracts {} => Reply::refactoring(kernel.enforce_call_contracts()?),
        Request::EnforceParameterFlow { requirement } => Reply::Refactoring(
            json!({"parameter_flow_repair":kernel.enforce_parameter_flow(requirement)?}),
        ),
        Request::EnforceParameterFlows {} => Reply::Refactoring(
            json!({"parameter_flow_repairs":kernel.enforce_parameter_flow_violations()?}),
        ),
        Request::RestoreResultFields {
            requirement,
            reference_commit,
        } => {
            let repair = kernel.restore_result_fields(requirement, &reference_commit)?;
            Reply::VerifiedEdit(json!({"result_field_repair":repair}))
        }
        Request::ImportCHeader { header, imports } => {
            let declared = kernel.import_c_header(&header, imports)?;
            Reply::Refactoring(json!({"declared_imports":declared}))
        }
        Request::UpdateNativeArchive {
            id,
            header,
            sha256,
            targets,
            import_invalidations,
        } => {
            let checked =
                kernel.update_native_archive(id, &header, sha256, targets, import_invalidations)?;
            Reply::Refactoring(json!({"native_archive":id,"checked_import_symbols":checked}))
        }
        Request::ExportCHeader { header, exports } => {
            let exports: Vec<_> = kernel
                .export_c_header(&header, exports)?
                .into_iter()
                .map(|(symbol, id)| json!({"symbol":symbol,"id":id}))
                .collect();
            Reply::Refactoring(json!({"declared_exports":exports}))
        }
        Request::DeclareCContracts {
            header,
            module,
            contracts,
        } => {
            let (module, contracts) = kernel.declare_c_contracts(&header, module, contracts)?;
            Reply::Refactoring(json!({"module":module,"declared_contracts":contracts}))
        }
        Request::RetainCObservations { observations } => {
            let retained = kernel.retain_c_observations(&observations)?;
            Reply::Refactoring(json!({"retained_c_observations":retained}))
        }
        Request::ExportCBytePipelines(spec) => {
            Reply::Refactoring(json!({"declared_exports":kernel.export_c_byte_pipelines(spec)?}))
        }
        Request::PlanCBytePipeline(spec) => {
            Reply::Refactoring(json!({"pipeline_plan":kernel.plan_c_byte_pipeline(spec)?}))
        }
        Request::ImplementDelegation {
            requirement,
            inherit_examples,
        } => Reply::refactoring(kernel.implement_delegation(requirement, inherit_examples)?),
        Request::ImplementByteFold { function, update } => Reply::Refactoring(
            json!({"implemented_byte_fold":kernel.implement_byte_fold(function, update)?}),
        ),
        Request::ImplementFileFold(spec) => {
            Reply::Refactoring(json!({"implemented_file_fold":kernel.implement_file_fold(spec)?}))
        }
        Request::ImplementFileReductions(spec) => Reply::Refactoring(
            json!({"implemented_file_reductions":kernel.implement_file_reductions(spec)?}),
        ),
        Request::CompleteCall {
            function,
            library,
            byte_fold,
            native_oracle,
        } => {
            let (completion, verified) =
                kernel.complete_call(function, library, byte_fold, native_oracle)?;
            Reply::VerifiedEdit(
                json!({"completed_call":completion,"verified_requirements":verified}),
            )
        }
        Request::CompleteAffine {
            function,
            reference_commit,
        } => {
            let (completion, verified) =
                kernel.complete_affine(function, reference_commit.as_deref())?;
            Reply::VerifiedEdit(
                json!({"completed_affine":completion,"verified_requirements":verified}),
            )
        }
        Request::CompleteIntegerHoles(spec) => {
            let (completion, verified) = kernel.complete_integer_holes(spec)?;
            Reply::VerifiedEdit(
                json!({"completed_integer_holes":completion,"verified_requirements":verified}),
            )
        }
        Request::CompletePinnedResult(selection) => Reply::Refactoring(json!({
            "completed_pinned_result": kernel.complete_pinned_result(selection)?,
        })),
        Request::CompleteDispatch {
            function,
            library,
            flag,
            retain_delegation,
        } => {
            let (completion, verified) =
                kernel.complete_dispatch(function, library, flag, retain_delegation)?;
            Reply::VerifiedEdit(
                json!({"completed_dispatch":completion,"verified_requirements":verified}),
            )
        }
        Request::ImportModule {
            snapshot,
            module,
            sha256,
            scope,
        } => {
            let pin = crate::module_import::ModuleSnapshot {
                snapshot,
                sha256,
                scope,
            };
            let imported = kernel.import_module(&pin, &module)?;
            let mut receipt = json!({"imported_module": imported, "snapshot": pin.snapshot, "sha256": pin.sha256});
            if scope == crate::module_import::PinScope::Module {
                receipt["scope"] = json!(scope);
            }
            Reply::Refactoring(receipt)
        }
        Request::AssembleComponent { component, symbols } => {
            let assembled = kernel.assemble_component(&component, &symbols)?;
            Reply::Refactoring(json!({"assembled_component": assembled}))
        }
        Request::UpdateModule { module, from, to } => {
            let updated = kernel.update_module(&module, &from, &to)?;
            Reply::Refactoring(json!({"updated_module": updated}))
        }
        Request::ExportFunction { module, function } => {
            kernel.export_function(module, function)?;
            Reply::Refactoring(json!({"exported_function":{"module":module,"function":function}}))
        }
        Request::EnforceFilePolicy { requirement } => {
            Reply::refactoring(kernel.enforce_file_policy(requirement)?)
        }
        Request::BindFilePaths(source) => {
            Reply::refactoring(json!({"bound_file_paths": kernel.bind_file_paths(source)?}))
        }
        Request::SetRequirementRetained { id, retained } => {
            kernel.set_requirement_retained(id, retained)?;
            Reply::Empty {}
        }
        Request::PropagateParameter(propagation) => Reply::Refactoring(
            json!({"propagated_parameter":kernel.propagate_parameter(propagation)?}),
        ),
        Request::ExtractParameter {
            function,
            literal,
            name,
        } => {
            let (parameter, updated_calls) = kernel.extract_parameter(function, literal, name)?;
            Reply::Refactoring(json!({ "parameter":parameter, "updated_calls":updated_calls }))
        }
        Request::RepairLiteral {} => {
            let (change, verified) = kernel.repair_literal()?;
            Reply::VerifiedEdit(json!({"literal_repair":change, "verified_requirements":verified}))
        }
        Request::MergeLiterals { base, incoming } => {
            let (merged, verified) = kernel.merge_literals(&base, &incoming)?;
            Reply::VerifiedEdit(json!({"merged_literals":merged, "verified_requirements":verified}))
        }
        Request::RepairFromSnapshot {
            reference,
            retain_example,
        } => {
            let (repair, verified) =
                kernel.repair_from_snapshot(&reference, retain_example.as_ref())?;
            Reply::VerifiedEdit(json!({"snapshot_repair":repair, "verified_requirements":verified}))
        }
        Request::ChangeCallArgument(change) => {
            Reply::refactoring(kernel.change_call_argument(change)?)
        }
        Request::IntroduceVariant(spec) => {
            let (variant, parameter, updated_calls) = kernel.introduce_variant(spec)?;
            Reply::Refactoring(
                json!({"variant":variant,"parameter":parameter,"updated_calls":updated_calls}),
            )
        }
        Request::ReorderParameters(spec) => Reply::refactoring(kernel.reorder_parameters(spec)?),
        Request::PackParameters(spec) => Reply::refactoring(kernel.pack_parameters(spec)?),
        Request::ScaffoldSumMatch { hole, binding } => {
            Reply::refactoring(kernel.scaffold_sum_match(hole, binding)?)
        }
        Request::ExtendSum(spec) => Reply::refactoring(kernel.extend_sum(spec)?),
        Request::ExposeReturnDetails(spec) => {
            Reply::refactoring(kernel.expose_return_details(spec)?)
        }
        Request::BindCArgument(spec) => Reply::BoundArgument(kernel.bind_c_argument(spec)?),
        Request::SetEntry { entry } => {
            let entry = match entry {
                EntrySelection::Function(id) => Some(id),
                EntrySelection::Clear(()) => None,
            };
            kernel.set_entry(entry)?;
            Reply::Empty {}
        }
        Request::Diff { base } => Reply::Query(json!(kernel.diff(base.as_deref())?)),
        Request::Commit {
            call_policy,
            public_migration,
        } => Reply::Query(json!(
            kernel.commit(call_policy.as_ref(), public_migration.as_ref())?
        )),
        Request::Rollback {} => {
            kernel.rollback()?;
            Reply::Empty {}
        }
        Request::Compile { output, artifact } => Reply::Query(json!(native::compile(
            kernel.committed(),
            &output,
            artifact
        )?)),
        Request::Verify(args) => Reply::Query(review::verify(kernel, args)?),
    };
    Ok(reply)
}
