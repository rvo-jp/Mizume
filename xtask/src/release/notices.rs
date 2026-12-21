use super::{Target, metadata};
use crate::support::command;
use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
    process::Command,
};

const PREFIXES: [&str; 5] = ["license", "licence", "copying", "copyright", "notice"];

pub(super) fn mizume_package<'a>(source: &Path, metadata: &'a Value) -> Result<&'a Value> {
    let manifest = source.join("mizume/Cargo.toml");
    let manifest = if manifest.is_file() {
        manifest
    } else {
        source.join("Cargo.toml")
    };
    metadata["packages"]
        .as_array()
        .context("missing Cargo packages")?
        .iter()
        .find(|package| {
            package["name"] == "mizume"
                && package["manifest_path"]
                    .as_str()
                    .is_some_and(|path| Path::new(path) == manifest)
        })
        .context("Cargo metadata does not describe the tagged Mizume package")
}

pub(super) fn write(
    source: &Path,
    destination: &Path,
    target: Target,
    license: &Path,
) -> Result<()> {
    let metadata = metadata(source, &["--filter-platform", target.triple])?;
    let package = mizume_package(source, &metadata)?;
    let root = package["id"]
        .as_str()
        .context("missing Mizume package identifier")?;
    let packages = indexed(&metadata["packages"])?;
    let nodes = indexed(&metadata["resolve"]["nodes"])?;
    let mut seen = BTreeSet::new();
    let mut pending = vec![root];
    let mut dependencies = Vec::new();
    while let Some(id) = pending.pop() {
        if !seen.insert(id) {
            continue;
        }
        if id != root {
            dependencies.push(*packages.get(id).context("missing resolved package")?);
        }
        for dep in nodes.get(id).context("missing resolved dependency node")?["deps"]
            .as_array()
            .context("missing dependency list")?
        {
            let kinds = dep["dep_kinds"]
                .as_array()
                .context("missing dependency kinds")?;
            // Runtime and build dependencies contribute to the shipped executable.
            if kinds.iter().any(|kind| kind["kind"] != "dev") {
                pending.push(
                    dep["pkg"]
                        .as_str()
                        .context("missing dependency package ID")?,
                );
            }
        }
    }
    dependencies.sort_by_key(|package| (package["name"].as_str(), package["version"].as_str()));
    let notices = destination.join("notices");
    fs::create_dir(&notices)?;
    let mut report = format!(
        "# Third-party notices for {}\n\n| Package | Version | License |\n| --- | --- | --- |\n",
        target.name
    );
    for package in dependencies {
        let name = package["name"].as_str().context("missing package name")?;
        let version = package["version"]
            .as_str()
            .context("missing package version")?;
        let slug = format!("{name}-{version}");
        let directory = Path::new(
            package["manifest_path"]
                .as_str()
                .context("package manifest missing")?,
        )
        .parent()
        .context("package directory missing")?;
        let output = notices.join(&slug);
        fs::create_dir(&output)?;
        let mut files = BTreeSet::new();
        for entry in fs::read_dir(directory)? {
            let entry = entry?;
            let name = entry.file_name().to_string_lossy().to_lowercase();
            if entry.path().is_file() && PREFIXES.iter().any(|prefix| name.starts_with(prefix)) {
                files.insert(entry.path());
            }
        }
        if let Some(declared) = package["license_file"].as_str() {
            let declared = directory.join(declared);
            if !files.contains(&declared) {
                let unique = output.join("declared");
                fs::create_dir(&unique)?;
                fs::copy(
                    &declared,
                    unique.join(declared.file_name().context("invalid declared license")?),
                )?;
                files.insert(declared);
            }
        }
        ensure!(
            !files.is_empty(),
            "cannot find license or notice files for {slug}"
        );
        for file in files {
            let destination = output.join(file.file_name().unwrap());
            if !destination.exists() {
                fs::copy(file, destination)?;
            }
        }
        let terms = package["license"]
            .as_str()
            .or(package["license_file"].as_str())
            .context("package license missing")?;
        report.push_str(&format!(
            "| [{name}](notices/{slug}/) | {version} | {terms} |\n"
        ));
    }

    let sysroot = command(
        Command::new("rustc")
            .current_dir(source)
            .args(["--print", "sysroot"]),
        "finding the build toolchain notices",
    )?;
    let rust = Path::new(std::str::from_utf8(&sysroot)?.trim()).join("share/doc/rust");
    let rust_output = notices.join("rust-standard-library");
    fs::create_dir(&rust_output)?;
    fs::copy(
        rust.join("COPYRIGHT-library.html"),
        rust_output.join("COPYRIGHT-library.html"),
    )
    .context("install rust-docs for the compiler used to build the release")?;
    for file in ["LICENSE-APACHE", "LICENSE-MIT", "COPYRIGHT"] {
        if rust.join(file).is_file() {
            fs::copy(rust.join(file), rust_output.join(file))?;
        }
    }
    let zlib = notices.join("zlib");
    fs::create_dir(&zlib)?;
    fs::copy(license, zlib.join("LICENSE"))?;
    let vector = notices.join("pmtiles-vector-properties");
    fs::create_dir(&vector)?;
    for name in [
        "vtzero-LICENSE",
        "protozero-LICENSE",
        "protozero-LICENSE.from_folly",
    ] {
        fs::copy(
            source
                .join("apps/pmtiles-vector-properties/notices")
                .join(name),
            vector.join(name),
        )?;
    }
    report.push_str("\n- [Rust standard library](notices/rust-standard-library/COPYRIGHT-library.html)\n\
                     - [zlib](notices/zlib/LICENSE), included by the archive and tile applications\n\
                     - [vtzero and protozero, including material from Folly](notices/pmtiles-vector-properties/)\n");
    fs::write(destination.join("THIRD_PARTY_NOTICES.md"), report)?;
    Ok(())
}

fn indexed(items: &Value) -> Result<BTreeMap<&str, &Value>> {
    items
        .as_array()
        .context("missing Cargo metadata entries")?
        .iter()
        .map(|item| {
            Ok((
                item["id"].as_str().context("missing Cargo metadata ID")?,
                item,
            ))
        })
        .collect()
}
