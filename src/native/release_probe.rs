//! Run a release host's existing acceptance executable against staged bytes.
mod events;
mod partitions;

pub(crate) use events::Mismatch as EventMismatch;
pub(crate) use partitions::Mismatch as PartitionMismatch;

use super::{file_digest, process};
use crate::{
    diagnostic::{Diagnostic, Execution},
    history,
    kernel::{Outcome, failure},
    library,
    model::{ArchivePin, Graph, Id, Node, deserialize_unique_keys},
    store::fingerprint,
};
use serde::{Deserialize, Serialize};
use serde_json::value::{RawValue, to_raw_value};
use sha2::{Digest, Sha256};
use std::{
    cell::RefCell,
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
    process::Stdio,
    sync::Arc,
};

const MAX_APPROVED_EVENT_BYTES: usize = 16 * 1024;
const MAX_GENERATED_JSON_BYTES: u64 = 32 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    executable: PathBuf,
    sha256: String,
    #[serde(default)]
    pub(crate) retain_preflight: bool,
    #[serde(default)]
    metrics: bool,
    #[serde(default)]
    c_exports_using: Option<ExportCoverage>,
    events: Option<events::Configuration>,
    case_generator: Option<CaseGenerator>,
    previous_case_generator: Option<CaseGenerator>,
    revision_generator: Option<CaseGenerator>,
    #[serde(default)]
    export_event_contract: bool,
    partitions_from: Option<String>,
    #[serde(skip)]
    generated_events: RefCell<Option<GeneratedEvents>>,
}

struct GeneratedEvents {
    baseline_commit: Option<String>,
    contract: Arc<events::Contract>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CaseGenerator {
    executable: PathBuf,
    sha256: String,
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct ExportCoverage {
    #[serde(skip_serializing_if = "Option::is_none")]
    resource: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    import: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    module: Option<Id>,
    abi_from: Id,
}

impl ExportCoverage {
    fn anchor(&self) -> Option<Id> {
        match (self.resource, self.import, self.module) {
            (Some(id), None, None) | (None, Some(id), None) if id != Id(0) => Some(id),
            _ => None,
        }
    }

    fn valid(&self) -> bool {
        self.anchor().is_some()
            || matches!((self.resource, self.import, self.module), (None, None, Some(id)) if id != Id(0))
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ApprovedEvents {
    #[serde(skip_serializing_if = "Option::is_none")]
    c_exports_using: Option<ExportCoverage>,
    events: events::Contract,
    #[serde(skip_serializing_if = "Option::is_none")]
    graph_sha256: Option<String>,
}

#[derive(Default)]
pub(crate) struct Prepared {
    exports: Option<Vec<String>>,
    events: Option<Arc<events::Contract>>,
    event_contract: Option<Box<RawValue>>,
    inherited_views: BTreeMap<String, String>,
    revised_views: Vec<String>,
    partitions: Option<partitions::Approved>,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    event_contract: Option<Box<RawValue>>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    inherited_event_views: BTreeMap<String, String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    revised_event_views: Vec<String>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    revised_event_states: BTreeMap<String, Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    generated_revised_states_count: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    partitions: Option<partitions::Receipt>,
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

    pub(crate) fn checks_observations(&self) -> bool {
        self.events.is_some() || self.partitions_from.is_some()
    }

    pub(crate) fn valid(&self) -> bool {
        self.executable.is_absolute()
            && valid_digest(&self.sha256)
            && self.case_generators().all(|generator| {
                generator.executable.is_absolute() && valid_digest(&generator.sha256)
            })
    }

    pub(crate) fn valid_events(&self) -> bool {
        self.events.as_ref().map_or(
            !self.export_event_contract
                && self.case_generator.is_none()
                && self.previous_case_generator.is_none()
                && self.revision_generator.is_none(),
            events::Configuration::valid,
        )
    }

    pub(crate) fn exports_event_contract(&self) -> bool {
        self.export_event_contract
    }

    pub(crate) fn uses_export_coverage(&self) -> bool {
        self.c_exports_using.is_some()
    }

    pub(crate) fn valid_coverage(&self) -> bool {
        self.c_exports_using
            .as_ref()
            .is_none_or(ExportCoverage::valid)
            && self.events.as_ref().is_none_or(|events| {
                !events.follows_exports_inline() || self.c_exports_using.is_some()
            })
    }

    pub(crate) fn preserves_events(&self) -> bool {
        self.events
            .as_ref()
            .is_some_and(|events| events.baseline().is_some())
    }

    pub(crate) fn valid_partitions(&self, has_baseline: bool) -> bool {
        self.partitions_from
            .as_deref()
            .is_none_or(|file| has_baseline && history::valid_snapshot_json_name(file))
    }

    pub(crate) fn prepare(
        &self,
        directory: &Path,
        candidate: &Graph,
        baseline: Option<(&str, &Graph)>,
    ) -> Outcome<Prepared> {
        let events = self.events.as_ref();
        let graph = baseline.map(|(_, graph)| graph);
        let approved = events
            .and_then(events::Configuration::baseline)
            .map(|approval| {
                let (commit, graph) = baseline.ok_or_else(|| {
                    failure(
                        "invalid_release_probe_baseline",
                        None,
                        "select an approved event baseline",
                    )
                })?;
                self.approved_events(directory, commit, &approval.file, graph)
            })
            .transpose()?;
        let prior = approved.as_ref().map(|approval| &approval.events);
        let events = events
            .map(|configuration| configuration.resolve(prior))
            .transpose()?;
        let retained = prior.filter(|prior| prior.follow_exports());
        let explicit_detached = events.as_ref().filter(|events| events.follow_exports());
        let exports = self.covered_exports(candidate, graph, retained, explicit_detached)?;
        let partitions = self
            .partitions_from
            .as_deref()
            .map(|file| {
                let (commit, _) = baseline.ok_or_else(|| {
                    failure(
                        "invalid_release_probe_partition_contract",
                        None,
                        "select an approved Git baseline for the partition contract",
                    )
                })?;
                partitions::Approved::load(directory, commit, file)
            })
            .transpose()?;
        let mut prepared = Prepared {
            exports,
            partitions,
            ..Prepared::default()
        };
        let Some(events) = events else {
            return Ok(prepared);
        };
        if let Some(symbols) = prepared
            .exports
            .as_deref()
            .filter(|_| events.follow_exports())
        {
            prepared.inherited_views = events.inherit(candidate, symbols)?;
        }
        if let Some(prior) = prior {
            let old_inherited = if let Some(retained) = retained {
                let graph = graph.expect("release policy selected an event baseline");
                let symbols = self
                    .covered_exports(graph, Some(graph), Some(retained), None)?
                    .expect("the validated baseline follows C exports");
                retained.inherit(graph, &symbols)?
            } else {
                BTreeMap::new()
            };
            prepared.revised_views =
                events.preserve(prior, &old_inherited, &prepared.inherited_views)?;
        }
        // Serialize the approved source before expanding its cases for this run.
        if self.export_event_contract {
            prepared.event_contract = Some(self.event_contract(candidate, &events)?);
        }
        prepared.events =
            Some(self.materialize_events(events, prior, baseline.map(|(commit, _)| commit))?);
        Ok(prepared)
    }

    fn materialize_events(
        &self,
        mut events: events::Contract,
        prior: Option<&events::Contract>,
        baseline_commit: Option<&str>,
    ) -> Outcome<Arc<events::Contract>> {
        // A release policy is loaded for one request. Its alternatives share
        // generated data, while coverage and retention are checked for each graph.
        if let Some(cached) = self.generated_events.borrow().as_ref()
            && cached.baseline_commit.as_deref() == baseline_commit
        {
            for generator in self.case_generators() {
                generator.require_approved(&generator.executable)?;
            }
            return Ok(Arc::clone(&cached.contract));
        }
        let previous_digest = prior
            .and_then(events::Contract::generated_cases_sha256)
            .filter(|old| Some(*old) != events.generated_cases_sha256());
        let previous_cases = match (&self.previous_case_generator, previous_digest) {
            (Some(generator), Some(expected)) => Some(generator.generate(expected, None)?),
            (None, None) => None,
            _ => {
                return Err(failure(
                    "invalid_release_probe_case_generator",
                    None,
                    "select a previous generator exactly when replacing an approved generated source",
                ));
            }
        };
        let revisions = match (
            &self.revision_generator,
            events.generated_revision_sha256(),
            previous_cases.as_deref(),
        ) {
            (Some(generator), Some(expected), Some(previous)) => {
                Some(generator.generate(expected, Some(previous))?)
            }
            (None, None, _) => None,
            _ => {
                return Err(failure(
                    "invalid_release_probe_case_generator",
                    None,
                    "select a revision generator and approval SHA-256 when deriving changes from the previous cases",
                ));
            }
        };
        match (&self.case_generator, events.generated_cases_sha256()) {
            (Some(generator), Some(expected)) => {
                let bytes = generator.generate(expected, None)?;
                events.add_generated_cases(
                    &bytes,
                    prior.zip(previous_cases.as_deref()),
                    revisions.as_deref(),
                )?;
            }
            (None, None) => {}
            _ => {
                return Err(failure(
                    "invalid_release_probe_case_generator",
                    None,
                    "select both an approved generator executable and a generated cases SHA-256",
                ));
            }
        }
        let events = Arc::new(events);
        if events.generated_cases_sha256().is_some() {
            *self.generated_events.borrow_mut() = Some(GeneratedEvents {
                baseline_commit: baseline_commit.map(str::to_owned),
                contract: Arc::clone(&events),
            });
        }
        Ok(events)
    }

    fn case_generators(&self) -> impl Iterator<Item = &CaseGenerator> {
        self.case_generator
            .iter()
            .chain(&self.previous_case_generator)
            .chain(&self.revision_generator)
    }

    fn approved_events(
        &self,
        directory: &Path,
        commit: &str,
        name: &str,
        graph: &Graph,
    ) -> Outcome<ApprovedEvents> {
        const CODE: &str = "invalid_release_probe_baseline";
        let invalid = |message| failure(CODE, None, message);
        let bytes = history::tracked_file(directory, commit, name, MAX_APPROVED_EVENT_BYTES, CODE)?;
        let approved: ApprovedEvents = serde_json::from_slice(&bytes)
            .map_err(|_| invalid("read the approved event contract"))?;
        if !approved.events.valid()
            || (approved.events.follow_exports() && approved.c_exports_using.is_none())
        {
            return Err(invalid(
                "the approved event contract has invalid cases or views",
            ));
        }
        if approved.c_exports_using != self.c_exports_using {
            return Err(invalid("retain the approved export coverage selection"));
        }
        if let Some(expected) = &approved.graph_sha256 {
            let actual = fingerprint(graph)
                .map_err(|_| invalid("could not fingerprint the approved graph"))?;
            if actual != *expected {
                return Err(invalid("the event contract belongs to a different graph"));
            }
        }
        Ok(approved)
    }

    fn event_contract(
        &self,
        candidate: &Graph,
        events: &events::Contract,
    ) -> Outcome<Box<RawValue>> {
        let invalid = |message| failure("invalid_release_event_contract_export", None, message);
        let graph_sha256 = fingerprint(candidate)
            .map_err(|_| invalid("could not fingerprint the release graph"))?;
        let snapshot = to_raw_value(&ApprovedEvents {
            c_exports_using: self.c_exports_using.clone(),
            events: events.clone(),
            graph_sha256: Some(graph_sha256),
        })
        .map_err(|_| invalid("could not serialize the verified event contract"))?;
        if snapshot.get().len() > MAX_APPROVED_EVENT_BYTES {
            return Err(invalid(
                "the event contract exceeds the 16 KiB approval limit",
            ));
        }
        Ok(snapshot)
    }

    fn covered_exports(
        &self,
        candidate: &Graph,
        baseline: Option<&Graph>,
        retained: Option<&events::Contract>,
        explicit_detached: Option<&events::Contract>,
    ) -> Outcome<Option<Vec<String>>> {
        let Some(rule) = &self.c_exports_using else {
            return Ok(None);
        };
        let Some(baseline) = baseline else {
            return Err(coverage_error(rule.abi_from, "select an approved baseline"));
        };
        let (baseline_users, current_users) = if let Some(module) = rule.module {
            (
                module_exports(baseline, module)?,
                module_exports(candidate, module)?,
            )
        } else {
            let anchor = rule
                .anchor()
                .expect("release policy validated the coverage anchor");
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
            (
                dependent_nodes(baseline, anchor),
                dependent_nodes(candidate, anchor),
            )
        };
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

        if !baseline_users.contains(&rule.abi_from) {
            return Err(coverage_error(
                rule.abi_from,
                "the approved ABI must belong to a C export in the selected coverage",
            ));
        }
        let mut needed: BTreeSet<_> = library::exports(baseline)
            .filter(|(id, _, _, _)| baseline_users.contains(id))
            .map(|(_, symbol, _, _)| symbol)
            .collect();
        if let Some(retained) = retained {
            needed.extend(retained.explicit_views());
        }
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
                if !current_users.contains(&id)
                    && explicit_detached.is_some_and(|events| !events.has_explicit_view(symbol))
                {
                    return Err(failure(
                        "missing_release_probe_view",
                        id,
                        format!(
                            "approve an explicit event view for {symbol}; it is outside the current coverage selection"
                        ),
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
        Ok(Some(symbols))
    }

    pub(super) fn check(&self, candidate: &Path, prepared: Prepared) -> Outcome<Receipt> {
        let Prepared {
            exports,
            events,
            event_contract,
            inherited_views,
            revised_views,
            partitions,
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
        let revised_event_states = events
            .as_ref()
            .map_or_else(BTreeMap::new, |events| events.revised_states());
        let generated_revised_states_count = events
            .as_ref()
            .and_then(|events| events.generated_revised_states_count());
        let events_path = work.path().join("events.json");
        if events.is_some() {
            arguments.push(probe_argument(&events_path)?);
        }
        let partitions_path = work.path().join("partitions.json");
        if partitions.is_some() {
            arguments.push(probe_argument(&partitions_path)?);
        }
        let inputs = events
            .as_ref()
            .and_then(|events| events.input_manifest())
            .map(|inputs| -> Outcome<_> {
                let path = work.path().join("event-inputs.json");
                let bytes = serde_json::to_vec(&inputs)
                    .map_err(io::Error::other)
                    .map_err(probe_io)?;
                fs::write(&path, &bytes).map_err(probe_io)?;
                arguments.push(probe_argument(&path)?);
                Ok((path, bytes))
            })
            .transpose()?;
        let execution = process::execute_native(&probe, arguments, work.path(), Stdio::null())
            .map_err(probe_io)?;
        if let Some((path, expected)) = inputs
            && read_report(&path, expected.len() as u64).as_deref() != Some(expected.as_slice())
        {
            return Err(failure(
                "release_probe_inputs_changed",
                None,
                "the approved probe inputs changed during the check",
            ));
        }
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
        let metrics = report?;
        let event_result = events
            .map(|events| events.check(&events_path, &inherited_views))
            .transpose();
        let partition_result = partitions
            .map(|contract| contract.check(&partitions_path))
            .transpose();
        require_exact(candidate, &artifact_sha256)?;
        let (checked_event_cases, partitions) = match (event_result, partition_result) {
            (Ok(events), Ok(partitions)) => (events, partitions),
            (events, partitions) => {
                let mut failures = events.err().unwrap_or_default();
                failures.extend(partitions.err().into_iter().flatten());
                if failures.iter().all(Diagnostic::failed_release_observation)
                    && let Some(first) = failures.first_mut()
                {
                    first.release_probe_metrics = metrics;
                }
                return Err(failures);
            }
        };
        Ok(Receipt {
            probe_sha256: self.sha256.clone(),
            artifact_sha256,
            metrics,
            checked_c_exports: exports,
            checked_event_cases,
            event_contract,
            inherited_event_views: inherited_views,
            revised_event_views: revised_views,
            revised_event_states,
            generated_revised_states_count,
            partitions,
        })
    }
}

impl CaseGenerator {
    fn require_approved(&self, executable: &Path) -> Outcome<()> {
        if !fs::metadata(executable).is_ok_and(|metadata| metadata.is_file()) {
            return Err(failure(
                "invalid_release_probe_case_generator",
                None,
                "select a regular approved case generator executable",
            ));
        }
        if file_digest(executable)? != self.sha256 {
            return Err(failure(
                "invalid_release_probe_case_generator",
                None,
                "the case generator differs from its approved SHA-256",
            ));
        }
        Ok(())
    }

    fn generate(&self, expected: &str, previous: Option<&[u8]>) -> Outcome<Vec<u8>> {
        let invalid = |message| failure("invalid_release_probe_case_generator", None, message);
        if !fs::metadata(&self.executable).is_ok_and(|metadata| metadata.is_file()) {
            return Err(invalid(
                "select a regular approved case generator executable",
            ));
        }
        let work = tempfile::tempdir().map_err(probe_io)?;
        let program = work.path().join("case-generator");
        fs::copy(&self.executable, &program).map_err(probe_io)?;
        self.require_approved(&program)?;
        let output = work.path().join("cases.json");
        let mut arguments = vec![probe_argument(&output)?];
        if let Some(bytes) = previous {
            let input = work.path().join("previous-cases.json");
            fs::write(&input, bytes).map_err(probe_io)?;
            arguments.push(probe_argument(&input)?);
        }
        let executed = process::execute_native(&program, arguments, work.path(), Stdio::null())
            .map_err(probe_io)?;
        if !matches!(executed, Execution::Exited { code: 0 }) {
            return Err(invalid("the approved case generator did not complete"));
        }
        let bytes = read_report(&output, MAX_GENERATED_JSON_BYTES)
            .ok_or_else(|| invalid("generate a regular JSON file of at most 32 MiB"))?;
        if format!("{:x}", Sha256::digest(&bytes)) != expected {
            return Err(failure(
                "release_probe_generated_cases_changed",
                None,
                "the generated JSON differs from the approved SHA-256",
            ));
        }
        Ok(bytes)
    }
}

fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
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

fn module_exports(graph: &Graph, module: Id) -> Outcome<BTreeSet<Id>> {
    let Some(Node::Module { functions, .. }) = graph.nodes.get(&module) else {
        return Err(coverage_error(module, "retain the selected module"));
    };
    let functions: BTreeSet<_> = functions.iter().copied().collect();
    Ok(library::exports(graph)
        .filter(|(_, _, function, _)| functions.contains(function))
        .map(|(id, _, _, _)| id)
        .collect())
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
