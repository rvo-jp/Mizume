mod search;

use search::{Observation, Observations, ProbeError, Rollout, Schedule, Subject};
use std::{env, fs::File, io::Write, path::Path, process::Command};

include!("channels.rs");

const ROLES: [&str; 4] = ["schedule", "manual", "archive", "preview"];
const SCHEDULE: &[&str] = &["schedule-old", "schedule-new"];
const MANUAL: &[&str] = &["manual-old", "manual-new"];
const ARCHIVE: &[&str] = &["archive-old", "archive-bridge", "archive-new"];
const ORIGINAL: &[&str] = &["preview-old", "preview-bridge", "preview-new"];
const REVISED: &[&str] = &[
    "preview-old",
    "preview-regressed",
    "preview-repaired",
    "preview-new",
];
const WITHDRAWN: &[&str] = &["preview-old", "preview-regressed", "preview-new"];

fn probe(oracle: &Path, release: &Path, subject: Subject<'_>) -> Result<Observation, ProbeError> {
    let output = Command::new("sh")
        .arg(oracle)
        .arg("--probe")
        .arg(release)
        .args([subject.context, subject.sender, subject.reader])
        .output()?;
    if !output.status.success() {
        return Err(format!(
            "could not observe {subject:?}: {}",
            String::from_utf8_lossy(&output.stderr)
        )
        .into());
    }
    let report = String::from_utf8(output.stdout)?;
    let words: Vec<_> = report.split_whitespace().collect();
    match words.as_slice() {
        ["compatible"] => Ok(Observation::Compatible),
        ["incompatible", input, output] => Ok(Observation::Incompatible {
            input: input.parse()?,
            output: if *output == "none" {
                None
            } else {
                Some(output.parse()?)
            },
        }),
        _ => Err(format!("unexpected probe report: {report}").into()),
    }
}

fn write_steps(
    release: &Path,
    name: &str,
    rollout: &Rollout<'_>,
    schedule: &Schedule,
) -> Result<(), ProbeError> {
    let mut out = File::create(release.join(name))?;
    for states in schedule.windows(2) {
        for (role, (&from, &to)) in states[0].iter().zip(&states[1]).enumerate() {
            if from != to {
                writeln!(out, "{} {}", ROLES[role], rollout.revisions[role][to])?;
            }
        }
    }
    Ok(())
}

fn check(oracle: &Path, release: &Path) -> Result<(), ProbeError> {
    let channels: Vec<_> = CHANNELS
        .iter()
        .map(|(sender, reader)| {
            let role = |name| {
                ROLES
                    .iter()
                    .position(|candidate| *candidate == name)
                    .unwrap()
            };
            (role(*sender), role(*reader))
        })
        .collect();
    let run_probe = |subject| probe(oracle, release, subject);
    let mut learned = Observations::new(run_probe);
    let original = Rollout {
        revisions: &[SCHEDULE, MANUAL, ARCHIVE, ORIGINAL],
        channels: &channels,
        context: "default",
    };
    let revised = Rollout {
        revisions: &[SCHEDULE, MANUAL, ARCHIVE, REVISED],
        ..original
    };
    let withdrawn = Rollout {
        revisions: &[SCHEDULE, MANUAL, ARCHIVE, WITHDRAWN],
        ..original
    };
    let changed_context = Rollout {
        context: "no-defaults",
        ..original
    };

    let first = original
        .search(|subject| learned.observe(subject))?
        .ok_or("expected a schedule before the amendment")?;
    let original_probes = learned.probe_count();
    write_steps(release, "original.steps", &original, &first)?;

    let next = revised
        .search(|subject| learned.observe(subject))?
        .ok_or("expected a schedule after the amended bridge")?;
    let revised_probes = learned.probe_count() - original_probes;
    write_steps(release, "revised.steps", &revised, &next)?;
    let bad = Subject {
        context: "default",
        sender: "schedule-old",
        reader: "preview-regressed",
    };
    assert_eq!(
        learned.observe(bad)?,
        Observation::Incompatible {
            input: 255,
            output: None
        }
    );
    assert!(
        withdrawn
            .search(|subject| learned.observe(subject))?
            .is_none()
    );

    let mut fresh = Observations::new(run_probe);
    assert_eq!(
        revised.search(|subject| fresh.observe(subject))?.as_ref(),
        Some(&next)
    );
    assert!(revised_probes < fresh.probe_count());
    assert!(
        changed_context
            .search(|subject| learned.observe(subject))?
            .is_none()
    );
    let ordinary = Subject {
        context: "default",
        sender: "schedule-old",
        reader: "preview-bridge",
    };
    let same_sources = Subject {
        context: "no-defaults",
        ..ordinary
    };
    assert_eq!(learned.observe(ordinary)?, Observation::Compatible);
    assert_eq!(
        learned.observe(same_sources)?,
        Observation::Incompatible {
            input: 0,
            output: None
        }
    );

    let unified = Subject {
        context: "feature-unified",
        ..ordinary
    };
    assert_eq!(learned.observe(unified)?, Observation::Compatible);

    // Conventional CI can populate all exact pair cases before planning.
    let mut eager = Observations::new(run_probe);
    for rollout in [&original, &revised] {
        for &(sender, reader) in rollout.channels {
            for sender in rollout.revisions[sender] {
                for reader in rollout.revisions[reader] {
                    eager.observe(Subject {
                        context: rollout.context,
                        sender,
                        reader,
                    })?;
                }
            }
        }
    }
    let eager_probes = eager.probe_count();
    assert_eq!(
        revised.search(|subject| eager.observe(subject))?.as_ref(),
        Some(&next)
    );
    assert_eq!(eager.probe_count(), eager_probes);

    println!("original: {original_probes} real pair probes");
    println!(
        "revised: {revised_probes} new pair probes with prior observations, {} with a fresh cache",
        fresh.probe_count()
    );
    println!(
        "eager pair matrix used {} probes across both revisions",
        eager.probe_count()
    );
    println!("withdrawing the repaired bridge or disabling default features blocked the schedule");
    println!("an added dependency re-enabled the same pair through Cargo feature unification");
    Ok(())
}

fn main() -> Result<(), ProbeError> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [oracle, release] = args.as_slice() else {
        return Err("usage: search-case ORACLE.sh RELEASE".into());
    };
    check(Path::new(oracle), Path::new(release))
}
