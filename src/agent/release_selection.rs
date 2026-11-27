//! Select and publish an already-verified artifact in one release request.
use super::{Apply, MAX_EDITS, Publication, ResponseDetail, StagedRelease, stage_release};
use crate::{
    diagnostic::{Diagnostic, Execution, summarize_native_failures},
    kernel::{EditChecks, Kernel, Outcome, failure},
    model::Graph,
    protocol::{Request, execute},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub(super) const MAX_RELEASE_CANDIDATES: usize = 8;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ReleaseSelection {
    metric: String,
    #[serde(default)]
    direction: MetricDirection,
    candidates: Vec<ReleaseCandidate>,
}

#[derive(Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
enum MetricDirection {
    #[default]
    Min,
    Max,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReleaseCandidate {
    name: String,
    edits: Vec<Request>,
}

pub(super) fn select_release(
    kernel: &mut Kernel,
    args: Apply,
    publication: Publication<'_>,
    selection: ReleaseSelection,
) -> Outcome<Value> {
    use crate::{native::release_probe::valid_metric_name, review::release_policy};

    if publication.dry_run
        || publication.expected_preflight_sha256.is_some()
        || !publication
            .native_probe
            .is_some_and(|probe| probe.records_metrics())
        || !args.edits.is_empty()
        || !valid_metric_name(&selection.metric)
        || !(2..=MAX_RELEASE_CANDIDATES).contains(&selection.candidates.len())
    {
        return Err(failure(
            "invalid_release_selection",
            None,
            "select 2 to 8 candidates with a host-approved metrics probe, edits:[], and no preflight arguments",
        ));
    }
    let mut names = BTreeSet::new();
    for candidate in &selection.candidates {
        if !valid_metric_name(&candidate.name)
            || !names.insert(candidate.name.as_str())
            || candidate.edits.len() > MAX_EDITS
            || !candidate.edits.iter().all(|edit| {
                matches!(
                    edit,
                    Request::Insert { .. }
                        | Request::Replace { .. }
                        | Request::Remove { .. }
                        | Request::SetEntry { .. }
                        | Request::SetRequirementRetained { .. }
                )
            })
        {
            return Err(failure(
                "invalid_release_selection",
                None,
                "use distinct ASCII candidate names and at most 256 direct graph edits per candidate",
            ));
        }
    }
    let checks = EditChecks {
        verify: true,
        reuse: false,
        repair_from_base: false,
        policy: args.call_policy,
        migration: args.public_migration,
    };
    let format_error = |diagnostics: &mut Vec<crate::diagnostic::Diagnostic>| {
        if matches!(args.diagnostics, ResponseDetail::Summary) {
            summarize_native_failures(diagnostics);
        }
    };
    let mut winner: Option<(String, f64, Graph, StagedRelease)> = None;
    let mut tied = false;
    let mut trials = Vec::new();
    for ReleaseCandidate { name, edits } in selection.candidates {
        kernel.begin(args.revision)?;
        let advance = !edits.is_empty();
        let staged = (|| {
            for (index, edit) in edits.into_iter().enumerate() {
                execute(edit, kernel).map_err(|mut diagnostics| {
                    for diagnostic in &mut diagnostics {
                        diagnostic.edit = Some(index);
                    }
                    diagnostics
                })?;
            }
            stage_release(kernel, &checks, &publication, advance)
        })();
        let draft = kernel.detach_release_draft()?;
        let staged = match staged {
            Ok(staged) => staged,
            Err(mut diagnostics) => {
                if let Some(metrics) = diagnostics
                    .first()
                    .and_then(|issue| issue.release_probe_metrics.as_ref())
                    .filter(|metrics| metrics.get(&selection.metric).is_some())
                {
                    if diagnostics
                        .iter()
                        .all(Diagnostic::failed_release_observation)
                    {
                        trials.push(json!({
                            "name":name,"status":"rejected","metrics":metrics,"diagnostics":diagnostics,
                        }));
                        continue;
                    }
                    if let [issue] = diagnostics.as_slice()
                        && issue.code == "release_probe_failed"
                        && matches!(issue.release_probe_execution, Some(Execution::Exited { code }) if code != 0)
                    {
                        trials.push(json!({"name":name,"status":"rejected","metrics":metrics}));
                        continue;
                    }
                }
                format_error(&mut diagnostics);
                for diagnostic in &mut diagnostics {
                    diagnostic.message = format!("candidate {name}: {}", diagnostic.message);
                }
                return Err(diagnostics);
            }
        };
        let metrics = staged
            .release
            .probe
            .as_ref()
            .and_then(|probe| probe.metrics.as_ref());
        let score = metrics
            .and_then(|metrics| metrics.get(&selection.metric))
            .ok_or_else(|| {
                failure(
                    "release_selection_metric_missing",
                    None,
                    format!(
                        "candidate {name} did not report the selected metric {}",
                        selection.metric
                    ),
                )
            })?;
        trials.push(json!({"name":name,"status":"passed","metrics":metrics}));
        let improve = winner
            .as_ref()
            .is_none_or(|(_, best, _, _)| match selection.direction {
                MetricDirection::Min => score < *best,
                MetricDirection::Max => score > *best,
            });
        if improve {
            winner = Some((name, score, draft, staged));
            tied = false;
        } else if winner
            .as_ref()
            .is_some_and(|(_, best, _, _)| *best == score)
        {
            tied = true;
        }
    }
    let mut comparison = json!({"metric":selection.metric,"candidates":trials});
    let Some((name, score, draft, staged)) = winner.filter(|_| !tied) else {
        let (code, message) = if tied {
            (
                "release_selection_tied",
                "the best metric was shared by multiple passing candidates",
            )
        } else {
            (
                "release_selection_rejected",
                "all candidates failed the host-approved test",
            )
        };
        let mut diagnostics = failure(code, None, message);
        diagnostics[0].release_selection = Some(Box::new(comparison));
        return Err(diagnostics);
    };
    let StagedRelease {
        release,
        binary,
        library_evidence,
        verified_requirements,
    } = staged;
    let policy = publication
        .policy_sha256
        .expect("metrics probes come from release policies");
    if !release_policy::load()?.is_some_and(|current| current.sha256 == policy) {
        return Err(failure(
            "release_policy_changed",
            None,
            "the approval changed during selection",
        ));
    }
    let expected = release
        .probe
        .as_ref()
        .expect("accepted candidate was probed")
        .artifact_sha256
        .clone();
    if binary.sha256()? != expected {
        return Err(failure(
            "release_probe_artifact_changed",
            None,
            "the selected artifact changed after verification",
        ));
    }
    let (commit, probe) = kernel.finish_detached_release(draft, release)?;
    comparison["selected"] = json!(name);
    comparison["value"] = json!(score);
    let path = publication.path;
    let mut response = json!(commit);
    match args.receipt {
        ResponseDetail::Full => response["verified_requirements"] = json!(verified_requirements),
        ResponseDetail::Summary => {
            response["verified_requirements_count"] = json!(verified_requirements.len())
        }
    }
    response["release_selection"] = comparison;
    response["release_policy_sha256"] = json!(policy);
    response["artifact"] = match binary.publish(path, Some(&expected)) {
        Ok(()) => {
            response["native_probe"] = json!(probe);
            if let Some(evidence) = library_evidence {
                response["baseline_evidence"] = json!(evidence);
            }
            json!({"status":"published","output":path,"sha256":expected})
        }
        Err(diagnostics) => json!({"status":"failed","output":path,"diagnostics":diagnostics}),
    };
    Ok(response)
}
