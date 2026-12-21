use crate::{
    app::{self, Application},
    support::{capture, compiler, succeeded},
};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{fs, path::Path, process::Command, time::Duration};

const TIMEOUT: Duration = Duration::from_secs(30);

pub fn run(
    source: &Path,
    apps: bool,
    binary: Option<&Path>,
    archives: Option<&Path>,
) -> Result<()> {
    if binary.is_none() {
        let status = Command::new("cargo")
            .current_dir(source)
            .args(["test", "--workspace", "--locked"])
            .status()?;
        ensure!(status.success(), "workspace tests failed");
    }
    let binary = compiler(source, binary, None)?;
    smoke(source, &binary)?;
    let work = tempfile::tempdir()?;
    let archives = app::archives(&binary, archives)?;
    let mut names: Vec<_> = if apps {
        fs::read_dir(source.join("apps"))?
            .filter_map(|entry| match entry {
                Ok(entry)
                    if entry.file_type().is_ok_and(|kind| kind.is_dir())
                        && entry.file_name() != "native" =>
                {
                    Some(
                        entry
                            .file_name()
                            .into_string()
                            .map_err(|_| anyhow::anyhow!("invalid app directory")),
                    )
                }
                Ok(_) => None,
                Err(error) => Some(Err(error.into())),
            })
            .collect::<Result<_>>()?
    } else {
        vec!["delimited-check".into()]
    };
    names.sort();
    let mut total = 0;
    for name in &names {
        let app = Application::open(source, name)?;
        let output = work.path().join(name);
        fs::create_dir(&output)?;
        total += app
            .build(source, &binary, &output, archives.as_deref())?
            .verified;
        if name == "delimited-check" {
            check_delimited(&output.join(name), &output)?;
        }
    }
    println!(
        "{} applications, {total} saved native examples",
        names.len()
    );
    Ok(())
}

pub fn smoke(source: &Path, binary: &Path) -> Result<()> {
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
    let mcp = succeeded(
        capture(
            Command::new(binary).arg("mcp").arg(&graph),
            format!("{request}\n").as_bytes(),
            TIMEOUT,
        )?,
        "MCP initialization",
    )?;
    let mcp: Value = serde_json::from_slice(&mcp)?;
    ensure!(
        mcp["id"] == 1 && mcp["result"]["serverInfo"] == json!({"name":"mizume","version":version}),
        "CLI and MCP report different identities"
    );

    for (index, fixture) in [
        include_bytes!("../fixtures/hex-handoff-504aeb6d.spg.json").as_slice(),
        include_bytes!("../fixtures/rle-bulk-c8ebeb30.spg.json").as_slice(),
        include_bytes!("../fixtures/rle-handoff-cffcfd5f.spg.json").as_slice(),
    ]
    .into_iter()
    .enumerate()
    {
        let path = directory.join(format!("legacy-{index}.spg.json"));
        fs::write(&path, fixture)?;
        let replies = session(binary, &path, b"{\"op\":\"inspect\"}\n")?;
        let original: Value = serde_json::from_slice(fixture)?;
        ensure!(
            replies.len() == 1 && replies[0]["result"] == original && fs::read(&path)? == fixture,
            "opening a published SPG changed its contents"
        );
    }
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

fn check_delimited(executable: &Path, output: &Path) -> Result<()> {
    let input = output.join("input.tsv");
    let mut text = b"a\tb\r\n\"".to_vec();
    text.resize(128 * 1024 - 1, b'x');
    text.extend_from_slice(b"\r\ninner\tfield\"\tlast\r\n");
    fs::write(&input, &text)?;
    let independent = csv::ReaderBuilder::new()
        .delimiter(b'\t')
        .has_headers(false)
        .from_reader(&text[..])
        .records()
        .collect::<csv::Result<Vec<_>>>()?;
    let good = succeeded(
        capture(
            Command::new(executable)
                .args(["--format", "tsv"])
                .arg(&input),
            b"",
            TIMEOUT,
        )?,
        "valid TSV",
    )?;
    let data: Value = serde_json::from_slice(&good)?;
    ensure!(
        data == json!({"records":independent.len(),"columns":independent[0].len(),"error":null,"byte":null}),
        "delimited checker differs from the independent reader"
    );
    fs::write(&input, b"a\tb\n1\n")?;
    let bad = capture(
        Command::new(executable)
            .args(["--format", "tsv"])
            .arg(&input),
        b"",
        TIMEOUT,
    )?;
    ensure!(
        bad.status.code() == Some(65)
            && bad.stdout.is_empty()
            && serde_json::from_slice::<Value>(&bad.stderr)?
                == json!({"records":1,"columns":2,"error":"inconsistent_column_count","byte":5}),
        "delimited checker changed its error contract"
    );
    Ok(())
}

pub fn platform(binary: &Path, os: &str, arm64: bool) -> Result<()> {
    use std::io::Read;
    let mut header = [0; 20];
    fs::File::open(binary)?.read_exact(&mut header)?;
    let valid = match os {
        "macos" => {
            header[..4] == [0xcf, 0xfa, 0xed, 0xfe]
                && u32::from_le_bytes(header[4..8].try_into()?)
                    == if arm64 { 0x0100_000c } else { 0x0100_0007 }
        }
        "linux" => {
            header[..6] == *b"\x7fELF\x02\x01"
                && u16::from_le_bytes(header[18..20].try_into()?) == if arm64 { 183 } else { 62 }
        }
        _ => false,
    };
    ensure!(valid, "unexpected native format for {}", binary.display());
    Ok(())
}
