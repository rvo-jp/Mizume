pub(crate) mod history_repair;
mod literal_repair;
mod returns;
pub(crate) mod snapshot_repair;
pub(crate) use literal_repair::{Applied, repair_literal};
pub(crate) use returns::Check as FunctionCheck;

use crate::{
    check::{Buildable, CheckMode, PendingDelegation, analyze},
    diagnostic::{AcceptanceFailure, Diagnostic, Execution},
    effects::PendingFileEffects,
    kernel::{Outcome, failure},
    lower,
    model::{BYTE_LIMIT, FileContents, Graph, Id, Input, Node},
    store::parent,
};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

#[derive(Clone, Copy, Default, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Artifact {
    #[default]
    Executable,
    Dylib,
}

pub fn compile(graph: &Graph, output: &Path, artifact: Artifact) -> Outcome<()> {
    let directory = parent(output).canonicalize().map_err(output_failure)?;
    let name = output
        .file_name()
        .ok_or_else(|| failure("invalid_output", None, "output needs a file name"))?;
    let destination = directory.join(name);
    let staged = match artifact {
        Artifact::Executable => StagedBinary::build(&Buildable::new(graph)?, Some(&directory))?,
        Artifact::Dylib => {
            let filename = name
                .to_str()
                .filter(|n| n.ends_with(".dylib"))
                .ok_or_else(|| failure("invalid_output", None, "use a UTF-8 .dylib filename"))?;
            let ir = crate::library::llvm(graph)?;
            let directory = tempfile::tempdir_in(directory).map_err(output_failure)?;
            let binary = link(ir, false, Some(filename), directory.path())?;
            StagedBinary { binary, directory }
        }
    };
    staged.publish(&destination)
}

pub struct StagedBinary {
    binary: PathBuf,
    directory: tempfile::TempDir,
}

impl StagedBinary {
    fn build(program: &Buildable<'_>, parent: Option<&Path>) -> Outcome<Self> {
        let directory = match parent {
            Some(path) => tempfile::tempdir_in(path),
            None => tempfile::tempdir(),
        }
        .map_err(output_failure)?;
        let binary = build(
            program,
            &directory.path().canonicalize().map_err(output_failure)?,
        )?;
        Ok(Self { binary, directory })
    }

    pub fn publish(&self, destination: &Path) -> Outcome<()> {
        fs::hard_link(&self.binary, destination).map_err(output_failure)
    }
}

fn output_failure(error: io::Error) -> Vec<Diagnostic> {
    let code = if error.kind() == io::ErrorKind::AlreadyExists {
        "output_exists"
    } else {
        "output_failed"
    };
    failure(code, None, error.to_string())
}

pub fn verify(graph: &Graph) -> Outcome<Verification<'_>> {
    verify_with_evidence(graph, None)
}

pub(crate) fn verify_with_evidence<'a>(
    graph: &'a Graph,
    previous: Option<&FunctionEvidence>,
) -> Outcome<Verification<'a>> {
    Ok(verify_native(graph, None, previous, CheckRun::Full)?.0)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum CheckRun {
    Full,
    Candidate,
}

const INCONCLUSIVE_CANDIDATE: &str = "incomplete_candidate_execution";

pub(crate) fn verify_candidate<'a>(
    graph: &'a Graph,
    previous: Option<&FunctionEvidence>,
) -> Outcome<Option<Verification<'a>>> {
    match verify_native(graph, None, previous, CheckRun::Candidate) {
        Ok((report, _)) => Ok(Some(report)),
        Err(diagnostics)
            if diagnostics
                .first()
                .is_some_and(|item| item.code == INCONCLUSIVE_CANDIDATE) =>
        {
            Ok(None)
        }
        Err(diagnostics) => Err(diagnostics),
    }
}

pub(crate) struct FunctionEvidence {
    graph: Arc<Graph>,
    checks: BTreeMap<Id, FunctionCheck>,
}

impl FunctionEvidence {
    pub(crate) fn new(graph: Arc<Graph>, checks: Vec<FunctionCheck>) -> Option<Self> {
        let checks: BTreeMap<_, _> = checks
            .into_iter()
            .filter(|check| matches!(check.result.execution, Execution::Exited { code: 0 }))
            .map(|check| (check.requirement, check))
            .collect();
        (!checks.is_empty()).then_some(Self { graph, checks })
    }
}

pub fn verified_binary(graph: &Graph, directory: &Path) -> Outcome<(Vec<Id>, StagedBinary)> {
    let (report, binary) = verify_native(graph, Some(directory), None, CheckRun::Full)?;
    let passed = report.passed_requirements()?;
    let binary = binary.ok_or_else(|| {
        failure(
            "no_executable_requirements",
            None,
            "deliver needs an exit-code requirement that exercises the emitted executable",
        )
    })?;
    Ok((passed, binary))
}

fn verify_native<'a>(
    graph: &'a Graph,
    directory: Option<&Path>,
    previous: Option<&FunctionEvidence>,
    mode: CheckRun,
) -> Outcome<(Verification<'a>, Option<StagedBinary>)> {
    let mut analysis = analyze(graph, CheckMode::Validate);
    if !analysis.diagnostics.is_empty() {
        return Err(analysis.diagnostics);
    }
    let pending_file_effects = std::mem::take(&mut analysis.pending_file_effects);
    let pending_delegations = std::mem::take(&mut analysis.pending_delegations);
    let mut criteria = Vec::new();
    let mut manual = Vec::new();
    let mut structural = Vec::new();
    let mut examples = BTreeMap::new();
    for (&id, node) in &graph.nodes {
        if let Node::Requirement {
            delegation,
            allowed_file_effects,
            file_read_limits,
            ..
        } = node
            && (delegation.is_some()
                || allowed_file_effects.is_some()
                || file_read_limits.is_some())
            && pending_file_effects
                .binary_search_by_key(&id, |pending| pending.requirement)
                .is_err()
            && pending_delegations
                .binary_search_by_key(&id, |pending| pending.requirement)
                .is_err()
        {
            structural.push(id);
        }
        match node {
            Node::Requirement {
                exit_code: Some(code),
                inputs,
                files,
                ..
            } => criteria.push((id, inputs.as_slice(), *code, files.as_ref())),
            Node::Requirement {
                expected_result: Some(expected),
                substitute,
                inputs,
                targets,
                ..
            } => {
                examples.entry(*substitute).or_insert_with(Vec::new).push((
                    id,
                    targets.as_slice(),
                    inputs.as_slice(),
                    *expected,
                ));
            }
            Node::Requirement {
                exit_code: None,
                delegation: None,
                allowed_file_effects: None,
                file_read_limits: None,
                ..
            } => manual.push(id),
            _ => {}
        }
    }

    let (function_checks, reused_function_checks) =
        returns::verify(graph, &examples, previous, mode)?;
    let mut report = Verification {
        revision: graph.revision,
        execution: None,
        runs: Vec::new(),
        checks: Vec::new(),
        manual,
        structural,
        pending_file_effects,
        pending_delegations,
        literal_repairs: literal_repair::suggest(graph, &function_checks),
        function_checks,
        reused_function_checks,
    };
    if criteria.is_empty() {
        return Ok((report, None));
    }
    let program = Buildable::from_analysis(graph, analysis)?;
    let staged = StagedBinary::build(&program, directory)?;
    let mut by_fixture = BTreeMap::new();
    let mut workspaces = Vec::new();
    let legacy_execution =
        program.entry_types().is_empty() && criteria.iter().all(|(_, _, _, files)| files.is_none());
    for (requirement, inputs, expected, file_check) in criteria {
        let run_failure = |error: io::Error| failure("run_failed", requirement, error.to_string());
        let setup = file_check.into_iter().flat_map(|files| &files.setup);
        let initial_files: Vec<_> = setup
            .clone()
            .map(|(name, value)| (name, value.key()))
            .collect();
        let index = match by_fixture.entry((inputs, initial_files)) {
            std::collections::btree_map::Entry::Occupied(existing) => *existing.get(),
            std::collections::btree_map::Entry::Vacant(new) => {
                let work = tempfile::tempdir_in(staged.directory.path()).map_err(run_failure)?;
                for (name, contents) in setup {
                    fs::write(work.path().join(name), contents.bytes()).map_err(run_failure)?;
                }
                let execution = run(&staged.binary, inputs, work.path()).map_err(run_failure)?;
                if mode == CheckRun::Candidate && !matches!(execution, Execution::Exited { .. }) {
                    return Err(failure(
                        INCONCLUSIVE_CANDIDATE,
                        requirement,
                        "candidate did not finish a native run",
                    ));
                }
                let index = report.runs.len();
                report.runs.push(Run { inputs, execution });
                workspaces.push(work);
                *new.insert(index)
            }
        };
        let mut files = Vec::new();
        if let Some(file_check) = file_check {
            for (name, contents) in &file_check.expect {
                let path = workspaces[index].path().join(name);
                let matched = file_matches(&path, contents.as_ref()).map_err(run_failure)?;
                files.push(VerifiedFile {
                    name,
                    passed: matched,
                });
            }
        }
        let passed = matches!(report.runs[index].execution,
            Execution::Exited { code } if code == i32::from(expected))
            && files.iter().all(|file| file.passed);
        report.checks.push(Acceptance {
            requirement,
            expected,
            passed,
            run: (!legacy_execution).then_some(index),
            files,
        });
    }
    if legacy_execution
        && let [run] = report.runs.as_slice()
        && run.inputs.is_empty()
    {
        report.execution = Some(run.execution);
        report.runs.clear();
    }
    Ok((report, Some(staged)))
}

fn file_matches(path: &Path, expected: Option<&FileContents>) -> io::Result<bool> {
    let metadata = match fs::symlink_metadata(path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(expected.is_none()),
        Err(error) => return Err(error),
    };
    let Some(bytes) = expected else {
        return Ok(false);
    };
    if !metadata.is_file() || metadata.len() != bytes.len() as u64 {
        return Ok(false);
    }
    Ok(bytes.matches(&fs::read(path)?))
}

fn build(program: &Buildable<'_>, directory: &Path) -> Outcome<PathBuf> {
    let files = program
        .graph()
        .nodes
        .values()
        .any(|n| matches!(n, Node::ByteBuffer { .. }));
    link(lower::llvm(program), files, None, directory)
}

fn link(module: String, files: bool, dylib: Option<&str>, directory: &Path) -> Outcome<PathBuf> {
    if !cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        return Err(failure(
            "unsupported_host",
            None,
            "native generation supports macOS arm64",
        ));
    }
    let ir = directory.join("program.ll");
    let binary = directory.join("program");
    fs::write(&ir, module).map_err(output_failure)?;
    let mut command = Command::new("clang");
    command
        .args(["-x", "ir", "-O2", "-Wno-override-module"])
        .arg(&ir)
        .arg("-o")
        .arg(&binary);
    if let Some(filename) = dylib {
        command
            .args(["-dynamiclib", "-Xlinker", "-install_name", "-Xlinker"])
            .arg(format!("@rpath/{filename}"));
    }
    if files {
        let runtime = directory.join("file_runtime.c");
        fs::write(&runtime, include_str!("file_runtime.c")).map_err(output_failure)?;
        command
            .args(["-x", "c"])
            .arg(format!("-DCOCTRA_BYTE_LIMIT={BYTE_LIMIT}"))
            .arg(runtime);
    }
    let compilation = command
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if compilation.status.success() {
        Ok(binary)
    } else {
        Err(failure(
            "backend_failed",
            None,
            String::from_utf8_lossy(&compilation.stderr),
        ))
    }
}

fn run(binary: &Path, inputs: &[Input], directory: &Path) -> io::Result<Execution> {
    let args = inputs
        .iter()
        .map(Input::cli_argument)
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidInput, "expected command-line inputs")
        })?;
    execute(binary, args, directory, Stdio::null())
}

fn execute(
    binary: &Path,
    args: impl IntoIterator<Item = String>,
    directory: &Path,
    stdout: Stdio,
) -> io::Result<Execution> {
    let mut child = Command::new(binary)
        .current_dir(directory)
        .args(args)
        .stdin(Stdio::null())
        .stdout(stdout)
        .stderr(Stdio::null())
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(match status.code() {
                Some(code) => Execution::Exited { code },
                None => Execution::Terminated,
            });
        }
        if Instant::now() >= deadline {
            child.kill()?;
            child.wait()?;
            return Ok(Execution::TimedOut);
        }
        thread::sleep(Duration::from_millis(5));
    }
}

#[derive(Serialize)]
pub struct Verification<'a> {
    revision: u32,
    execution: Option<Execution>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    runs: Vec<Run<'a>>,
    checks: Vec<Acceptance<'a>>,
    manual: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    structural: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_file_effects: Vec<PendingFileEffects>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_delegations: Vec<PendingDelegation>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    function_checks: Vec<returns::Check>,
    #[serde(skip)]
    pub(crate) reused_function_checks: usize,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    literal_repairs: Vec<literal_repair::Suggestion>,
}

impl Verification<'_> {
    pub(crate) fn function_observations(&self) -> Vec<FunctionCheck> {
        self.function_checks.clone()
    }

    fn exited_normally(&self) -> bool {
        self.function_checks
            .iter()
            .all(|check| matches!(check.result.execution, Execution::Exited { .. }))
            && self
                .runs
                .iter()
                .all(|run| matches!(run.execution, Execution::Exited { .. }))
            && self
                .execution
                .is_none_or(|e| matches!(e, Execution::Exited { .. }))
    }

    pub(crate) fn summary(&self) -> serde_json::Value {
        let total = self.checks.len() + self.function_checks.len();
        let diagnostics = self.passed_requirements().err().unwrap_or_default();
        let mut summary = serde_json::json!({
            "revision":self.revision, "native_checks":total,
            "failed":if total == 0 { 0 } else { diagnostics.len() },
            "structural_checks":self.structural.len(),
            "manual_checks":self.manual.len(),
            "diagnostics":diagnostics.into_iter().take(4).collect::<Vec<_>>(),
        });
        if !self.pending_file_effects.is_empty() {
            summary["pending_file_effect_count"] =
                serde_json::json!(self.pending_file_effects.len());
            summary["pending_file_effects"] =
                serde_json::json!(self.pending_file_effects.iter().take(4).collect::<Vec<_>>());
        }
        if !self.pending_delegations.is_empty() {
            summary["pending_delegation_count"] = serde_json::json!(self.pending_delegations.len());
            summary["pending_delegations"] =
                serde_json::json!(self.pending_delegations.iter().take(4).collect::<Vec<_>>());
        }
        summary
    }

    pub fn has_unique_literal_repair(&self) -> bool {
        !self.literal_repairs.is_empty() && literal_repair::select(self).is_ok()
    }

    pub fn passed_requirements(&self) -> Outcome<Vec<Id>> {
        if self.checks.is_empty() && self.function_checks.is_empty() {
            return Err(failure(
                "no_executable_requirements",
                None,
                "add a requirement with an expected exit code or function result",
            ));
        }
        let mut diagnostics: Vec<_> = self
            .checks
            .iter()
            .filter(|check| !check.passed)
            .map(|check| {
                let mut diagnostic = Diagnostic::new(
                    "acceptance_failed",
                    check.requirement,
                    "the native run did not satisfy this requirement",
                );
                let actual = match check.run {
                    Some(index) => self.runs[index].execution,
                    None => self
                        .execution
                        .expect("a check without a run index uses the shared execution"),
                };
                diagnostic.acceptance = Some(AcceptanceFailure {
                    expected_exit_code: check.expected,
                    actual,
                    failed_files: check
                        .files
                        .iter()
                        .filter(|file| !file.passed)
                        .map(|file| file.name.to_owned())
                        .collect(),
                });
                diagnostic
            })
            .collect();
        for check in &self.function_checks {
            if !check.passed {
                let mut diagnostic = Diagnostic::new(
                    "function_example_failed",
                    check.requirement,
                    "the native call did not return the required value",
                );
                diagnostic.function_result = Some(check.result);
                diagnostics.push(diagnostic);
            }
        }
        if diagnostics.is_empty() {
            let mut ids: Vec<_> = self
                .checks
                .iter()
                .map(|check| check.requirement)
                .chain(self.function_checks.iter().map(|check| check.requirement))
                .collect();
            ids.sort_unstable();
            Ok(ids)
        } else {
            Err(diagnostics)
        }
    }
}

#[derive(Serialize)]
struct Run<'a> {
    inputs: &'a [Input],
    execution: Execution,
}

#[derive(Serialize)]
struct Acceptance<'a> {
    requirement: Id,
    expected: u8,
    passed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    run: Option<usize>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    files: Vec<VerifiedFile<'a>>,
}

#[derive(Serialize)]
struct VerifiedFile<'a> {
    name: &'a str,
    passed: bool,
}
