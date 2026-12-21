use crate::support::{command, file_digest, new_file, publish_directory, staging};
use anyhow::{Context, Result, ensure};
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
};

const ZLIB: &str = "da607da739fa6047df13e66a2af6b8bec7c2a498";

pub fn zlib(root: &Path, application: &str, zlib: &Path, output: &Path) -> Result<()> {
    ensure!(
        matches!(application, "pmtiles-tile" | "release-diff" | "zip-member"),
        "expected pmtiles-tile, release-diff, or zip-member"
    );
    ensure!(
        matches!(std::env::consts::OS, "macos" | "linux")
            && matches!(std::env::consts::ARCH, "aarch64" | "x86_64"),
        "unsupported archive build host"
    );
    let source = root.join("apps").join(application).join("native/archive.c");
    let work = tempfile::tempdir()?;
    let dir = work.path();
    unpack(zlib, ZLIB, dir)?;
    let linux = cfg!(target_os = "linux");
    let mut clang = Command::new("clang");
    if cfg!(all(target_os = "macos", target_arch = "x86_64")) {
        clang.args(["-arch", "x86_64"]);
    }
    if linux {
        clang.arg("-fPIC");
    }
    let compiler = if cfg!(all(target_os = "macos", target_arch = "x86_64")) {
        "clang -arch x86_64"
    } else {
        "clang"
    };
    let cflags = format!(
        "-std=gnu17 -O2 {}-Dfdopen=fdopen -Wno-deprecated-non-prototype",
        if linux { "-fPIC " } else { "" }
    );
    run(Command::new("./configure")
        .current_dir(dir)
        .arg("--static")
        .env("CC", compiler)
        .env("CFLAGS", cflags))?;
    run(Command::new("make")
        .current_dir(dir)
        .args(["-j2", "libz.a"]))?;
    run(clang
        .current_dir(dir)
        .args([
            "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", ".", "-c",
        ])
        .arg(source)
        .args(["-o", "adapter.o"]))?;
    let file = dir.join("verified-gzip.a");
    if linux {
        let input = b"CREATE verified-gzip.a\nADDMOD adapter.o\nADDLIB libz.a\nSAVE\nEND\n";
        super::support::succeeded(
            super::support::capture(
                Command::new("ar").current_dir(dir).arg("-M"),
                input,
                std::time::Duration::from_secs(30),
            )?,
            "merging native archives",
        )?;
    } else {
        run(Command::new("libtool").current_dir(dir).args([
            "-static",
            "-D",
            "-o",
            "verified-gzip.a",
            "adapter.o",
            "libz.a",
        ]))?;
        let mut bytes = fs::read(&file)?;
        normalize(&mut bytes)?;
        fs::write(&file, bytes)?;
    }
    install(&file, Some(&dir.join("LICENSE")), output)
}

pub fn mvt(root: &Path, vtzero: &Path, protozero: &Path, output: &Path) -> Result<()> {
    const VTZERO: &str = "c86e378d466950337f203e2dd5ee6aa743cabb3c";
    const PROTOZERO: &str = "f379578a3f7c8162aac0ac31c2696de09a5b5f93";
    ensure!(
        cfg!(target_arch = "aarch64") && matches!(std::env::consts::OS, "macos" | "linux"),
        "the MVT archive targets arm64 macOS and GNU/Linux"
    );
    let work = tempfile::tempdir()?;
    let dir = work.path();
    let vt = dir.join("vtzero");
    let proto = dir.join("protozero");
    unpack(vtzero, VTZERO, &vt)?;
    unpack(protozero, PROTOZERO, &proto)?;
    run(Command::new("clang++")
        .current_dir(root)
        .args(["-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC"])
        .arg(format!("-ffile-prefix-map={}=vtzero", vt.display()))
        .arg(format!("-ffile-prefix-map={}=protozero", proto.display()))
        .arg("-I")
        .arg(vt.join("include"))
        .arg("-I")
        .arg(proto.join("include"))
        .args(["-c", "apps/pmtiles-vector-properties/attributes.cpp", "-o"])
        .arg(dir.join("attributes.o")))?;
    let file = dir.join("attributes.a");
    if cfg!(target_os = "macos") {
        run(Command::new("libtool").current_dir(dir).args([
            "-static",
            "-D",
            "-o",
            "attributes.a",
            "attributes.o",
        ]))?;
    } else {
        run(Command::new("ar")
            .current_dir(dir)
            .args(["rcsD", "attributes.a", "attributes.o"]))?;
    }
    install(&file, None, output)
}

fn unpack(checkout: &Path, revision: &str, destination: &Path) -> Result<()> {
    let archive = command(
        Command::new("git")
            .arg("-C")
            .arg(checkout)
            .args(["archive", "--format=tar", revision]),
        "archiving pinned native source",
    )?;
    tar::Archive::new(&archive[..]).unpack(destination)?;
    Ok(())
}

fn install(file: &Path, license: Option<&Path>, output: &Path) -> Result<()> {
    let pin = file_digest(file)?;
    let output = std::path::absolute(output)?;
    let copy = |directory: &Path| -> Result<()> {
        if let Some(source) = license {
            install_file(&directory.join("zlib-LICENSE"), &fs::read(source)?)?;
        }
        install_file(&directory.join(format!("{pin}.a")), &fs::read(file)?)?;
        Ok(())
    };
    if output.is_dir() {
        copy(&output)?;
    } else {
        let stage = staging(&output)?;
        copy(stage.path())?;
        publish_directory(&stage, &output)?;
    }
    println!("{pin}");
    Ok(())
}

fn install_file(destination: &Path, contents: &[u8]) -> Result<()> {
    match fs::read(destination) {
        Ok(existing) => ensure!(
            existing == contents,
            "existing file differs: {}",
            destination.display()
        ),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            new_file(destination, contents)?
        }
        Err(error) => return Err(error.into()),
    }
    Ok(())
}

fn run(command: &mut Command) -> Result<()> {
    ensure!(
        command
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit())
            .status()?
            .success(),
        "{command:?} failed"
    );
    Ok(())
}
fn normalize(archive: &mut [u8]) -> Result<()> {
    fn number(field: &[u8]) -> Result<usize> {
        Ok(std::str::from_utf8(field)?.trim_end().parse()?)
    }
    fn integer(bytes: &[u8]) -> Result<usize> {
        Ok(u32::from_le_bytes(bytes.try_into()?) as usize)
    }
    ensure!(archive.starts_with(b"!<arch>\n"), "invalid Apple archive");
    let header = archive.get(8..68).context("short archive header")?;
    ensure!(&header[58..] == b"`\n", "invalid Apple archive header");
    let name = header[..16]
        .strip_prefix(b"#1/")
        .context("expected Apple extended archive name")?;
    let start = 68 + number(name)?;
    let end = 68 + number(&header[48..58])?;
    ensure!(
        start + 8 <= end && end <= archive.len(),
        "invalid index bounds"
    );
    let name = &archive[68..start];
    ensure!(
        name.strip_prefix(b"__.SYMDEF SORTED")
            .is_some_and(|tail| tail.iter().all(|b| *b == 0)),
        "expected 32-bit sorted Apple archive index"
    );
    let records = integer(&archive[start..start + 4])?;
    let tail = start + 4 + records;
    ensure!(
        records > 0 && records % 8 == 0 && tail + 4 <= end,
        "invalid Apple symbol index"
    );
    let length = integer(&archive[tail..tail + 4])?;
    let strings = tail + 4;
    ensure!(strings + length == end, "invalid Apple string table");
    let mut offsets = std::collections::BTreeSet::new();
    for entry in archive[start + 4..tail].chunks_exact(8) {
        let name = integer(&entry[..4])?;
        let object = integer(&entry[4..])?;
        ensure!(
            name < length && object >= end && archive.get(object + 58..object + 60) == Some(b"`\n"),
            "invalid Apple index entry"
        );
        offsets.insert(name);
    }
    let mut used = 0;
    for offset in offsets {
        ensure!(used == offset, "noncontiguous Apple string table");
        let size = archive[strings + offset..end]
            .iter()
            .position(|&b| b == 0)
            .filter(|size| *size > 0)
            .context("unterminated Apple index name")?;
        used += size + 1;
    }
    ensure!(
        length % 8 == 0 && length - used < 8,
        "invalid Apple index padding"
    );
    archive[strings + used..end].fill(0);
    Ok(())
}
