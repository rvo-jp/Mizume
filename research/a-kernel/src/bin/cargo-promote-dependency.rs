use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeSet,
    env,
    error::Error,
    fs::{self, File},
    io::BufReader,
    path::{Path, PathBuf},
    process::{Command, ExitCode, Output},
};

const USAGE: &str = "usage: cargo-promote-dependency SNAPSHOT REQUEST.json STORE";

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Request {
    package: String,
    revision: String,
    assemblies: Vec<Assembly>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Assembly {
    name: String,
    probe: String,
    action: Action,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Action {
    Advance,
    Retain,
}

impl Request {
    fn validate(&self) -> Result<(), Box<dyn Error>> {
        if !identifier(&self.package)
            || !matches!(self.revision.len(), 40 | 64)
            || !self.revision.bytes().all(|byte| byte.is_ascii_hexdigit())
        {
            return Err("expected a package name and a full Git revision".into());
        }
        let mut names = BTreeSet::new();
        for assembly in &self.assemblies {
            if !identifier(&assembly.name) || !identifier(&assembly.probe) {
                return Err("expected assembly directory and Cargo binary names".into());
            }
            if !names.insert(&assembly.name) {
                return Err(format!("duplicate assembly {}", assembly.name).into());
            }
        }
        if !self
            .assemblies
            .iter()
            .any(|assembly| matches!(assembly.action, Action::Advance))
        {
            return Err("at least one assembly must advance".into());
        }
        Ok(())
    }
}

fn identifier(value: &str) -> bool {
    let mut bytes = value.bytes();
    bytes
        .next()
        .is_some_and(|byte| byte.is_ascii_alphanumeric())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

fn copy_snapshot(from: &Path, into: &Path) -> Result<(), Box<dyn Error>> {
    for item in fs::read_dir(from)? {
        let item = item?;
        let target = into.join(item.file_name());
        let kind = item.file_type()?;
        if kind.is_dir() {
            fs::create_dir(&target)?;
            copy_snapshot(&item.path(), &target)?;
        } else if kind.is_file() {
            fs::copy(item.path(), target)?;
        } else {
            return Err(format!("unsupported snapshot entry {}", item.path().display()).into());
        }
    }
    Ok(())
}

struct AssemblyBuild<'a> {
    root: &'a Path,
    target: &'a Path,
}

impl AssemblyBuild<'_> {
    fn cargo(&self, args: &[&str]) -> Result<Output, Box<dyn Error>> {
        let output = Command::new("cargo")
            .args(args)
            .arg("--offline")
            .current_dir(self.root)
            .env("CARGO_TARGET_DIR", self.target)
            .output()?;
        if !output.status.success() {
            return Err(format!(
                "cargo {} failed in {} with {}\n{}{}",
                args[0],
                self.root.display(),
                output.status,
                String::from_utf8_lossy(&output.stdout),
                String::from_utf8_lossy(&output.stderr)
            )
            .into());
        }
        Ok(output)
    }

    fn metadata(&self) -> Result<Metadata, Box<dyn Error>> {
        let output = self.cargo(&["metadata", "--format-version", "1", "--locked"])?;
        let metadata: Metadata = serde_json::from_slice(&output.stdout)?;
        if metadata.workspace_root != self.root {
            return Err("each assembly must be its own Cargo workspace root".into());
        }
        Ok(metadata)
    }

    fn verify(
        &self,
        assembly: &Assembly,
        request: &Request,
        original_lock: &[u8],
    ) -> Result<(Verified, Vec<u8>), Box<dyn Error>> {
        let lock = self.root.join("Cargo.lock");
        if fs::read(&lock)? != original_lock {
            return Err("the lock changed before its assembly was processed".into());
        }
        let metadata = self.metadata()?;
        let change = match assembly.action {
            Action::Advance => {
                let before = metadata.resolution(&request.package)?;
                self.cargo(&[
                    "update",
                    "-p",
                    &request.package,
                    "--precise",
                    &request.revision,
                ])?;
                let after = self.metadata()?.resolution(&request.package)?;
                if before.other != after.other {
                    let removed: Vec<_> = before.other.difference(&after.other).collect();
                    let added: Vec<_> = after.other.difference(&before.other).collect();
                    return Err(format!(
                        "{} changed other package identities; removed {removed:?}, added {added:?}",
                        assembly.name
                    )
                    .into());
                }
                Some(Change {
                    before: before.selected,
                    after: after.selected,
                })
            }
            Action::Retain => None,
        };

        let locked = fs::read(&lock)?;
        if matches!(assembly.action, Action::Retain) && original_lock != locked {
            return Err(format!("{} changed a retained lock", assembly.name).into());
        }
        self.cargo(&["run", "--quiet", "--locked", "--bin", &assembly.probe])?;
        if fs::read(&lock)? != locked {
            return Err(format!("{} modified its lock during the probe", assembly.name).into());
        }
        Ok((
            Verified {
                assembly: assembly.name.clone(),
                change,
            },
            locked,
        ))
    }
}

#[derive(Deserialize)]
struct Metadata {
    workspace_root: PathBuf,
    packages: Vec<Package>,
}

#[derive(Deserialize)]
struct Package {
    name: String,
    id: String,
}

impl Metadata {
    fn resolution(self, package: &str) -> Result<Resolution, Box<dyn Error>> {
        let mut selected = None;
        let mut other = BTreeSet::new();
        for item in self.packages {
            if item.name == package {
                if selected.replace(item.id).is_some() {
                    return Err(format!("multiple resolved packages named {package}").into());
                }
            } else {
                other.insert(item.id);
            }
        }
        Ok(Resolution {
            selected: selected.ok_or_else(|| format!("package {package} was not resolved"))?,
            other,
        })
    }
}

struct Resolution {
    selected: String,
    other: BTreeSet<String>,
}

#[derive(Serialize)]
struct Change {
    before: String,
    after: String,
}

#[derive(Serialize)]
struct Verified {
    assembly: String,
    change: Option<Change>,
}

fn run() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [snapshot, request, store] = args.as_slice() else {
        return Err(USAGE.into());
    };
    let snapshot = fs::canonicalize(snapshot)?;
    let store = fs::canonicalize(store)?;
    if store.starts_with(&snapshot) {
        return Err("the candidate store must be outside the input snapshot".into());
    }

    let request: Request = serde_json::from_reader(BufReader::new(File::open(request)?))?;
    request.validate()?;
    let stage = tempfile::Builder::new()
        .prefix("cargo-promotion-")
        .tempdir_in(&store)?;
    let target = tempfile::tempdir_in(&store)?;
    copy_snapshot(&snapshot, stage.path())?;

    let original_locks = request
        .assemblies
        .iter()
        .map(|assembly| fs::read(stage.path().join(&assembly.name).join("Cargo.lock")))
        .collect::<Result<Vec<_>, _>>()?;
    let mut verified = Vec::new();
    let mut checked_locks = Vec::new();
    for (assembly, original_lock) in request.assemblies.iter().zip(original_locks) {
        let build = AssemblyBuild {
            root: &stage.path().join(&assembly.name),
            target: target.path(),
        };
        let (result, checked) = build
            .verify(assembly, &request, &original_lock)
            .map_err(|error| format!("{}: {error}", assembly.name))?;
        verified.push(result);
        checked_locks.push((build.root.join("Cargo.lock"), checked));
    }
    for (path, checked) in checked_locks {
        if fs::read(&path)? != checked {
            return Err(format!("a later probe changed {}", path.display()).into());
        }
    }
    let receipt = File::create_new(stage.path().join("promotion.json"))?;
    serde_json::to_writer_pretty(
        receipt,
        &serde_json::json!({
            "request": request,
            "verified": verified,
        }),
    )?;
    target.close()?;
    println!("{}", stage.keep().display());
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
