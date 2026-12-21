use crate::support::{capture, digest, file_digest, hex, succeeded};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

pub struct Application {
    pub name: String,
    file: PathBuf,
    bytes: Vec<u8>,
    spec: Value,
}

#[derive(Serialize, Deserialize)]
pub struct Receipt {
    pub source_sha256: String,
    pub spg_sha256: String,
    pub executable_sha256: String,
    pub verified: u64,
}

pub fn names(source: &Path) -> Result<Vec<String>> {
    let mut names = Vec::new();
    for entry in fs::read_dir(source.join("apps"))? {
        let entry = entry?;
        if entry.file_type().is_ok_and(|kind| kind.is_dir()) && entry.file_name() != "native" {
            names.push(
                entry
                    .file_name()
                    .into_string()
                    .map_err(|_| anyhow::anyhow!("invalid app directory"))?,
            );
        }
    }
    names.sort();
    Ok(names)
}

impl Application {
    pub fn open(source: &Path, name: &str) -> Result<Self> {
        ensure!(
            !name.is_empty()
                && name
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-'),
            "invalid application name: {name}"
        );
        let directory = source.join("apps").join(name);
        let mut specs = Vec::new();
        for entry in
            fs::read_dir(&directory).with_context(|| format!("opening application {name}"))?
        {
            let entry = entry?;
            if entry
                .file_name()
                .to_string_lossy()
                .ends_with(".component.json")
            {
                specs.push(entry.path());
            }
        }
        let [file] = specs.as_slice() else {
            anyhow::bail!("{name} must have exactly one .component.json file");
        };
        let bytes = fs::read(file)?;
        let spec = serde_json::from_slice(&bytes)?;
        Ok(Self {
            name: name.into(),
            file: file.clone(),
            bytes,
            spec,
        })
    }

    pub fn current_source_digest(&self) -> Result<String> {
        file_digest(&self.file)
    }

    pub fn archive_pins(&self, triple: &str) -> Result<BTreeSet<String>> {
        self.nodes()?
            .values()
            .filter(|node| node["kind"] == "native_archive")
            .map(|node| {
                let pin = node["targets"][triple]
                    .as_str()
                    .or_else(|| {
                        node.get("targets")
                            .is_none()
                            .then(|| node["sha256"].as_str())
                            .flatten()
                    })
                    .filter(|pin| hex(pin, 64));
                pin.map(str::to_owned).with_context(|| {
                    format!("{} requires an approved archive for {triple}", self.name)
                })
            })
            .collect()
    }

    fn nodes(&self) -> Result<&serde_json::Map<String, Value>> {
        self.spec["nodes"]
            .as_object()
            .context("application is missing nodes")
    }

    pub fn saved_examples(&self) -> Result<u64> {
        Ok(self
            .nodes()?
            .values()
            .filter(|node| {
                node["kind"] == "requirement"
                    && node["retained"] == true
                    && ["expected_result", "exit_code"]
                        .iter()
                        .any(|field| !node[*field].is_null())
            })
            .count() as u64)
    }

    pub fn build(
        &self,
        source: &Path,
        compiler: &Path,
        destination: &Path,
        archives: Option<&Path>,
    ) -> Result<Receipt> {
        let standard = source.join("mizume/stdlib");
        let standard = if standard.is_dir() {
            standard
        } else {
            source.join("stdlib")
        };
        let component = self
            .file
            .file_name()
            .and_then(|name| name.to_str())
            .context("component filename must be UTF-8")?;
        stage_dependencies(&self.spec, component, &standard, destination)?;
        fs::write(destination.join(component), &self.bytes)?;
        let input = serde_json::to_vec(&json!({
            "revision": 0,
            "output": self.name,
            "edits": [{"op": "assemble_component", "component": component}],
            "receipt": "summary",
        }))?;
        let graph = destination.join(format!("{}.spg.json", self.name));
        let mut command = Command::new(compiler);
        command
            .current_dir(destination)
            .arg("call")
            .arg(&graph)
            .args(["deliver", "-"]);
        if let Some(path) = archives {
            command.env("MIZUME_NATIVE_ARCHIVES", path);
        }
        let data = succeeded(
            capture(&mut command, &input, Duration::from_secs(240))?,
            &self.name,
        )?;
        let receipt: Value = serde_json::from_slice(&data)?;
        let executable_sha256 = file_digest(&destination.join(&self.name))?;
        ensure!(
            receipt["artifact"]["status"] == "published"
                && receipt["artifact"]["sha256"] == executable_sha256,
            "published artifact differs from the verification receipt"
        );
        let verified = receipt["verified_requirements_count"]
            .as_u64()
            .context("missing verification count")?;
        let expected = self.saved_examples()?;
        ensure!(
            expected > 0 && verified == expected,
            "{} verified {verified} of {expected} saved native examples",
            self.name
        );
        Ok(Receipt {
            source_sha256: digest(&self.bytes),
            spg_sha256: file_digest(&graph)?,
            executable_sha256,
            verified,
        })
    }
}

fn stage_dependencies(
    app: &Value,
    filename: &str,
    standard: &Path,
    destination: &Path,
) -> Result<()> {
    let mut pending = vec![Cow::Borrowed(app)];
    let mut staged = BTreeSet::new();
    while let Some(component) = pending.pop() {
        let Some(dependencies) = component.get("dependencies") else {
            continue;
        };
        for dependency in dependencies
            .as_array()
            .context("invalid component dependencies")?
        {
            let source = &dependency["source"];
            let (name, suffix) = match (source["snapshot"].as_str(), source["component"].as_str()) {
                (Some(snapshot), None) => (snapshot, ".spg.json"),
                (None, Some(component)) => (component, ".component.json"),
                _ => anyhow::bail!("each dependency must name one snapshot or component"),
            };
            ensure!(
                name != filename
                    && Path::new(name).file_name().is_some_and(|file| file == name)
                    && name.ends_with(suffix),
                "invalid standard module filename: {name}"
            );
            if staged.insert(name.to_owned()) {
                let path = standard.join(name);
                if suffix == ".component.json" {
                    let bytes = fs::read(&path).with_context(|| format!("reading {name}"))?;
                    pending.push(Cow::Owned(
                        serde_json::from_slice(&bytes)
                            .with_context(|| format!("reading {name}"))?,
                    ));
                    fs::write(destination.join(name), bytes)?;
                } else {
                    fs::copy(path, destination.join(name))?;
                }
            }
        }
    }
    Ok(())
}

pub fn archives(compiler: &Path, supplied: Option<&Path>) -> Result<Option<PathBuf>> {
    let candidate = supplied
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("MIZUME_NATIVE_ARCHIVES").map(PathBuf::from));
    if let Some(path) = candidate {
        let path = path
            .canonicalize()
            .context("opening approved native archive directory")?;
        ensure!(path.is_dir(), "native archives must be a directory");
        return Ok(Some(path));
    }
    let path = compiler.parent().unwrap().join("native-archives");
    Ok(path.is_dir().then_some(path))
}
