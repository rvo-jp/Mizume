mod notices;

use crate::{
    app::{Application, Receipt},
    check::{platform, smoke},
    prepare::{self, TreeProfile},
    support::{
        capture, command, compiler, digest, file_digest, hex, publish_directory, staging, succeeded,
    },
};
use anyhow::{Context, Result, ensure};
use flate2::{Compression, GzBuilder};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File, Permissions},
    io::Write,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

const LEGACY_PREVIEW_APPS: &[&str] = &[
    "gtfs-pathway-audit",
    "pmtiles-tile",
    "pmtiles-vector-properties",
    "release-diff",
    "zip-member",
];

#[derive(Clone, Copy)]
struct Target {
    name: &'static str,
    os: &'static str,
    triple: &'static str,
}

const MAC: Target = Target {
    name: "macos-arm64",
    os: "macos",
    triple: "aarch64-apple-darwin",
};
const LINUX: Target = Target {
    name: "linux-arm64",
    os: "linux",
    triple: "aarch64-unknown-linux-gnu",
};

struct Source {
    commit: String,
    sha256: String,
    version: String,
    directory: tempfile::TempDir,
    apps: Vec<Application>,
}

impl Source {
    fn open(root: &Path, commit: &str) -> Result<Self> {
        ensure!(
            hex(commit, 40)
                && git(root).args(["cat-file", "-t", commit]).output()?.stdout == b"commit\n",
            "use the full Git commit ID of the distribution candidate"
        );
        let bytes = command(
            git(root).args(["archive", "--format=tar", commit]),
            "archiving source",
        )?;
        let sha256 = digest(&bytes);
        let directory = tempfile::tempdir()?;
        let path = directory.path();
        tar::Archive::new(bytes.as_slice()).unpack(path)?;
        let metadata = metadata(path, &["--no-deps"])?;
        let package = notices::mizume_package(path, &metadata)?;
        let version = package["version"]
            .as_str()
            .context("Mizume package version")?
            .to_owned();
        let names = match package["metadata"]["mizume"].get("preview-apps") {
            None => LEGACY_PREVIEW_APPS.to_vec(),
            Some(names) => names
                .as_array()
                .context("preview-apps must be a list")?
                .iter()
                .map(|name| name.as_str().context("preview application must be a name"))
                .collect::<Result<Vec<_>>>()?,
        };
        let unique: BTreeSet<_> = names.iter().collect();
        ensure!(
            !names.is_empty() && names.len() == unique.len(),
            "preview-apps must name a distinct, nonempty set of applications"
        );
        let apps = names
            .into_iter()
            .map(|name| Application::open(path, name))
            .collect::<Result<_>>()?;
        Ok(Self {
            commit: commit.into(),
            sha256,
            version,
            directory,
            apps,
        })
    }

    fn pins(&self, target: Target) -> Result<BTreeSet<String>> {
        let mut pins = BTreeSet::new();
        for app in &self.apps {
            pins.extend(app.archive_pins(target.triple)?);
        }
        Ok(pins)
    }
}

fn git(root: &Path) -> Command {
    let mut git = Command::new("git");
    git.current_dir(root);
    git
}

fn metadata(source: &Path, flags: &[&str]) -> Result<Value> {
    let bytes = command(
        Command::new("cargo")
            .current_dir(source)
            .args(["metadata", "--format-version", "1", "--locked"])
            .args(flags),
        "resolved Cargo metadata",
    )?;
    Ok(serde_json::from_slice(&bytes)?)
}

#[derive(Serialize, Deserialize)]
struct Proof {
    target: String,
    source_commit: String,
    source_archive_sha256: String,
    binary_sha256: String,
    apps: BTreeMap<String, Receipt>,
    files: BTreeMap<PathBuf, String>,
}

pub fn stage(
    root: &Path,
    commit: &str,
    output: &Path,
    archives: &Path,
    license: &Path,
) -> Result<()> {
    let target = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("macos", "aarch64") => MAC,
        ("linux", "aarch64") => LINUX,
        _ => anyhow::bail!("stage requires a supported arm64 build host"),
    };
    let output = std::path::absolute(output)?;
    let stage = staging(&output)?;
    let source = Source::open(root, commit)?;
    let checkout = source.directory.path();
    let work = tempfile::tempdir()?;
    let binary = compiler(checkout, None, Some(work.path()))?;
    let version = succeeded(
        capture(
            Command::new(&binary).arg("--version"),
            b"",
            Duration::from_secs(10),
        )?,
        "checking CLI version",
    )?;
    ensure!(
        version == format!("mizume {}\n", source.version).as_bytes(),
        "unexpected CLI version"
    );
    platform(&binary, target.os, true)?;
    smoke(checkout, &binary)?;

    let payload = stage.path().join("payload");
    fs::create_dir(&payload)?;
    checked_copy(
        &binary,
        &payload.join("mizume"),
        &file_digest(&binary)?,
        true,
    )?;
    let pins = source.pins(target)?;
    fs::create_dir(payload.join("native-archives"))?;
    for pin in pins {
        let name = format!("{pin}.a");
        checked_copy(
            &archives.join(&name),
            &payload.join("native-archives").join(name),
            &pin,
            false,
        )?;
    }
    let mut apps = BTreeMap::new();
    for app in &source.apps {
        let scratch = tempfile::tempdir()?;
        let receipt = app.build(
            checkout,
            &binary,
            scratch.path(),
            Some(&payload.join("native-archives")),
        )?;
        let executable = scratch.path().join(&app.name);
        platform(&executable, target.os, true)?;
        checked_copy(
            &executable,
            &payload.join(&app.name),
            &receipt.executable_sha256,
            true,
        )?;
        apps.insert(app.name.clone(), receipt);
    }
    for file in [
        "LICENSE",
        "examples/create.jsonl",
        "examples/update.jsonl",
        "examples/tsv.jsonl",
    ] {
        let destination = payload.join(file);
        fs::create_dir_all(destination.parent().unwrap())?;
        fs::copy(checkout.join(file), destination)?;
    }
    fs::write(payload.join("SOURCE_COMMIT"), format!("{commit}\n"))?;
    fs::write(
        payload.join("README.md"),
        format!(
            "# Mizume {} for {}\n\nRun ./mizume --version. The examples are JSON Lines inputs for mizume session.\n\n\
         The included native file-processing programs accept --help. Keep native-archives beside mizume for application builds.\n\n\
         See THIRD_PARTY_NOTICES.md for dependency notices. Source commit {}.\n",
            source.version, target.name, commit
        ),
    )?;
    notices::write(checkout, &payload, target, license)?;
    let proof = Proof {
        target: target.name.into(),
        source_commit: commit.into(),
        source_archive_sha256: source.sha256,
        binary_sha256: file_digest(&payload.join("mizume"))?,
        apps,
        files: hashes(&payload)?,
    };
    fs::write(
        stage.path().join("receipt.json"),
        serde_json::to_vec_pretty(&proof)?,
    )?;
    publish_directory(&stage, &output)?;
    println!("{}", output.display());
    Ok(())
}

pub fn bundle(
    root: &Path,
    commit: &str,
    output: &Path,
    mac: Option<&Path>,
    linux: Option<&Path>,
) -> Result<()> {
    ensure!(
        mac.is_some() || linux.is_some(),
        "provide at least one verified native stage"
    );
    let output = std::path::absolute(output)?;
    let stage = staging(&output)?;
    let source = Source::open(root, commit)?;
    let prefix = format!("mizume-{}-source", source.version);
    let source_bytes = command(
        git(root).args([
            "archive",
            "--format=tar",
            &format!("--prefix={prefix}/"),
            commit,
        ]),
        "archiving tagged source",
    )?;
    let mut source_archive = gzip(File::create(stage.path().join(format!("{prefix}.tar.gz")))?);
    source_archive.write_all(&source_bytes)?;
    source_archive.finish()?;
    for (target, input) in [(MAC, mac), (LINUX, linux)] {
        if let Some(input) = input {
            binary_attachment(stage.path(), &source, target, input)?;
        }
    }
    let mut checksums = String::new();
    for (file, sha) in hashes(stage.path())? {
        checksums.push_str(&format!("{sha}  {}\n", file.display()));
    }
    fs::write(stage.path().join("SHA256SUMS"), checksums)?;
    publish_directory(&stage, &output)?;
    println!("{}", output.display());
    Ok(())
}

fn binary_attachment(output: &Path, source: &Source, target: Target, input: &Path) -> Result<()> {
    let proof: Proof = serde_json::from_slice(&fs::read(input.join("receipt.json"))?)?;
    ensure!(
        proof.target == target.name
            && proof.source_commit == source.commit
            && proof.source_archive_sha256 == source.sha256,
        "stage does not match the tagged source and platform: {}",
        target.name
    );
    let payload = input.join("payload");
    let files = list_files(&payload)?;
    ensure!(
        files == proof.files.keys().cloned().collect::<Vec<_>>(),
        "stage file set differs from its receipt"
    );
    let pin_files = source
        .pins(target)?
        .into_iter()
        .map(|pin| {
            (
                PathBuf::from("native-archives").join(format!("{pin}.a")),
                pin,
            )
        })
        .collect::<BTreeMap<_, _>>();
    let mut executable_hashes = BTreeMap::from([(PathBuf::from("mizume"), proof.binary_sha256)]);
    ensure!(
        proof.apps.len() == source.apps.len(),
        "incorrect staged application set"
    );
    for app in &source.apps {
        let receipt = proof
            .apps
            .get(&app.name)
            .with_context(|| format!("missing verification for {}", app.name))?;
        ensure!(
            receipt.source_sha256 == file_digest(&app.file)?
                && receipt.verified == app.saved_examples()?
                && receipt.verified > 0,
            "verification does not match tagged component {}",
            app.name
        );
        executable_hashes.insert(PathBuf::from(&app.name), receipt.executable_sha256.clone());
    }
    for (path, sha) in executable_hashes.iter().chain(pin_files.iter()) {
        ensure!(
            proof.files.get(path) == Some(sha),
            "missing or unverified staged file: {}",
            path.display()
        );
    }
    ensure!(
        files
            .iter()
            .filter(|path| path.starts_with("native-archives"))
            .count()
            == pin_files.len(),
        "stage contains unapproved native archives"
    );

    let name = format!("mizume-{}-{}", source.version, target.name);
    let attachment = output.join(format!("{name}.tar.gz"));
    let mut archive = tar::Builder::new(gzip(File::create(&attachment)?));
    for file in files {
        let bytes = fs::read(payload.join(&file))?;
        ensure!(
            digest(&bytes) == proof.files[&file],
            "staged file changed: {}",
            file.display()
        );
        let mut header = tar::Header::new_gnu();
        header.set_size(bytes.len() as u64);
        header.set_mode(if executable_hashes.contains_key(&file) {
            0o755
        } else {
            0o644
        });
        archive.append_data(&mut header, Path::new(&name).join(&file), &*bytes)?;
    }
    archive.into_inner()?.finish()?;
    if source
        .apps
        .iter()
        .any(|app| app.name == "tree-content-audit")
    {
        prepare::tree(
            &attachment,
            &file_digest(&attachment)?,
            &name,
            &output.join(format!("{name}.tree.tsv")),
            TreeProfile::Archive,
        )?;
    }
    Ok(())
}

fn gzip(output: File) -> flate2::write::GzEncoder<File> {
    GzBuilder::new()
        .mtime(0)
        .write(output, Compression::default())
}

fn checked_copy(from: &Path, to: &Path, expected: &str, executable: bool) -> Result<()> {
    fs::copy(from, to).with_context(|| format!("copying {}", from.display()))?;
    ensure!(
        file_digest(to)? == expected,
        "unapproved bytes in {}",
        from.display()
    );
    fs::set_permissions(
        to,
        Permissions::from_mode(if executable { 0o755 } else { 0o644 }),
    )?;
    Ok(())
}

fn list_files(root: &Path) -> Result<Vec<PathBuf>> {
    ensure!(
        fs::symlink_metadata(root)?.is_dir(),
        "expected a payload directory"
    );
    let mut files = Vec::new();
    let mut directories = vec![root.to_owned()];
    while let Some(path) = directories.pop() {
        for entry in fs::read_dir(path)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            if kind.is_dir() {
                directories.push(entry.path());
            } else {
                ensure!(
                    kind.is_file(),
                    "unsupported staged file: {}",
                    entry.path().display()
                );
                files.push(entry.path().strip_prefix(root)?.to_owned());
            }
        }
    }
    files.sort();
    Ok(files)
}

fn hashes(root: &Path) -> Result<BTreeMap<PathBuf, String>> {
    list_files(root)?
        .into_iter()
        .map(|p| Ok((p.clone(), file_digest(&root.join(p))?)))
        .collect()
}
