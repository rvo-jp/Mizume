use crate::{
    check::Buildable,
    kernel::{Outcome, failure},
    lower,
    model::{Graph, Id, Node},
    store::parent,
};
use serde::Serialize;
use std::{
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

pub fn verify(graph: &Graph) -> Outcome<Verification> {
    let mut criteria = Vec::new();
    let mut manual = Vec::new();
    for (&id, node) in &graph.nodes {
        match node {
            Node::Requirement {
                exit_code: Some(code),
                ..
            } => criteria.push((id, *code)),
            Node::Requirement {
                exit_code: None, ..
            } => manual.push(id),
            _ => {}
        }
    }

    let mut report = Verification {
        revision: graph.revision,
        execution: None,
        checks: Vec::new(),
        manual,
    };
    if criteria.is_empty() {
        return Ok(report);
    }
    let program = Buildable::new(graph)?;
    let scratch = tempfile::tempdir().map_err(output_failure)?;
    let binary = build(&program, scratch.path())?;
    let execution = run(&binary).map_err(|error| failure("run_failed", None, error.to_string()))?;
    report.checks = criteria
        .into_iter()
        .map(|(requirement, expected)| {
            let passed =
                matches!(execution, Execution::Exited { code } if code == i32::from(expected));
            Acceptance {
                requirement,
                expected,
                passed,
            }
        })
        .collect();
    report.execution = Some(execution);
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

fn run(binary: &Path) -> io::Result<Execution> {
    let mut child = Command::new(binary)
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
pub struct Verification {
    revision: u32,
    execution: Option<Execution>,
    checks: Vec<Acceptance>,
    manual: Vec<Id>,
}

#[derive(Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Execution {
    Exited { code: i32 },
    Terminated,
    TimedOut,
}

#[derive(Serialize)]
struct Acceptance {
    requirement: Id,
    expected: u8,
    passed: bool,
}
