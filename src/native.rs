use crate::{
    check::Buildable,
    kernel::{Outcome, failure},
    lower,
    model::{Graph, Id, Input, Node},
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

fn output_failure(error: io::Error) -> Vec<crate::check::Diagnostic> {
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
                ..
            } => criteria.push((id, inputs.as_slice(), *code)),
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
    let binary = build(&program, scratch.path())?;
    let mut by_inputs = BTreeMap::new();
    for (requirement, inputs, expected) in criteria {
        let index = match by_inputs.entry(inputs) {
            std::collections::btree_map::Entry::Occupied(existing) => *existing.get(),
            std::collections::btree_map::Entry::Vacant(new) => {
                let execution = run(&binary, inputs)
                    .map_err(|error| failure("run_failed", requirement, error.to_string()))?;
                let index = report.runs.len();
                report.runs.push(Run { inputs, execution });
                *new.insert(index)
            }
        };
        let passed = matches!(report.runs[index].execution,
            Execution::Exited { code } if code == i32::from(expected));
        report.checks.push(Acceptance {
            requirement,
            expected,
            passed,
            run: (!inputs.is_empty()).then_some(index),
        });
    }
    if let [run] = report.runs.as_slice()
        && run.inputs.is_empty()
    {
        report.execution = Some(run.execution);
        report.runs.clear();
    }
    Ok(report)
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
    let compilation = Command::new("clang")
        .args(["-x", "ir", "-O2", "-Wno-override-module"])
        .arg(&ir)
        .arg("-o")
        .arg(&binary)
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

fn run(binary: &Path, inputs: &[Input]) -> io::Result<Execution> {
    let mut child = Command::new(binary)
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
    checks: Vec<Acceptance>,
    manual: Vec<Id>,
}

#[derive(Clone, Copy, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Execution {
    Exited { code: i32 },
    Terminated,
    TimedOut,
}

#[derive(Serialize)]
struct Run<'a> {
    inputs: &'a [Input],
    execution: Execution,
}

#[derive(Serialize)]
struct Acceptance {
    requirement: Id,
    expected: u8,
    passed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    run: Option<usize>,
}
