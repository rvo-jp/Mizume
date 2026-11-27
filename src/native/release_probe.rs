//! Run a release host's existing acceptance executable against staged bytes.
mod events;

pub(crate) use events::Mismatch as EventMismatch;

use super::{file_digest, process};
use crate::{
    diagnostic::{Diagnostic, Execution},
    kernel::{Outcome, failure},
    library,
    model::{ArchivePin, Graph, Id, Node, deserialize_unique_keys},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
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
    #[serde(default)]
    c_exports_using: Option<ExportCoverage>,
    events: Option<events::Contract>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ExportCoverage {
    resource: Option<Id>,
    import: Option<Id>,
    abi_from: Id,
}

impl ExportCoverage {
    fn anchor(&self) -> Option<Id> {
        match (self.resource, self.import) {
            (Some(id), None) | (None, Some(id)) if id != Id(0) => Some(id),
            _ => None,
        }
    }
}

#[derive(Default)]
pub(crate) struct Prepared {
    exports: Option<Vec<String>>,
    inherited_views: BTreeMap<String, String>,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    checked_c_exports: Option<Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    checked_event_cases: Option<usize>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    inherited_event_views: BTreeMap<String, String>,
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

    pub(crate) fn valid_events(&self) -> bool {
        self.events.as_ref().is_none_or(events::Contract::valid)
    }

    pub(crate) fn uses_export_coverage(&self) -> bool {
        self.c_exports_using.is_some()
    }

    pub(crate) fn valid_coverage(&self) -> bool {
        self.c_exports_using
            .as_ref()
            .is_none_or(|rule| rule.anchor().is_some())
            && self
                .events
                .as_ref()
                .is_none_or(|events| !events.follow_exports() || self.c_exports_using.is_some())
    }

    pub(crate) fn prepare(&self, candidate: &Graph, baseline: Option<&Graph>) -> Outcome<Prepared> {
        let Some(rule) = &self.c_exports_using else {
            return Ok(Prepared::default());
        };
        let anchor = rule
            .anchor()
            .expect("release policy validated the coverage anchor");
        let Some(baseline) = baseline else {
            return Err(coverage_error(anchor, "select an approved baseline"));
        };
        if rule.resource.is_some() {
            let approved = baseline.nodes.get(&anchor).and_then(resource_identity);
            if approved.is_none()
                || candidate.nodes.get(&anchor).and_then(resource_identity) != approved
            {
                return Err(coverage_error(
                    anchor,
                    "retain the approved C resource tag, acquisition, release, and archive binding",
                ));
            }
        } else {
            let approved = baseline.nodes.get(&anchor);
            if !matches!(approved, Some(Node::CImport { .. }))
                || candidate.nodes.get(&anchor) != approved
            {
                return Err(coverage_error(
                    anchor,
                    "retain the approved C import declaration",
                ));
            }
        }
        let Some((_, _, approved_abi)) = baseline
            .nodes
            .get(&rule.abi_from)
            .and_then(library::c_export)
        else {
            return Err(coverage_error(
                rule.abi_from,
                "select a C export in the approved baseline",
            ));
        };

        let baseline_users = dependent_nodes(baseline, anchor);
        if !baseline_users.contains(&rule.abi_from) {
            return Err(coverage_error(
                rule.abi_from,
                "the approved ABI must belong to an export using the coverage anchor",
            ));
        }
        let mut needed: BTreeSet<_> = library::exports(baseline)
            .filter(|(id, _, _, _)| baseline_users.contains(id))
            .map(|(_, symbol, _, _)| symbol)
            .collect();
        let current_users = dependent_nodes(candidate, anchor);
        let mut symbols = Vec::new();
        for (id, symbol, _, abi) in library::exports(candidate) {
            let inherited = needed.remove(symbol);
            if inherited || current_users.contains(&id) {
                if !library::valid_symbol(symbol)
                    || approved_abi.returns() != abi.returns()
                    || approved_abi.abi_parameters().ne(abi.abi_parameters())
                    || !approved_abi.same_public_layout(abi)
                {
                    return Err(coverage_error(
                        id,
                        format!("the probe's approved C ABI does not match {symbol}"),
                    ));
                }
                symbols.push(symbol.to_owned());
            }
        }
        if let Some(symbol) = needed.first() {
            return Err(coverage_error(
                rule.abi_from,
                format!("retain the covered baseline C export {symbol}"),
            ));
        }
        symbols.sort_unstable();
        let inherited_views = match &self.events {
            Some(events) if events.follow_exports() => events.inherit(candidate, &symbols)?,
            _ => BTreeMap::new(),
        };
        Ok(Prepared {
            exports: Some(symbols),
            inherited_views,
        })
    }

    pub(super) fn check(&self, candidate: &Path, prepared: Prepared) -> Outcome<Receipt> {
        let Prepared {
            exports,
            inherited_views,
        } = prepared;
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
        if let Some(symbols) = &exports {
            let manifest = work.path().join("c-exports.txt");
            fs::write(&manifest, symbols.join("\n") + "\n").map_err(probe_io)?;
            arguments.push(probe_argument(&manifest)?);
        }
        let events_path = work.path().join("events.json");
        if self.events.is_some() {
            arguments.push(probe_argument(&events_path)?);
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
        let checked_event_cases = self
            .events
            .as_ref()
            .map(|events| events.check(&events_path, &inherited_views))
            .transpose()?;
        require_exact(candidate, &artifact_sha256)?;
        Ok(Receipt {
            probe_sha256: self.sha256.clone(),
            artifact_sha256,
            metrics: report?,
            checked_c_exports: exports,
            checked_event_cases,
            inherited_event_views: inherited_views,
        })
    }
}

fn resource_identity(node: &Node) -> Option<(&str, &str, &str, Option<&ArchivePin>)> {
    match node {
        Node::CResource {
            c_tag,
            acquire,
            release,
            archive,
            ..
        } => Some((c_tag, acquire, release, archive.as_ref())),
        _ => None,
    }
}

fn dependent_nodes(graph: &Graph, anchor: Id) -> BTreeSet<Id> {
    let mut users: BTreeMap<Id, Vec<Id>> = BTreeMap::new();
    for (&id, node) in &graph.nodes {
        node.dependencies(|reference| users.entry(reference).or_default().push(id));
    }
    let mut found = BTreeSet::from([anchor]);
    let mut pending = vec![anchor];
    while let Some(dependency) = pending.pop() {
        for &user in users.get(&dependency).into_iter().flatten() {
            if found.insert(user) {
                pending.push(user);
            }
        }
    }
    found
}

fn coverage_error(id: Id, message: impl Into<String>) -> crate::kernel::Failure {
    failure("invalid_release_probe_coverage", id, message)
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
    let bytes = read_report(path, LIMIT).ok_or_else(invalid)?;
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

fn read_report(path: &Path, limit: u64) -> Option<Vec<u8>> {
    if !fs::symlink_metadata(path).is_ok_and(|item| item.is_file()) {
        return None;
    }
    let mut bytes = Vec::new();
    fs::File::open(path)
        .ok()?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() as u64 <= limit).then_some(bytes)
}
