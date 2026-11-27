use crate::{
    call_policy::CallPolicy,
    check::{CheckMode, analyze},
    kernel::{DerivedExample, Kernel, Outcome, failure},
    model::{ArchiveTargets, Graph, Id, Node, archive_targets},
    native,
    refactor::{
        BindCArgument, BytePipelines, CallArgumentChange, CompatibilityPredicate,
        ExposeResultDetails, LiteralSelection, PackParameters, PipelinePlan, PublicMigration,
        ReferenceRecordExamples,
    },
    review::verification::{self, Verify},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Write},
    path::{Path, PathBuf},
};

// The agent catalog reflects structural edits. Session controls keep their wire
// formats, but are exposed through separate agent tools or the JSON Lines session.
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Request {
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
    ImplementFileReductions(crate::refactor::file_reductions::FileReductions),
    CompleteCall {
        function: Id,
        library: Id,
        #[serde(default)]
        byte_fold: bool,
        native_oracle: Option<crate::refactor::synthesis::Oracle>,
    },
    CompleteAffine {
        function: Id,
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        reference_commit: Option<String>,
    },
    CompleteDispatch {
        function: Id,
        library: Id,
        flag: Id,
        retain_delegation: Option<String>,
    },
    EnforceFilePolicy {
        requirement: Id,
    },
    EnforceCallScope {
        requirement: Id,
    },
    EnforceParameterFlow {
        requirement: Id,
    },
    SetRequirementRetained {
        id: Id,
        retained: bool,
    },
    ExtractParameter {
        function: Id,
        literal: LiteralSelection,
        name: String,
    },
    PropagateParameter(crate::refactor::parameter_flow::Propagation),
    IntroduceVariant(PublicMigration),
    PackParameters(PackParameters),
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
pub(crate) enum View {
    #[default]
    Committed,
    Draft,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(crate) enum EntrySelection {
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

pub fn session(path: &Path, mut input: impl BufRead, mut output: impl Write) -> io::Result<bool> {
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

fn write_response(output: &mut impl Write, response: Outcome<Value>) -> io::Result<()> {
    let body = match response {
        Ok(result) => json!({ "ok": true, "result": result }),
        Err(diagnostics) => json!({ "ok": false, "diagnostics": diagnostics }),
    };
    serde_json::to_writer(&mut *output, &body)?;
    writeln!(output)?;
    output.flush()
}

pub(crate) fn execute(request: Request, kernel: &mut Kernel) -> Outcome<Value> {
    match request {
        Request::Inspect { view, node } => {
            let graph = view.graph(kernel)?;
            return match node {
                Some(id) => {
                    let node = graph
                        .nodes
                        .get(&id)
                        .ok_or_else(|| failure("missing_node", id, "node does not exist"))?;
                    Ok(json!({ "revision": graph.revision, "id": id, "node": node }))
                }
                None => Ok(json!(graph)),
            };
        }
        Request::Check { view } => {
            return Ok(json!(analyze(view.graph(kernel)?, CheckMode::Query)));
        }
        Request::Begin { revision } => kernel.begin(revision)?,
        Request::Insert { node } => return Ok(json!({ "id": kernel.insert(node)? })),
        Request::Replace { id, node } => kernel.replace(id, node)?,
        Request::Remove { id } => kernel.remove(id)?,
        Request::DeriveExample(spec) => return Ok(json!({ "id": kernel.derive_example(spec)? })),
        Request::DeriveCompatibilityPredicate(spec) => {
            return Ok(json!({ "id": kernel.derive_compatibility_predicate(spec)? }));
        }
        Request::InheritReferenceExamples(spec) => {
            return Ok(json!(kernel.inherit_reference_examples(spec)?));
        }
        Request::InheritCExamples { id, from_export } => {
            return Ok(json!(kernel.inherit_c_examples(id, from_export)?));
        }
        Request::EnforceCallScope { requirement } => {
            return Ok(json!(kernel.enforce_call_scope(requirement)?));
        }
        Request::EnforceParameterFlow { requirement } => {
            return Ok(
                json!({"parameter_flow_repair":kernel.enforce_parameter_flow(requirement)?}),
            );
        }
        Request::RestoreResultFields {
            requirement,
            reference_commit,
        } => {
            let repair = kernel.restore_result_fields(requirement, &reference_commit)?;
            return Ok(json!({"result_field_repair":repair}));
        }
        Request::ImportCHeader { header, imports } => {
            let declared = kernel.import_c_header(&header, imports)?;
            return Ok(json!({"declared_imports":declared}));
        }
        Request::UpdateNativeArchive {
            id,
            header,
            sha256,
            targets,
        } => {
            let checked = kernel.update_native_archive(id, &header, sha256, targets)?;
            return Ok(json!({"native_archive":id,"checked_import_symbols":checked}));
        }
        Request::ExportCHeader { header, exports } => {
            let exports: Vec<_> = kernel
                .export_c_header(&header, exports)?
                .into_iter()
                .map(|(symbol, id)| json!({"symbol":symbol,"id":id}))
                .collect();
            return Ok(json!({"declared_exports":exports}));
        }
        Request::DeclareCContracts {
            header,
            module,
            contracts,
        } => {
            let (module, contracts) = kernel.declare_c_contracts(&header, module, contracts)?;
            return Ok(json!({"module":module,"declared_contracts":contracts}));
        }
        Request::RetainCObservations { observations } => {
            let retained = kernel.retain_c_observations(&observations)?;
            return Ok(json!({"retained_c_observations":retained}));
        }
        Request::ExportCBytePipelines(spec) => {
            return Ok(json!({"declared_exports":kernel.export_c_byte_pipelines(spec)?}));
        }
        Request::PlanCBytePipeline(spec) => {
            return Ok(json!({"pipeline_plan":kernel.plan_c_byte_pipeline(spec)?}));
        }
        Request::ImplementDelegation {
            requirement,
            inherit_examples,
        } => {
            return Ok(json!(
                kernel.implement_delegation(requirement, inherit_examples)?
            ));
        }
        Request::ImplementFileReductions(spec) => {
            return Ok(
                json!({"implemented_file_reductions":kernel.implement_file_reductions(spec)?}),
            );
        }
        Request::CompleteCall {
            function,
            library,
            byte_fold,
            native_oracle,
        } => {
            let (completion, verified) =
                kernel.complete_call(function, library, byte_fold, native_oracle)?;
            return Ok(json!({"completed_call":completion,"verified_requirements":verified}));
        }
        Request::CompleteAffine {
            function,
            reference_commit,
        } => {
            let (completion, verified) =
                kernel.complete_affine(function, reference_commit.as_deref())?;
            return Ok(json!({"completed_affine":completion,"verified_requirements":verified}));
        }
        Request::CompleteDispatch {
            function,
            library,
            flag,
            retain_delegation,
        } => {
            let (completion, verified) =
                kernel.complete_dispatch(function, library, flag, retain_delegation)?;
            return Ok(json!({"completed_dispatch":completion,"verified_requirements":verified}));
        }
        Request::ExportFunction { module, function } => {
            kernel.export_function(module, function)?;
            return Ok(json!({"exported_function":{"module":module,"function":function}}));
        }
        Request::EnforceFilePolicy { requirement } => {
            return Ok(json!(kernel.enforce_file_policy(requirement)?));
        }
        Request::SetRequirementRetained { id, retained } => {
            kernel.set_requirement_retained(id, retained)?
        }
        Request::PropagateParameter(propagation) => {
            return Ok(json!({"propagated_parameter":kernel.propagate_parameter(propagation)?}));
        }
        Request::ExtractParameter {
            function,
            literal,
            name,
        } => {
            let (parameter, updated_calls) = kernel.extract_parameter(function, literal, name)?;
            return Ok(json!({ "parameter":parameter, "updated_calls":updated_calls }));
        }
        Request::RepairLiteral {} => {
            let (change, verified) = kernel.repair_literal()?;
            return Ok(json!({"literal_repair":change, "verified_requirements":verified}));
        }
        Request::MergeLiterals { base, incoming } => {
            let (merged, verified) = kernel.merge_literals(&base, &incoming)?;
            return Ok(json!({"merged_literals":merged, "verified_requirements":verified}));
        }
        Request::RepairFromSnapshot {
            reference,
            retain_example,
        } => {
            let (repair, verified) =
                kernel.repair_from_snapshot(&reference, retain_example.as_ref())?;
            return Ok(json!({"snapshot_repair":repair, "verified_requirements":verified}));
        }
        Request::ChangeCallArgument(change) => {
            return Ok(json!(kernel.change_call_argument(change)?));
        }
        Request::IntroduceVariant(spec) => {
            let (variant, parameter, updated_calls) = kernel.introduce_variant(spec)?;
            return Ok(
                json!({"variant":variant,"parameter":parameter,"updated_calls":updated_calls}),
            );
        }
        Request::PackParameters(spec) => {
            return Ok(json!(kernel.pack_parameters(spec)?));
        }
        Request::ExposeReturnDetails(spec) => {
            return Ok(json!(kernel.expose_return_details(spec)?));
        }
        Request::BindCArgument(spec) => {
            return Ok(json!(kernel.bind_c_argument(spec)?));
        }
        Request::SetEntry { entry } => {
            let entry = match entry {
                EntrySelection::Function(id) => Some(id),
                EntrySelection::Clear(()) => None,
            };
            kernel.set_entry(entry)?;
        }
        Request::Diff { base } => return Ok(json!(kernel.diff(base.as_deref())?)),
        Request::Commit {
            call_policy,
            public_migration,
        } => {
            return Ok(json!(
                kernel.commit(call_policy.as_ref(), public_migration.as_ref())?
            ));
        }
        Request::Rollback {} => kernel.rollback()?,
        Request::Compile { output, artifact } => {
            let committed = kernel.committed();
            native::compile(committed, &output, artifact)?;
            return Ok(json!({ "revision": committed.revision, "output": output }));
        }
        Request::Verify(args) => return verification::verify(kernel, args),
    }
    Ok(json!({}))
}
