//! Select and publish an already-verified artifact in one release request.
use super::{
    Apply, MAX_EDITS, ResponseDetail, RetainedPreflight,
    delivery::{Publication, StagedRelease, stage_release},
    request_shape::is_direct_edit,
};
use crate::{
    diagnostic::{Diagnostic, Execution, summarize_native_failures},
    kernel::{EditChecks, Kernel, Outcome, failure},
    model::Graph,
    native::release_probe::{METRIC_NAME_LIMIT, valid_metric_name},
    protocol::{Request, execute},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub(super) const MAX_RELEASE_CANDIDATES: usize = 8;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
#[schemars(inline, extend("dependentRequired" = json!({"direction":["metric"]})))]
pub(super) struct ReleaseSelection {
    #[schemars(default, schema_with = "selection_name_schema")]
    metric: Option<String>,
    #[schemars(default, with = "MetricDirection")]
    direction: Option<MetricDirection>,
    #[schemars(length(min = 2, max = MAX_RELEASE_CANDIDATES))]
    candidates: Vec<ReleaseCandidate>,
}

#[derive(Clone, Copy, Default, Deserialize, schemars::JsonSchema)]
#[schemars(inline)]
#[serde(rename_all = "snake_case")]
enum MetricDirection {
    #[default]
    Min,
    Max,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[schemars(inline)]
#[serde(deny_unknown_fields)]
struct ReleaseCandidate {
    #[schemars(schema_with = "selection_name_schema")]
    name: String,
    #[schemars(schema_with = "super::request_shape::direct_edits_schema")]
    edits: Vec<Request>,
}

fn selection_name_schema(_: &mut schemars::SchemaGenerator) -> schemars::Schema {
    schemars::json_schema!({
        "type":"string", "minLength":1, "maxLength":METRIC_NAME_LIMIT,
        "not":{"pattern":"[^A-Za-z0-9_]"}
    })
}

pub(super) fn select_release(
    kernel: &mut Kernel,
    args: Apply,
    publication: Publication<'_>,
    selection: ReleaseSelection,
    retained: Option<(&mut Option<RetainedPreflight>, &str)>,
) -> Outcome<Value> {
    let metric = selection.metric.as_deref();
    let direction = selection.direction.unwrap_or_default();
    let probe = publication.checks.native_probe;
    let approved = match metric {
        Some(name) => valid_metric_name(name) && probe.is_some_and(|probe| probe.records_metrics()),
        None => {
            // A host policy, when present, supplies the exact plan checked for
            // each candidate. Requests cannot provide a different plan.
            let approved_plan = publication.policy.is_some() && publication.checks.plan.is_some();
            selection.direction.is_none()
                && (approved_plan || probe.is_some_and(|probe| probe.checks_observations()))
        }
    };
    if publication.dry_run != retained.is_some()
        || publication.expected_preflight_sha256.is_some()
        || !approved
        || !(2..=MAX_RELEASE_CANDIDATES).contains(&selection.candidates.len())
    {
        return Err(failure(
            "invalid_release_selection",
            None,
            "select 2 to 8 candidates with a host-approved plan or native probe. Use a metrics probe to rank candidates. Publish immediately or retain a dry run",
        ));
    }
    let shared_count = args.edits.len();
    let mut names = BTreeSet::new();
    if !args.edits.iter().all(is_direct_edit)
        || selection.candidates.iter().any(|candidate| {
            !valid_metric_name(&candidate.name)
                || !names.insert(candidate.name.as_str())
                || shared_count + candidate.edits.len() > MAX_EDITS
                || !candidate.edits.iter().all(is_direct_edit)
        })
    {
        return Err(failure(
            "invalid_release_selection",
            None,
            "use distinct ASCII candidate names and at most 256 direct graph edits per candidate, including shared edits",
        ));
    }
    let shared = if shared_count == 0 {
        None
    } else {
        kernel.begin(args.revision)?;
        let applied = apply_edits(kernel, args.edits, 0);
        let draft = kernel.detach_release_draft()?;
        applied?;
        Some(draft)
    };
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
    let mut winner: Option<(String, Option<f64>, Graph, StagedRelease)> = None;
    let mut tied = false;
    let mut trials = Vec::new();
    for ReleaseCandidate { name, edits } in selection.candidates {
        kernel.begin_from(args.revision, shared.as_ref())?;
        let advance = shared_count > 0 || !edits.is_empty();
        let staged = apply_edits(kernel, edits, shared_count)
            .and_then(|()| stage_release(kernel, &checks, &publication, advance));
        let draft = kernel.detach_release_draft()?;
        let staged = match staged {
            Ok(staged) => staged,
            Err(mut diagnostics) => {
                let metrics = diagnostics
                    .first()
                    .and_then(|issue| issue.release_probe_metrics.as_ref());
                let has_selected_metric = metric
                    .is_some_and(|name| metrics.is_some_and(|metrics| metrics.get(name).is_some()));
                let observed_regression = (metric.is_none() || has_selected_metric)
                    && diagnostics
                        .iter()
                        .all(Diagnostic::failed_release_observation);
                let failed_saved_checks =
                    diagnostics.iter().all(Diagnostic::failed_candidate_check);
                if !diagnostics.is_empty() && (observed_regression || failed_saved_checks) {
                    let metrics = metrics.map(|values| json!(values));
                    format_error(&mut diagnostics);
                    trials.push(json!({
                        "name":name,"status":"rejected","metrics":metrics,"diagnostics":diagnostics,
                    }));
                    continue;
                }
                if has_selected_metric
                    && let [issue] = diagnostics.as_slice()
                    && issue.code == "release_probe_failed"
                    && matches!(issue.release_probe_execution, Some(Execution::Exited { code }) if code != 0)
                {
                    trials.push(json!({"name":name,"status":"rejected","metrics":metrics}));
                    continue;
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
        let score = metric
            .map(|metric| {
                metrics
                    .and_then(|metrics| metrics.get(metric))
                    .ok_or_else(|| {
                        failure(
                            "release_selection_metric_missing",
                            None,
                            format!("candidate {name} did not report the selected metric {metric}"),
                        )
                    })
            })
            .transpose()?;
        trials.push(json!({"name":name,"status":"passed","metrics":metrics}));
        let improve = winner
            .as_ref()
            .is_none_or(|(_, best, _, _)| match direction {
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
    let mut comparison = json!({"candidates":trials});
    if let Some(metric) = metric {
        comparison["metric"] = json!(metric);
    }
    let Some((name, score, draft, staged)) = winner.filter(|_| !tied) else {
        let (code, message) = if tied {
            (
                "release_selection_tied",
                if metric.is_some() {
                    "the best metric was shared by multiple passing candidates"
                } else {
                    "multiple candidates satisfied the approved observations"
                },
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
        artifact,
        verified_requirements,
    } = staged;
    publication.require_current_policy()?;
    artifact.binary.require_unchanged()?;
    comparison["selected"] = json!(name);
    if let Some(score) = score {
        comparison["value"] = json!(score);
    }
    let mut response = json!(release.receipt());
    match args.receipt {
        ResponseDetail::Full => response["verified_requirements"] = json!(verified_requirements),
        ResponseDetail::Summary => {
            response["verified_requirements_count"] = json!(verified_requirements.len())
        }
    }
    if let Some((slot, arguments)) = retained {
        let policy = publication
            .policy_sha256()
            .expect("retention requires a policy");
        let preflight = kernel
            .fingerprint_release(&draft, &release, policy, publication.path, &artifact.binary)?
            .with_selection(arguments, &comparison);
        response["release_selection"] = comparison;
        return Ok(RetainedPreflight::record(
            slot,
            &publication,
            draft,
            release,
            artifact,
            preflight,
            response,
        ));
    }
    let (_, probe) = kernel.finish_detached_release(draft, release)?;
    response["release_selection"] = comparison;
    artifact.report(&publication, probe.as_ref(), &mut response);
    Ok(response)
}

fn apply_edits(kernel: &mut Kernel, edits: Vec<Request>, offset: usize) -> Outcome<()> {
    for (index, edit) in edits.into_iter().enumerate() {
        execute(edit, kernel).map_err(|mut diagnostics| {
            for diagnostic in &mut diagnostics {
                diagnostic.edit = Some(offset + index);
            }
            diagnostics
        })?;
    }
    Ok(())
}
