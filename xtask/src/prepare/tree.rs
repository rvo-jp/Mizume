use crate::support::{bounded, capture, digest, digest_reader, hex, new_file};
use anyhow::{Context, Result, ensure};
use clap::ValueEnum;
use flate2::read::MultiGzDecoder;
use rustix::{
    fd::{AsFd, OwnedFd},
    fs::{self, AtFlags, Dev, FileType, Mode, OFlags, Stat},
};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    fs::File,
    io::{self, Read, Write},
    path::Path,
    process::Command,
    time::Duration,
};

const DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::CLOEXEC)
    .union(OFlags::NOFOLLOW);

#[derive(Clone, Copy, Default, Eq, PartialEq, ValueEnum)]
pub(crate) enum TreeProfile {
    #[default]
    Compact,
    Large,
    Archive,
}

impl TreeProfile {
    fn file_limit(self) -> u64 {
        match self {
            Self::Compact => 128 << 10,
            Self::Large => 16 << 20,
            Self::Archive => self.read_budget(),
        }
    }

    fn read_budget(self) -> u64 {
        match self {
            Self::Compact | Self::Large => 32 << 20,
            Self::Archive => 64 << 20,
        }
    }
}

#[derive(Serialize)]
pub(crate) struct TreeReceipt {
    bytes: u64,
    entries: usize,
    manifest_sha256: String,
}

pub fn tree(
    archive: &Path,
    approval: &str,
    prefix: &str,
    output: &Path,
    profile: TreeProfile,
) -> Result<TreeReceipt> {
    ensure!(
        hex(approval, 64),
        "expected a canonical SHA-256 for the source archive"
    );
    name(prefix.as_bytes())?;
    let prefix = format!("{prefix}/");
    let payload = bounded(File::open(archive)?, 32 << 20)?;
    ensure!(
        digest(&payload) == approval,
        "source archive SHA-256 differs"
    );
    let expanded = MultiGzDecoder::new(payload.as_slice()).take((128 << 20) + 1);
    let mut archive = tar::Archive::new(expanded);
    let mut rows = BTreeMap::new();
    let mut total = 0;
    for (index, entry) in archive.entries()?.enumerate() {
        ensure!(index < 35000, "archive exceeds its member limit");
        let entry = entry?;
        let member = entry.path_bytes();
        let Some(relative) = member.strip_prefix(prefix.as_bytes()) else {
            continue;
        };
        let kind = entry.header().entry_type();
        if kind.is_dir() {
            let relative = relative.strip_suffix(b"/").unwrap_or(relative);
            if !relative.is_empty() {
                name(relative)?;
            }
            continue;
        }
        name(relative)?;
        let relative = std::str::from_utf8(relative)?.to_owned();
        ensure!(
            kind.is_file()
                && entry.size() <= profile.file_limit()
                && rows.len() < 4096
                && !rows.contains_key(&relative),
            "unsupported archive entry: {relative}"
        );
        let size = entry.size();
        ensure!(
            total + size + rows.len() as u64 + 1 <= profile.read_budget(),
            "checklist exceeds its total read budget"
        );
        let (read, hash) = digest_reader(entry)?;
        ensure!(read == size, "incomplete archive entry: {relative}");
        total += size;
        rows.insert(relative, (size, hash));
    }
    let mut expanded = archive.into_inner();
    io::copy(&mut expanded, &mut io::sink())?;
    ensure!(
        expanded.limit() > 0,
        "decompressed archive exceeds its byte limit"
    );
    let mut manifest = Vec::new();
    writeln!(manifest, "tree-v1\t{approval}")?;
    for (name, (size, digest)) in &rows {
        writeln!(manifest, "{digest}\t{size}\t{name}")?;
    }
    ensure!(
        !rows.is_empty() && manifest.len() <= 1 << 20,
        "checklist is empty or exceeds its byte limit"
    );
    new_file(output, &manifest)?;
    Ok(TreeReceipt {
        bytes: total,
        entries: rows.len(),
        manifest_sha256: digest(&manifest),
    })
}

fn name(value: &[u8]) -> Result<()> {
    ensure!(
        value.len() < 1024
            && value
                .iter()
                .all(|byte| (32..=126).contains(byte) && *byte != b'\\')
            && value
                .split(|byte| *byte == b'/')
                .all(|part| !matches!(part, b"" | b"." | b"..")),
        "unsupported relative name: {:?}",
        String::from_utf8_lossy(value)
    );
    Ok(())
}

type FileIdentity = (Dev, u64);

fn identity(stat: Stat) -> FileIdentity {
    (stat.st_dev, stat.st_ino)
}

fn ancestry(directory: &OwnedFd, excluded: FileIdentity) -> Result<()> {
    let mut current = rustix::io::dup(directory)?;
    for _ in 0..1024 {
        let here = identity(fs::fstat(&current)?);
        ensure!(
            here != excluded,
            "report directory belongs to the input tree"
        );
        current = fs::openat(&current, "..", DIRECTORY, Mode::empty())?;
        if identity(fs::fstat(&current)?) == here {
            return Ok(());
        }
    }
    anyhow::bail!("report ancestry exceeds its traversal limit");
}

fn destination(dir: impl AsFd, path: &Path, inputs: &[FileIdentity]) -> Result<()> {
    match fs::statat(dir, path, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(info) => ensure!(
            FileType::from_raw_mode(info.st_mode) == FileType::RegularFile
                && !inputs.contains(&identity(info)),
            "report destination is special or aliases an input file"
        ),
        Err(rustix::io::Errno::NOENT) => {}
        Err(error) => return Err(error.into()),
    }
    Ok(())
}

fn valid_receipt(bytes: &[u8], approval: &str, profile: TreeProfile) -> bool {
    let Ok(line) = std::str::from_utf8(bytes) else {
        return false;
    };
    let Some(line) = line.strip_suffix('\n') else {
        return false;
    };
    let fields = line.split('\t').collect::<Vec<_>>();
    let ["tree-audit", "1", tree, approved, count, total] = fields.as_slice() else {
        return false;
    };
    if bytes.len() > 200
        || [tree, approved]
            .iter()
            .any(|hash| !hex(&hash.to_ascii_lowercase(), 64))
        || !approved.eq_ignore_ascii_case(approval)
        || [count, total]
            .iter()
            .any(|field| !field.bytes().all(|b| b.is_ascii_digit()))
    {
        return false;
    }
    matches!((count.parse::<usize>(), total.parse::<usize>()),
        (Ok(count @ 1..=4096), Ok(total)) if total <= profile.read_budget() as usize - count)
}

pub fn report(
    auditor: &Path,
    tree: &Path,
    checklist: &Path,
    approval: &str,
    output: &Path,
    profile: TreeProfile,
) -> Result<()> {
    let auditor = auditor.canonicalize()?;
    let mut command = Command::new(&auditor);
    if profile != TreeProfile::Compact {
        let name = profile
            .to_possible_value()
            .context("unknown tree profile")?;
        command.args(["--profile", name.get_name()]);
    }
    let result = capture(
        command.arg(tree).arg(checklist).arg(approval),
        &[],
        Duration::from_secs(30),
    )?;
    if !result.status.success() {
        std::io::stderr().write_all(&result.stderr)?;
        std::process::exit(result.status.code().unwrap_or(74));
    }
    ensure!(
        valid_receipt(&result.stdout, approval, profile),
        "auditor returned an invalid receipt"
    );
    let name = Path::new(output.file_name().context("report needs a filename")?);
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let tree = fs::open(tree, DIRECTORY, Mode::empty())?;
    let dir = fs::open(parent, DIRECTORY, Mode::empty())?;
    let excluded = identity(fs::fstat(tree)?);
    let inputs = || -> Result<_> {
        Ok([
            identity(fs::stat(checklist)?),
            identity(fs::stat(&auditor)?),
        ])
    };
    ancestry(&dir, excluded)?;
    destination(&dir, name, &inputs()?)?;
    // Reserve a random name, then use the open directory for all publication operations.
    let random = tempfile::Builder::new()
        .prefix(".mizume-tree-audit-")
        .make_in(parent, |path| {
            fs::openat(
                &dir,
                path.file_name().unwrap(),
                OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::CLOEXEC,
                Mode::RUSR | Mode::WUSR,
            )
            .map(File::from)
            .map_err(io::Error::from)
        })?;
    let staging = random.path().file_name().unwrap().to_owned();
    // Tempfile's path-based cleanup must not run after the parent moves.
    let (mut file, mut temporary) = random.into_parts();
    temporary.disable_cleanup(true);
    let result = (|| {
        file.write_all(&result.stdout)?;
        file.sync_all()?;
        drop(file);
        ancestry(&dir, excluded)?;
        destination(&dir, name, &inputs()?)?;
        fs::renameat(&dir, &staging, &dir, name)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::unlinkat(&dir, &staging, AtFlags::empty());
    }
    result
}
