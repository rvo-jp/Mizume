use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    error::Error,
    fs::{self, File},
    path::{Path, PathBuf},
    process::{Command, Output},
};

#[derive(Clone, Copy, Deserialize, Eq, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Role {
    Interactive,
    Archive,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Approval {
    revision: String,
    role: Role,
    maximum: u8,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    name: String,
    revision: String,
    role: Role,
    source_revision: String,
    evidence: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    source_revision: String,
    width: usize,
    old_maximum: u8,
    rows: Vec<Row>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row {
    id: usize,
    cost: u8,
    caption: String,
}

#[derive(Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Decision {
    OutOfScope,
    MissingEvidence,
    UnmatchedEvidence,
    Unverified { reason: String },
    DifferentOutput { expected: String, actual: String },
    Prepared { maximum: u8 },
}

#[derive(Serialize)]
struct Receipt<'a> {
    report: &'a str,
    report_revision: &'a str,
    source_revision: &'a str,
    approval_revision: &'a str,
    evidence: Option<&'a str>,
    outcome: Decision,
}

fn read_json<T: DeserializeOwned>(path: &Path) -> Result<T, Box<dyn Error>> {
    Ok(serde_json::from_reader(File::open(path)?)?)
}

fn read_number<T: std::str::FromStr>(path: &Path) -> Result<T, Box<dyn Error>>
where
    T::Err: Error + 'static,
{
    Ok(fs::read_to_string(path)?.trim().parse()?)
}

fn command(program: &mut Command) -> Result<Output, Box<dyn Error>> {
    let output = program.output()?;
    if !output.status.success() {
        return Err(format!("{program:?}: {}", String::from_utf8_lossy(&output.stderr)).into());
    }
    Ok(output)
}

fn prepare_report(
    snapshot: &Path,
    approval: &Approval,
    report: &Report,
    witnesses: &BTreeMap<String, Evidence>,
    output: &Path,
) -> Result<Decision, Box<dyn Error>> {
    if report.role != approval.role {
        return Ok(Decision::OutOfScope);
    }
    let Some(evidence) = report.evidence.as_ref().and_then(|id| witnesses.get(id)) else {
        return Ok(Decision::MissingEvidence);
    };
    let source = snapshot.join(&report.name);
    let width = read_number::<usize>(&source.join("width.rs"))?;
    let current_maximum = read_number::<u8>(&source.join("maximum.rs"))?;
    let maximum = current_maximum.min(approval.maximum);
    if evidence.source_revision != report.source_revision
        || evidence.width != width
        || maximum > evidence.old_maximum
    {
        return Ok(Decision::UnmatchedEvidence);
    }

    let expected: String = evidence
        .rows
        .iter()
        .filter(|row| row.cost <= maximum)
        .take(width)
        .map(|row| format!("{}\t{}\t{}\n", row.id, row.cost, row.caption))
        .collect();
    let candidate = tempfile::tempdir_in(output)?;
    for name in ["main.rs", "rows.rs", "width.rs"] {
        fs::copy(source.join(name), candidate.path().join(name))?;
    }
    fs::write(candidate.path().join("maximum.rs"), format!("{maximum}\n"))?;
    let executable = candidate.path().join("report");
    command(
        Command::new("rustc")
            .arg("--edition=2024")
            .arg(candidate.path().join("main.rs"))
            .arg("-o")
            .arg(&executable),
    )?;
    let actual =
        String::from_utf8(command(Command::new(executable).current_dir(candidate.path()))?.stdout)?;
    if actual != expected {
        return Ok(Decision::DifferentOutput { expected, actual });
    }

    let prepared = output.join(&report.name);
    fs::rename(candidate.path(), prepared)?;
    Ok(Decision::Prepared { maximum })
}

fn run(
    snapshot: PathBuf,
    approval: PathBuf,
    evidence: PathBuf,
    output: PathBuf,
) -> Result<(), Box<dyn Error>> {
    let snapshot = snapshot.canonicalize()?;
    let approval: Approval = read_json(&approval)?;
    let witnesses: BTreeMap<String, Evidence> = read_json(&evidence)?;
    let reports: Vec<Report> = read_json(&snapshot.join("reports.json"))?;
    let mut names = BTreeSet::new();
    for report in &reports {
        if report.name.is_empty()
            || !report
                .name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
            || !names.insert(&report.name)
        {
            return Err("expected unique report directory names".into());
        }
    }
    let output_name = output
        .file_name()
        .ok_or("expected an output directory name")?;
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."))
        .canonicalize()?;
    let output = parent.join(output_name);
    if parent.starts_with(&snapshot) {
        return Err("output must be outside the source snapshot".into());
    }
    if output.exists() {
        return Err("output directory already exists".into());
    }
    let stage = tempfile::tempdir_in(parent)?;
    let mut receipts = Vec::new();
    for report in &reports {
        receipts.push(Receipt {
            report: &report.name,
            report_revision: &report.revision,
            source_revision: &report.source_revision,
            approval_revision: &approval.revision,
            evidence: report.evidence.as_deref(),
            outcome: prepare_report(&snapshot, &approval, report, &witnesses, stage.path())
                .unwrap_or_else(|error| Decision::Unverified {
                    reason: error.to_string(),
                }),
        });
    }
    let bytes = serde_json::to_vec_pretty(&receipts)?;
    fs::write(stage.path().join("receipts.json"), bytes)?;
    fs::rename(stage.path(), &output)?;
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = env::args_os().skip(1).map(PathBuf::from);
    let (Some(snapshot), Some(approval), Some(evidence), Some(output), None) = (
        args.next(),
        args.next(),
        args.next(),
        args.next(),
        args.next(),
    ) else {
        return Err(
            "usage: prepare-report-policy SNAPSHOT APPROVAL.json EVIDENCE.json OUTPUT".into(),
        );
    };
    run(snapshot, approval, evidence, output)
}
