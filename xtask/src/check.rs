use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fmt::Write as _,
    fs,
    io::{Read, Seek, Write},
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};

const TIMEOUT: Duration = Duration::from_secs(30);

pub fn run() -> Result<()> {
    let workspace = Workspace::current()?;
    eprintln!("Checking {}", workspace.root.display());
    let status = workspace
        .cargo("test")
        .args(["--workspace", "--locked"])
        .status()?;
    ensure!(status.success(), "workspace tests failed");
    smoke(&workspace.root, &compiler(&workspace)?)
}

struct Workspace {
    root: PathBuf,
    check_output_dir: PathBuf,
}

impl Workspace {
    fn current() -> Result<Self> {
        let output = Command::new("cargo")
            .args(["metadata", "--no-deps", "--format-version", "1", "--locked"])
            .output()?;
        let project: Value =
            serde_json::from_slice(&succeeded(output, "Locating the Cargo workspace")?)?;
        let root = PathBuf::from(
            project["workspace_root"]
                .as_str()
                .context("Cargo workspace directory missing")?,
        );
        let cargo_target_dir = Path::new(
            project["target_directory"]
                .as_str()
                .context("Cargo target directory missing")?,
        );
        // Cargo can reuse artifacts across worktrees that share its target directory.
        let mut key = String::with_capacity(64);
        for byte in Sha256::digest(root.as_os_str().as_encoded_bytes()) {
            write!(key, "{byte:02x}").expect("writing to a String succeeds");
        }
        let check_output_dir = cargo_target_dir.join("xtask-check").join(key);
        Ok(Self {
            root,
            check_output_dir,
        })
    }

    fn cargo(&self, operation: &str) -> Command {
        let mut command = Command::new("cargo");
        command
            .current_dir(&self.root)
            .arg(operation)
            .arg("--target-dir")
            .arg(&self.check_output_dir)
            .env("CARGO_BUILD_BUILD_DIR", &self.check_output_dir);
        command
    }
}

fn smoke(source: &Path, binary: &Path) -> Result<()> {
    let work = tempfile::tempdir()?;
    let directory = work.path();
    let graph = directory.join("aggregate.spg.json");
    let data = fs::read(source.join("examples/tsv.jsonl"))?;
    let replies = session(binary, &graph, &data)?;
    ensure!(
        replies.len()
            == data
                .split(|&b| b == b'\n')
                .filter(|line| !line.is_empty())
                .count(),
        "TSV example lost a response"
    );
    fs::write(directory.join("input.tsv"), b"A\t4\nB\t5\nA\t3\n")?;
    succeeded(
        capture(
            Command::new(directory.join("aggregate"))
                .current_dir(directory)
                .args(["input.tsv", "output.tsv"]),
            b"",
            TIMEOUT,
        )?,
        "TSV example",
    )?;
    ensure!(
        fs::read(directory.join("output.tsv"))? == b"A\t7\nB\t5\nC\t0\nD\t0\n",
        "TSV output differs from the public example"
    );

    let version = succeeded(
        capture(Command::new(binary).arg("--version"), b"", TIMEOUT)?,
        "CLI version",
    )?;
    let version = std::str::from_utf8(&version)?
        .trim()
        .strip_prefix("mizume ")
        .context("invalid CLI version")?;
    let request = json!({"jsonrpc":"2.0", "id":1, "method":"initialize","params":{
        "protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"xtask","version":"1"}}});
    let initialized = json!({"jsonrpc":"2.0", "method":"notifications/initialized"});
    let list = json!({"jsonrpc":"2.0", "id":2, "method":"tools/list"});
    let mcp = succeeded(
        capture(
            Command::new(binary).arg("mcp").arg(&graph),
            format!("{request}\n{initialized}\n{list}\n").as_bytes(),
            TIMEOUT,
        )?,
        "MCP initialization and tool discovery",
    )?;
    let mut responses = std::str::from_utf8(&mcp)?.lines();
    let initialization: Value = serde_json::from_str(
        responses
            .next()
            .context("MCP initialization response missing")?,
    )
    .context("invalid MCP initialization response")?;
    ensure!(
        initialization["id"] == 1
            && initialization["result"]["serverInfo"] == json!({"name":"mizume","version":version}),
        "CLI and MCP report different identities"
    );
    let catalog: Value = serde_json::from_str(
        responses
            .next()
            .context("MCP tool discovery response missing")?,
    )
    .context("invalid MCP tool discovery response")?;
    ensure!(
        catalog["id"] == 2 && catalog.get("error").is_none(),
        "unexpected MCP tool discovery reply (id {}, error {})",
        catalog["id"],
        catalog["error"]
    );
    ensure!(
        catalog["result"]["tools"]
            .as_array()
            .is_some_and(|tools| tools.iter().any(|tool| tool["name"] == "describe")),
        "MCP did not list the describe tool after initialization"
    );
    ensure!(responses.next().is_none(), "unexpected extra MCP response");

    Ok(())
}

fn session(binary: &Path, graph: &Path, input: &[u8]) -> Result<Vec<Value>> {
    let output = succeeded(
        capture(
            Command::new(binary)
                .arg("session")
                .arg(graph)
                .current_dir(graph.parent().unwrap()),
            input,
            TIMEOUT,
        )?,
        "Mizume session",
    )?;
    let replies: Vec<Value> = std::str::from_utf8(&output)?
        .lines()
        .map(serde_json::from_str)
        .collect::<serde_json::Result<_>>()?;
    ensure!(
        replies.iter().all(|reply| reply["ok"] == true),
        "session refused an operation: {replies:?}"
    );
    Ok(replies)
}

fn capture(command: &mut Command, input: &[u8], timeout: Duration) -> Result<Output> {
    let mut stdin = tempfile::tempfile()?;
    stdin.write_all(input)?;
    stdin.rewind()?;
    let mut stdout = tempfile::tempfile()?;
    let mut stderr = tempfile::tempfile()?;
    let mut child = command
        .stdin(Stdio::from(stdin))
        .stdout(Stdio::from(stdout.try_clone()?))
        .stderr(Stdio::from(stderr.try_clone()?))
        .spawn()
        .with_context(|| format!("starting {command:?}"))?;
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if start.elapsed() >= timeout {
            let _ = child.kill();
            let _ = child.wait();
            anyhow::bail!("{command:?} exceeded {} seconds", timeout.as_secs());
        }
        std::thread::sleep(Duration::from_millis(10));
    };
    stdout.rewind()?;
    stderr.rewind()?;
    let mut output = Output {
        status,
        stdout: Vec::new(),
        stderr: Vec::new(),
    };
    stdout.read_to_end(&mut output.stdout)?;
    stderr.read_to_end(&mut output.stderr)?;
    Ok(output)
}

fn succeeded(output: Output, task: &str) -> Result<Vec<u8>> {
    ensure!(
        output.status.success(),
        "{task} failed ({}): {}{}",
        output.status,
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    Ok(output.stdout)
}

fn compiler(workspace: &Workspace) -> Result<PathBuf> {
    let mut cargo = workspace.cargo("build");
    cargo.args([
        "--locked",
        "--release",
        "-p",
        "mizume",
        "--bin",
        "mizume",
        "--message-format=json-render-diagnostics",
    ]);
    let output = cargo.stderr(Stdio::inherit()).output()?;
    ensure!(output.status.success(), "Mizume build failed");
    for line in output
        .stdout
        .split(|&byte| byte == b'\n')
        .filter(|line| !line.is_empty())
    {
        let message: serde_json::Value = serde_json::from_slice(line)?;
        if message["reason"] == "compiler-artifact"
            && message["target"]["name"] == "mizume"
            && let Some(binary) = message["executable"].as_str()
        {
            return Ok(PathBuf::from(binary));
        }
    }
    anyhow::bail!("Cargo did not report a Mizume executable")
}
