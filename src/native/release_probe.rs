//! Run a release host's existing acceptance executable against staged bytes.
use super::{file_digest, process};
use crate::{
    diagnostic::{Diagnostic, Execution},
    kernel::{Outcome, failure},
};
use serde::{Deserialize, Serialize};
use std::{
    fs, io,
    path::{Path, PathBuf},
    process::Stdio,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    executable: PathBuf,
    sha256: String,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    probe_sha256: String,
    pub(crate) artifact_sha256: String,
}

impl Approval {
    pub(crate) fn valid(&self) -> bool {
        self.executable.is_absolute()
            && self.sha256.len() == 64
            && self
                .sha256
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
    }

    pub(super) fn check(&self, candidate: &Path) -> Outcome<Receipt> {
        if !fs::metadata(&self.executable).map_err(probe_io)?.is_file() {
            return Err(failure(
                "release_probe_unavailable",
                None,
                "select a regular approved native probe executable",
            ));
        }
        let work = tempfile::tempdir().map_err(probe_io)?;
        let probe_dir = work.path().join("approved");
        let candidate_dir = work.path().join("candidate");
        fs::create_dir(&probe_dir).map_err(probe_io)?;
        fs::create_dir(&candidate_dir).map_err(probe_io)?;
        let probe = probe_dir.join("release-probe");
        fs::copy(&self.executable, &probe).map_err(probe_io)?;
        if file_digest(&probe)? != self.sha256 {
            return Err(failure(
                "release_probe_approval_mismatch",
                None,
                "the staged probe differs from the release policy's SHA-256",
            ));
        }
        let artifact_sha256 = file_digest(candidate)?;
        let name = candidate.file_name().expect("staged artifact filename");
        let artifact = candidate_dir.join(name);
        fs::copy(candidate, &artifact).map_err(probe_io)?;
        require_exact(&artifact, &artifact_sha256)?;
        let argument = artifact.to_str().ok_or_else(|| {
            failure(
                "release_probe_unavailable",
                None,
                "the staged artifact path needs to be UTF-8",
            )
        })?;
        let execution =
            process::execute_native(&probe, [argument.to_owned()], work.path(), Stdio::null())
                .map_err(probe_io)?;
        require_exact(&artifact, &artifact_sha256)?;
        if !matches!(execution, Execution::Exited { code: 0 }) {
            let mut diagnostic = Diagnostic::new(
                "release_probe_failed",
                None,
                "the approved acceptance executable rejected the staged artifact",
            );
            diagnostic.release_probe_execution = Some(execution);
            return Err(vec![diagnostic]);
        }
        require_exact(candidate, &artifact_sha256)?;
        Ok(Receipt {
            probe_sha256: self.sha256.clone(),
            artifact_sha256,
        })
    }
}

pub(super) fn require_exact(artifact: &Path, expected: &str) -> Outcome<()> {
    if !fs::symlink_metadata(artifact).is_ok_and(|item| item.is_file())
        || file_digest(artifact)? != expected
    {
        return Err(failure(
            "release_probe_artifact_changed",
            None,
            "the artifact differs from the bytes selected for the approved probe",
        ));
    }
    Ok(())
}

fn probe_io(error: io::Error) -> crate::kernel::Failure {
    failure("release_probe_unavailable", None, error.to_string())
}
