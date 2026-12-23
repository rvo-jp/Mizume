mod search;

use search::{Channel, Observation, Observations, ProbeError, Rollout, Schedule, Subject};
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
        ["compatible"] => Ok(Observation::FullRange),
        ["incompatible", input, output] => Ok(Observation::FirstMismatch {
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
            Channel {
                sender: role(*sender),
                reader: role(*reader),
                maximum: u8::MAX,
            }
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
        Observation::FirstMismatch {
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
    assert_eq!(learned.observe(ordinary)?, Observation::FullRange);
    assert_eq!(
        learned.observe(same_sources)?,
        Observation::FirstMismatch {
            input: 0,
            output: None
        }
    );

    let unified = Subject {
        context: "feature-unified",
        ..ordinary
    };
    assert_eq!(learned.observe(unified)?, Observation::FullRange);

    // Conventional CI can populate all exact pair cases before planning.
    let mut eager = Observations::new(run_probe);
    for rollout in [&original, &revised] {
        for &Channel { sender, reader, .. } in rollout.channels {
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

    // Only the promised preview prefix changes. Keep the same build context and
    // use the regressed candidate list without the repaired reader.
    let narrowed_channels: Vec<_> = channels
        .iter()
        .map(|channel| Channel {
            maximum: if ROLES[channel.reader] == "preview" {
                254
            } else {
                channel.maximum
            },
            ..*channel
        })
        .collect();
    let narrowed = Rollout {
        channels: &narrowed_channels,
        ..withdrawn
    };
    let before_policy = learned.probe_count();
    let narrowed_plan = narrowed
        .search(|subject| learned.observe(subject))?
        .ok_or("expected the old bridge to satisfy the narrower preview prefix")?;
    let lazy_policy_probes = learned.probe_count() - before_policy;
    assert_eq!(
        narrowed.search(|subject| eager.observe(subject))?.as_ref(),
        Some(&narrowed_plan)
    );
    assert_eq!(eager.probe_count(), eager_probes);
    write_steps(release, "narrowed.steps", &narrowed, &narrowed_plan)?;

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
    println!(
        "narrowed preview prefix: {lazy_policy_probes} new lazy pair probes, zero with the existing full matrix"
    );
    Ok(())
}

fn main() -> Result<(), ProbeError> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [oracle, release] = args.as_slice() else {
        return Err("usage: search-case ORACLE.sh RELEASE".into());
    };
    check(Path::new(oracle), Path::new(release))
}
