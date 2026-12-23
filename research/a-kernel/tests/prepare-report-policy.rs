use serde_json::{Value, json};
use std::{fs, path::Path, process::Command};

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

fn run_session(
    root: &Path,
    session: &str,
    reports: &[(Report<'_>, &str)],
    approval: &Path,
    evidence: &Path,
) {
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
        } else {
            assert!(!product.exists(), "{product:?}");
        }
    }
}

#[test]
fn standing_approval_survives_independent_later_report_and_data_revisions() {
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
    run_session(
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
    run_session(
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
    run_session(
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
}
