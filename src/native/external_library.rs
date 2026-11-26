//! Stage an external shared library and the explicitly pinned files it loads by relative path.
use super::{Host, StagedBinary, StagedLibrary, file_digest, output_failure};
use crate::{
    kernel::{Outcome, failure},
    model::deserialize_unique_keys,
    store::parent,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::Path,
};

const MAX_MEMBERS: usize = 256;
const MAX_MANIFEST: usize = 256 * 1024;

pub(crate) enum Source<'a> {
    File(&'a Path),
    Bundle(&'a Path),
}

pub(crate) struct LibraryFingerprint {
    pub(crate) sha256: String,
    pub(crate) runtime_bundle_sha256: Option<String>,
}

impl LibraryFingerprint {
    pub(crate) fn standalone(sha256: String) -> Self {
        Self {
            sha256,
            runtime_bundle_sha256: None,
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Bundle {
    format: u32,
    library: String,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    files: BTreeMap<String, String>,
}

pub(super) struct Staged {
    pub(super) library: StagedLibrary,
    pub(super) fingerprint: LibraryFingerprint,
    bundle_members: BTreeMap<String, String>,
}

pub(super) fn stage(source: Source<'_>) -> Outcome<Staged> {
    let directory = tempfile::tempdir().map_err(output_failure)?;
    let root = directory.path();
    let (binary, fingerprint, bundle_members) = match source {
        Source::File(source) => {
            let source = source.canonicalize().map_err(output_failure)?;
            if !fs::metadata(&source).map_err(output_failure)?.is_file() {
                return Err(failure(
                    "invalid_external_library",
                    None,
                    "select a regular native shared-library file",
                ));
            }
            let binary = root.join(format!("external{}", Host::required()?.library_suffix()));
            fs::copy(source, &binary).map_err(output_failure)?;
            let fingerprint = LibraryFingerprint::standalone(file_digest(&binary)?);
            (binary, fingerprint, BTreeMap::new())
        }
        Source::Bundle(manifest) => {
            let bundle = read(manifest)?;
            let source = parent(manifest).canonicalize().map_err(output_failure)?;
            for name in bundle.files.keys() {
                let origin = source.join(name).canonicalize().map_err(output_failure)?;
                if !origin.starts_with(&source)
                    || !fs::metadata(&origin).map_err(output_failure)?.is_file()
                {
                    return Err(invalid(format!(
                        "{name} needs a regular file within the bundle directory"
                    )));
                }
                let destination = root.join(name);
                fs::create_dir_all(parent(&destination)).map_err(output_failure)?;
                fs::copy(&origin, &destination).map_err(output_failure)?;
            }
            let encoded =
                serde_json::to_vec(&bundle).map_err(|error| invalid(error.to_string()))?;
            let fingerprint = LibraryFingerprint {
                sha256: bundle.files[&bundle.library].clone(),
                runtime_bundle_sha256: Some(format!("{:x}", Sha256::digest(encoded))),
            };
            (root.join(bundle.library), fingerprint, bundle.files)
        }
    };
    let staged = Staged {
        library: StagedLibrary {
            artifact: StagedBinary { binary, directory },
            has_external: true,
        },
        fingerprint,
        bundle_members,
    };
    if !staged.bundle_members.is_empty() {
        staged.require_match()?;
    }
    Ok(staged)
}

impl Staged {
    pub(super) fn require_match(&self) -> Outcome<()> {
        if self.bundle_members.is_empty() {
            return super::require_staged_library_digest(&self.library, &self.fingerprint.sha256);
        }
        let root = self.library.artifact.directory.path();
        for (file, expected) in &self.bundle_members {
            if file_digest(&root.join(file))? != *expected {
                return Err(failure(
                    "runtime_bundle_digest_mismatch",
                    None,
                    format!("the native bundle file {file} has a different SHA-256"),
                ));
            }
        }
        Ok(())
    }
}

fn read(path: &Path) -> Outcome<Bundle> {
    if !fs::metadata(path).map_err(output_failure)?.is_file() {
        return Err(invalid("select a runtime bundle manifest file"));
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(output_failure)?
        .take((MAX_MANIFEST + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(output_failure)?;
    if bytes.len() > MAX_MANIFEST {
        return Err(invalid("runtime bundle manifests must fit in 256 KiB"));
    }
    let bundle: Bundle =
        serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))?;
    if bundle.format != 1
        || !bundle.files.contains_key(&bundle.library)
        || !(1..=MAX_MEMBERS).contains(&bundle.files.len())
        || !bundle
            .files
            .iter()
            .all(|(name, digest)| relative(name) && valid_digest(digest))
    {
        return Err(invalid(
            "use format 1 with a library entry, 1 to 256 relative files and lowercase SHA-256",
        ));
    }
    Ok(bundle)
}

fn relative(name: &str) -> bool {
    name.split('/')
        .all(|part| !matches!(part, "" | "." | "..") && !part.contains(['\\', '\0']))
}

fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn invalid(message: impl Into<String>) -> crate::kernel::Failure {
    failure("invalid_runtime_bundle", None, message)
}
