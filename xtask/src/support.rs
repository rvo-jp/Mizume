use anyhow::{Context, Result, ensure};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, Read, Seek, Write},
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};

pub fn root() -> &'static Path {
    Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap()
}

pub fn capture(command: &mut Command, input: &[u8], timeout: Duration) -> Result<Output> {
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

pub fn succeeded(output: Output, task: &str) -> Result<Vec<u8>> {
    ensure!(
        output.status.success(),
        "{task} failed ({}): {}{}",
        output.status,
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    Ok(output.stdout)
}

pub fn command(command: &mut Command, task: &str) -> Result<Vec<u8>> {
    let output = command
        .output()
        .with_context(|| format!("starting {task}"))?;
    succeeded(output, task)
}

pub fn digest(data: &[u8]) -> String {
    encode(Sha256::digest(data).into())
}

pub fn file_digest(path: &Path) -> Result<String> {
    let file = File::open(path).with_context(|| format!("reading {}", path.display()))?;
    digest_reader(file).map(|(_, digest)| digest)
}

pub fn digest_reader(mut reader: impl Read) -> Result<(u64, String)> {
    let mut hash = Sha256::new();
    let mut buffer = [0; 32768];
    let mut length = 0;
    loop {
        let count = reader.read(&mut buffer)?;
        if count == 0 {
            return Ok((length, encode(hash.finalize().into())));
        }
        length += count as u64;
        hash.update(&buffer[..count]);
    }
}

fn encode(bytes: [u8; 32]) -> String {
    use std::fmt::Write as _;
    let mut output = String::with_capacity(64);
    for byte in bytes {
        write!(output, "{byte:02x}").expect("writing to String cannot fail");
    }
    output
}

pub fn bounded(mut input: impl Read, limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    input.by_ref().take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "input exceeds {limit} bytes");
    Ok(bytes)
}

pub fn hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn new_file(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut file = tempfile::NamedTempFile::new_in(parent)?;
    file.write_all(bytes)?;
    file.persist_noclobber(path)
        .with_context(|| format!("creating {}", path.display()))?;
    Ok(())
}

pub fn staging(output: &Path) -> Result<tempfile::TempDir> {
    ensure!(
        output.file_name().is_some(),
        "expected a new output directory"
    );
    let parent = output.parent().context("output must have a parent")?;
    fs::create_dir_all(parent)?;
    match fs::symlink_metadata(output) {
        Ok(_) => anyhow::bail!("output already exists: {}", output.display()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    Ok(tempfile::tempdir_in(parent)?)
}

pub fn publish_directory(stage: &tempfile::TempDir, output: &Path) -> Result<()> {
    use rustix::fs::{CWD, RenameFlags, renameat_with};
    renameat_with(CWD, stage.path(), CWD, output, RenameFlags::NOREPLACE)
        .with_context(|| format!("publishing {}", output.display()))
}

pub fn compiler(
    source: &Path,
    executable: Option<&Path>,
    target_dir: Option<&Path>,
) -> Result<PathBuf> {
    if let Some(executable) = executable {
        return executable
            .canonicalize()
            .context("opening Mizume executable");
    }
    let mut cargo = Command::new("cargo");
    cargo.current_dir(source).args([
        "build",
        "--locked",
        "--release",
        "-p",
        "mizume",
        "--bin",
        "mizume",
        "--message-format=json-render-diagnostics",
    ]);
    if let Some(dir) = target_dir {
        cargo.arg("--target-dir").arg(dir);
    }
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
