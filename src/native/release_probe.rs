//! Run a release host's existing acceptance executable against staged bytes.
use super::{file_digest, process};
use crate::{
    diagnostic::{Diagnostic, Execution},
    kernel::{Outcome, failure},
    model::deserialize_unique_keys,
};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
    process::Stdio,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    executable: PathBuf,
    sha256: String,
    #[serde(default)]
    metrics: bool,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(transparent)]
pub(crate) struct Metrics(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, f64>,
);

#[derive(Serialize)]
pub(crate) struct Receipt {
    probe_sha256: String,
    pub(crate) artifact_sha256: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) metrics: Option<Metrics>,
}

pub(crate) fn valid_metric_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 48
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
}

impl Metrics {
    pub(crate) fn get(&self, name: &str) -> Option<f64> {
        self.0.get(name).copied()
    }
}

impl Approval {
    pub(crate) fn records_metrics(&self) -> bool {
        self.metrics
    }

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
        let report_path = work.path().join("metrics.json");
        let mut arguments = vec![probe_argument(&artifact)?];
        if self.metrics {
            arguments.push(probe_argument(&report_path)?);
        }
        let execution = process::execute_native(&probe, arguments, work.path(), Stdio::null())
            .map_err(probe_io)?;
        require_exact(&artifact, &artifact_sha256)?;
        let report = self.metrics.then(|| read_metrics(&report_path)).transpose();
        if !matches!(execution, Execution::Exited { code: 0 }) {
            let mut diagnostic = Diagnostic::new(
                "release_probe_failed",
                None,
                "the approved acceptance executable rejected the staged artifact",
            );
            diagnostic.release_probe_execution = Some(execution);
            diagnostic.release_probe_metrics = report.ok().flatten();
            return Err(vec![diagnostic]);
        }
        require_exact(candidate, &artifact_sha256)?;
        Ok(Receipt {
            probe_sha256: self.sha256.clone(),
            artifact_sha256,
            metrics: report?,
        })
    }
}

fn probe_argument(path: &Path) -> Outcome<String> {
    path.to_str().map(str::to_owned).ok_or_else(|| {
        failure(
            "release_probe_unavailable",
            None,
            "the staged probe argument needs to be a UTF-8 path",
        )
    })
}

fn read_metrics(path: &Path) -> Outcome<Metrics> {
    const LIMIT: u64 = 4096;
    let invalid = || {
        failure(
            "invalid_release_probe_metrics",
            None,
            "the approved probe needs 1 to 16 named finite numbers in a JSON file of at most 4 KiB",
        )
    };
    if !fs::symlink_metadata(path).is_ok_and(|item| item.is_file()) {
        return Err(invalid());
    }
    let mut bytes = Vec::new();
    fs::File::open(path)
        .and_then(|file| file.take(LIMIT + 1).read_to_end(&mut bytes))
        .map_err(|_| invalid())?;
    if bytes.len() as u64 > LIMIT {
        return Err(invalid());
    }
    let report: Metrics = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if !(1..=16).contains(&report.0.len())
        || !report
            .0
            .iter()
            .all(|(name, value)| valid_metric_name(name) && value.is_finite())
    {
        return Err(invalid());
    }
    Ok(report)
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
