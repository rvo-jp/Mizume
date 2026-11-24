use crate::{
    check::Buildable,
    diagnostic::{AcceptanceFailure, Diagnostic, Execution},
    kernel::{Outcome, failure},
    lower,
    model::{BYTE_LIMIT, Graph, Id, Input, Node},
    store::parent,
};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

pub fn compile(graph: &Graph, output: &Path) -> Outcome<()> {
    let program = Buildable::new(graph)?;
    let directory = parent(output).canonicalize().map_err(output_failure)?;
    let name = output
        .file_name()
        .ok_or_else(|| failure("invalid_output", None, "output needs a file name"))?;
    let destination = directory.join(name);
    let scratch = tempfile::tempdir_in(directory).map_err(output_failure)?;
    let binary = build(&program, scratch.path())?;
    fs::hard_link(binary, destination).map_err(output_failure)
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
    let mut criteria = Vec::new();
    let mut manual = Vec::new();
    for (&id, node) in &graph.nodes {
        match node {
            Node::Requirement {
                exit_code: Some(code),
                inputs,
                files,
                ..
            } => criteria.push((id, inputs.as_slice(), *code, files.as_ref())),
            Node::Requirement {
                exit_code: None, ..
            } => manual.push(id),
            _ => {}
        }
    }

    let mut report = Verification {
        revision: graph.revision,
        execution: None,
        runs: Vec::new(),
        checks: Vec::new(),
        manual,
    };
    if criteria.is_empty() {
        return Ok(report);
    }
    let program = Buildable::new(graph)?;
    let scratch = tempfile::tempdir().map_err(output_failure)?;
    let root = scratch.path().canonicalize().map_err(output_failure)?;
    let binary = build(&program, &root)?;
    let mut by_fixture = BTreeMap::new();
    let mut workspaces = Vec::new();
    let legacy_execution =
        program.entry_types().is_empty() && criteria.iter().all(|(_, _, _, files)| files.is_none());
    for (requirement, inputs, expected, file_check) in criteria {
        let run_failure = |error: io::Error| failure("run_failed", requirement, error.to_string());
        let setup = file_check
            .map(|files| &files.setup)
            .filter(|setup| !setup.is_empty());
        let index = match by_fixture.entry((inputs, setup)) {
            std::collections::btree_map::Entry::Occupied(existing) => *existing.get(),
            std::collections::btree_map::Entry::Vacant(new) => {
                let work = tempfile::tempdir_in(&root).map_err(run_failure)?;
                if let Some(setup) = setup {
                    for (name, contents) in setup {
                        fs::write(work.path().join(name), contents.as_bytes())
                            .map_err(run_failure)?;
                    }
                }
                let execution = run(&binary, inputs, work.path()).map_err(run_failure)?;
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
                let expected = contents.as_ref().map(|value| value.as_bytes());
                let matched = file_matches(&path, expected).map_err(run_failure)?;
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
    Ok(report)
}

fn file_matches(path: &Path, expected: Option<&[u8]>) -> io::Result<bool> {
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
    Ok(fs::read(path)? == bytes)
}

fn build(program: &Buildable<'_>, directory: &Path) -> Outcome<PathBuf> {
    if !cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        return Err(failure(
            "unsupported_host",
            None,
            "native generation supports macOS arm64",
        ));
    }
    let ir = directory.join("program.ll");
    let binary = directory.join("program");
    fs::write(&ir, lower::llvm(program)).map_err(output_failure)?;
    let mut command = Command::new("clang");
    command
        .args(["-x", "ir", "-O2", "-Wno-override-module"])
        .arg(&ir)
        .arg("-o")
        .arg(&binary);
    if program
        .graph()
        .nodes
        .values()
        .any(|node| matches!(node, Node::ByteBuffer { .. }))
    {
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
    let mut child = Command::new(binary)
        .current_dir(directory)
        .args(inputs.iter().map(ToString::to_string))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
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
}

impl Verification<'_> {
    pub fn passed_requirements(&self) -> Outcome<Vec<Id>> {
        if self.checks.is_empty() {
            return Err(failure(
                "no_executable_requirements",
                None,
                "add a requirement with an expected exit code",
            ));
        }
        let diagnostics: Vec<_> = self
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
        if diagnostics.is_empty() {
            Ok(self.checks.iter().map(|check| check.requirement).collect())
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
