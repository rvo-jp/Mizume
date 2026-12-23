use rust_row_limit_pilot::revalidation::{Action, Record, Run};
use serde_json::{Value, json};
use std::{convert::Infallible, fs, path::Path, process::Command};

const ORIGINAL: &str = r#"
const MAXIMUM: u8 = include!("maximum.rs");
const WIDTH: usize = include!("width.rs");
const ROWS: &[(usize, u8, &str)] = include!("rows.rs");

fn main() {
    for &(id, cost, caption) in ROWS.iter().filter(|row| row.1 <= MAXIMUM).take(WIDTH) {
        println!("{id}\t{cost}\t{caption}");
    }
}
"#;

const REFACTORED: &str = r#"
const MAXIMUM: u8 = include!("maximum.rs");
const WIDTH: usize = include!("width.rs");
const ROWS: &[(usize, u8, &str)] = include!("rows.rs");

fn main() {
    let available = ROWS.iter().filter(|row| row.1 <= MAXIMUM);
    for row in available.take(WIDTH) {
        println!("{}\t{}\t{}", row.0, row.1, row.2);
    }
}
"#;

type Row = (usize, u8, &'static str);
const OLD_INPUT: &[Row] = &[
    (0, 5, "five"),
    (1, 2, "two"),
    (2, 3, "three"),
    (3, 3, "later"),
];
const NEW_INPUT: &[Row] = &[
    (0, 5, "five"),
    (1, 2, "two"),
    (2, 4, "four"),
    (3, 4, "later"),
];

#[derive(Clone, Copy)]
struct Report<'a> {
    name: &'static str,
    revision: &'static str,
    role: &'static str,
    source_revision: &'static str,
    evidence: Option<&'static str>,
    code: &'a str,
    input: &'static [Row],
    width: usize,
    maximum: u8,
}

const DAILY: Report<'static> = Report {
    name: "daily",
    revision: "daily-1",
    role: "interactive",
    source_revision: "warehouse-01",
    evidence: Some("warehouse-page-1"),
    code: ORIGINAL,
    input: OLD_INPUT,
    width: 2,
    maximum: 5,
};

fn write_json(path: &Path, value: Value) {
    fs::write(path, serde_json::to_vec_pretty(&value).unwrap()).unwrap();
}

fn evidence(source_revision: &str, rows: &[Row]) -> Value {
    json!({
        "source_revision": source_revision,
        "width": 2,
        "old_maximum": 5,
        "rows": rows.iter().map(|(id, cost, caption)| {
            json!({ "id": id, "cost": cost, "caption": caption })
        }).collect::<Vec<_>>()
    })
}

struct Outputs {
    maximum: u8,
    expected: String,
    actual: Vec<u8>,
}

fn run_session(
    root: &Path,
    session: &str,
    reports: &[(Report<'_>, &str)],
    approval: &Path,
    evidence: &Path,
) -> Vec<Option<Outputs>> {
    let snapshot = root.join(session);
    fs::create_dir(&snapshot).unwrap();
    let mut catalog = Vec::new();
    for (report, _) in reports {
        let path = snapshot.join(report.name);
        fs::create_dir(&path).unwrap();
        fs::write(path.join("main.rs"), report.code).unwrap();
        fs::write(path.join("rows.rs"), format!("&{:?}", report.input)).unwrap();
        fs::write(path.join("maximum.rs"), report.maximum.to_string()).unwrap();
        fs::write(path.join("width.rs"), report.width.to_string()).unwrap();
        catalog.push(json!({
            "name": report.name,
            "revision": report.revision,
            "role": report.role,
            "source_revision": report.source_revision,
            "evidence": report.evidence,
        }));
    }
    write_json(&snapshot.join("reports.json"), json!(catalog));

    let output = root.join(format!("{session}-prepared"));
    let result = Command::new(env!("CARGO_BIN_EXE_prepare-report-policy"))
        .arg(&snapshot)
        .arg(approval)
        .arg(evidence)
        .arg(&output)
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let receipts: Vec<Value> =
        serde_json::from_slice(&fs::read(output.join("receipts.json")).unwrap()).unwrap();
    assert_eq!(receipts.len(), reports.len());

    let mut observed = Vec::new();
    for ((report, expected), receipt) in reports.iter().zip(receipts) {
        let product = output.join(report.name);
        assert_eq!(receipt["report"], report.name);
        assert_eq!(receipt["report_revision"], report.revision);
        assert_eq!(receipt["approval_revision"], "approved-17");
        assert_eq!(receipt["evidence"], json!(report.evidence));
        assert_eq!(receipt["outcome"]["status"], *expected, "{receipt}");
        let original_maximum =
            fs::read_to_string(snapshot.join(report.name).join("maximum.rs")).unwrap();
        assert_eq!(original_maximum, report.maximum.to_string());
        if *expected == "prepared" {
            let maximum = report.maximum.min(3);
            assert_eq!(
                fs::read_to_string(product.join("maximum.rs"))
                    .unwrap()
                    .trim(),
                maximum.to_string()
            );
            let reference: String = report
                .input
                .iter()
                .filter(|row| row.1 <= maximum)
                .take(report.width)
                .map(|(id, cost, caption)| format!("{id}\t{cost}\t{caption}\n"))
                .collect();
            let executable = Command::new(product.join("report"))
                .current_dir(product)
                .output()
                .unwrap();
            assert!(executable.status.success(), "{executable:?}");
            assert_eq!(executable.stdout, reference.as_bytes());
            observed.push(Some(Outputs {
                maximum,
                expected: reference,
                actual: executable.stdout,
            }));
        } else {
            assert!(!product.exists(), "{product:?}");
            observed.push((*expected == "different_output").then(|| {
                Outputs {
                    maximum: report.maximum.min(3),
                    expected: receipt["outcome"]["expected"].as_str().unwrap().into(),
                    actual: receipt["outcome"]["actual"]
                        .as_str()
                        .unwrap()
                        .as_bytes()
                        .to_vec(),
                }
            }));
        }
    }
    observed
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
enum Fact {
    ReportRole,
    ReportMaximum,
    ActiveApproval,
    PreparedMaximum,
    ExpectedOutput,
    ActualOutput,
    ApprovalFits,
    Matches,
}

struct Review {
    record: Record<Fact, Value>,
    scope: Action<Fact>,
    output: Action<Fact>,
    ready: Option<bool>,
}

fn review_report(
    report: Report<'_>,
    observed: Option<&Outputs>,
    approval: &[u8],
    previous: Option<&Record<Fact, Value>>,
) -> Review {
    let mut run = Run::new(previous);
    run.observe(Fact::ReportRole, json!(report.role));
    run.observe(Fact::ReportMaximum, json!(report.maximum));
    run.observe(
        Fact::ActiveApproval,
        serde_json::from_slice(approval).unwrap(),
    );
    if let Some(observed) = observed {
        run.observe(Fact::PreparedMaximum, json!(observed.maximum));
        run.observe(Fact::ExpectedOutput, json!(observed.expected.as_bytes()));
        run.observe(Fact::ActualOutput, json!(observed.actual));
    }

    let scope = run
        .check(
            Fact::ApprovalFits,
            1,
            &[
                Fact::ReportRole,
                Fact::ReportMaximum,
                Fact::ActiveApproval,
                Fact::PreparedMaximum,
            ],
            |inputs| {
                let approval = &inputs[&Fact::ActiveApproval];
                let maximum = inputs[&Fact::ReportMaximum]
                    .as_u64()
                    .unwrap()
                    .min(approval["maximum"].as_u64().unwrap());
                let fits = approval["role"] == inputs[&Fact::ReportRole]
                    && inputs[&Fact::PreparedMaximum].as_u64() == Some(maximum);
                Ok::<_, Infallible>(json!(fits))
            },
        )
        .unwrap();
    let output = run
        .check(
            Fact::Matches,
            1,
            &[Fact::ExpectedOutput, Fact::ActualOutput],
            |inputs| {
                Ok::<_, Infallible>(json!(
                    inputs[&Fact::ExpectedOutput] == inputs[&Fact::ActualOutput]
                ))
            },
        )
        .unwrap();
    let ready = match run.get(Fact::ApprovalFits).and_then(Value::as_bool) {
        Some(true) => run.get(Fact::Matches).and_then(Value::as_bool),
        Some(false) => Some(false),
        None => None,
    };
    Review {
        record: run.finish(),
        scope,
        output,
        ready,
    }
}

#[test]
fn standing_approval_survives_independent_later_report_and_data_revisions() {
    use Action::{Rechecked, Reused};

    let scratch = tempfile::tempdir().unwrap();
    let root = scratch.path();
    let approval = root.join("approval.json");
    write_json(
        &approval,
        json!({"revision": "approved-17", "role": "interactive", "maximum": 3}),
    );
    let approved_bytes = fs::read(&approval).unwrap();
    let witnesses = root.join("evidence.json");
    let old_proof = evidence("warehouse-01", &OLD_INPUT[..3]);
    write_json(&witnesses, json!({ "warehouse-page-1": old_proof }));

    let nightly = Report {
        name: "nightly",
        role: "archive",
        ..DAILY
    };
    let first = run_session(
        root,
        "first",
        &[(DAILY, "prepared"), (nightly, "out_of_scope")],
        &approval,
        &witnesses,
    );

    let next_daily = Report {
        revision: "daily-2",
        code: REFACTORED,
        ..DAILY
    };
    let kiosk = Report {
        name: "kiosk",
        revision: "kiosk-1",
        ..DAILY
    };
    let legacy = Report {
        name: "legacy",
        evidence: None,
        ..DAILY
    };
    let refresh = Report {
        name: "refresh",
        revision: "refresh-2",
        source_revision: "warehouse-02",
        input: NEW_INPUT,
        ..DAILY
    };
    let wider = Report {
        name: "wider",
        width: 3,
        ..DAILY
    };
    let drifted = ORIGINAL.replace("{caption}", "{caption} (new)");
    let drift = Report {
        name: "drift",
        code: &drifted,
        ..DAILY
    };
    let broken = Report {
        name: "broken",
        code: r#"compile_error!("fixture cannot compile");"#,
        ..DAILY
    };
    let second = run_session(
        root,
        "second",
        &[
            (next_daily, "prepared"),
            (kiosk, "prepared"),
            (legacy, "missing_evidence"),
            (refresh, "unmatched_evidence"),
            (wider, "unmatched_evidence"),
            (drift, "different_output"),
            (broken, "unverified"),
        ],
        &approval,
        &witnesses,
    );

    let new_proof = evidence("warehouse-02", &NEW_INPUT[..3]);
    write_json(
        &witnesses,
        json!({ "warehouse-page-1": old_proof, "warehouse-page-2": new_proof }),
    );
    let refreshed = Report {
        evidence: Some("warehouse-page-2"),
        ..refresh
    };
    let moved_daily = Report {
        role: "archive",
        ..next_daily
    };
    let stricter_kiosk = Report {
        maximum: 2,
        revision: "kiosk-2",
        ..kiosk
    };
    let third = run_session(
        root,
        "third",
        &[
            (refreshed, "prepared"),
            (moved_daily, "out_of_scope"),
            (stricter_kiosk, "prepared"),
        ],
        &approval,
        &witnesses,
    );
    assert_eq!(fs::read(&approval).unwrap(), approved_bytes);

    let old = review_report(DAILY, first[0].as_ref(), &approved_bytes, None);
    assert_eq!(
        (old.scope, old.output, old.ready),
        (Rechecked, Rechecked, Some(true))
    );

    let refactored = review_report(
        next_daily,
        second[0].as_ref(),
        &approved_bytes,
        Some(&old.record),
    );
    assert_eq!(
        (refactored.scope, refactored.output, refactored.ready),
        (Reused, Reused, Some(true))
    );

    let without_wider_proof = review_report(
        wider,
        second[4].as_ref(),
        &approved_bytes,
        Some(&refactored.record),
    );
    assert_eq!(
        without_wider_proof.scope,
        Action::Missing(vec![Fact::PreparedMaximum])
    );
    assert_eq!(
        without_wider_proof.output,
        Action::Missing(vec![Fact::ExpectedOutput, Fact::ActualOutput])
    );
    assert_eq!(without_wider_proof.ready, None);

    let narrower = br#"{"revision":"approved-18","role":"interactive","maximum":2}"#;
    let cases = [
        (
            refreshed,
            &third[0],
            approved_bytes.as_slice(),
            (Reused, Rechecked, Some(true)),
        ),
        (
            drift,
            &second[5],
            &approved_bytes,
            (Reused, Rechecked, Some(false)),
        ),
        (
            moved_daily,
            &second[0],
            &approved_bytes,
            (Rechecked, Reused, Some(false)),
        ),
        (
            next_daily,
            &second[0],
            narrower,
            (Rechecked, Reused, Some(false)),
        ),
    ];
    for (report, observed, approval, expected) in cases {
        let review = review_report(
            report,
            observed.as_ref(),
            approval,
            Some(&refactored.record),
        );
        assert_eq!(
            (review.scope, review.output, review.ready),
            expected,
            "{}",
            report.name
        );
    }
}
