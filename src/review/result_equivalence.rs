//! Check retained output equivalence against the exact approved revisions.
mod repair;

pub(crate) use repair::{Repair, restore_fields};

use super::alignment::AlignedBase;
use crate::{
    check::validate,
    diagnostic::Diagnostic,
    history,
    kernel::Outcome,
    model::{Graph, Id, Node},
    native::equivalence::Equivalence,
};
use serde::Serialize;
use serde_json::json;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

#[derive(Serialize)]
pub(crate) struct Check {
    requirement: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    function: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    module: Option<Id>,
    base_commit: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    base_function: Option<Id>,
    #[serde(flatten)]
    pub(crate) result: Equivalence,
}

impl Check {
    fn diagnostic(&self) -> Option<Diagnostic> {
        let (code, message) = match self.result {
            Equivalence::Equivalent => return None,
            Equivalence::Different { .. } => (
                "result_equivalence_failed",
                "a native input distinguishes the candidate from the approved result",
            ),
            _ => (
                "result_equivalence_unresolved",
                "the required equivalence could not be established",
            ),
        };
        let mut diagnostic = Diagnostic::new(code, self.requirement, message);
        diagnostic.result_equivalence = Some(Box::new(json!(self)));
        Some(diagnostic)
    }
}

fn baseline(path: &Path, commit: &str, candidate: &Graph) -> Result<AlignedBase, &'static str> {
    let (_, graph) =
        history::snapshot_at(path, commit).map_err(|_| "approved_snapshot_unavailable")?;
    validate(&graph).map_err(|_| "invalid_approved_snapshot")?;
    AlignedBase::prepare(graph, candidate).map_err(|_| "unrelated_approved_snapshot")
}

pub(crate) fn has_checks(graph: &Graph) -> bool {
    graph.nodes.values().any(|node| {
        matches!(
            node,
            Node::Requirement {
                preserve_result_from: Some(_),
                ..
            }
        )
    })
}

pub(crate) fn verify(path: &Path, candidate: &Graph) -> Outcome<Vec<Id>> {
    require(check(path, candidate, Selection::StopOnModuleFailure))
}

pub(crate) fn require_preserved(
    committed: &Graph,
    candidate: &Graph,
    revisions: &BTreeSet<Id>,
) -> Outcome<()> {
    for (&id, node) in &committed.nodes {
        if let Node::Requirement {
            preserve_result_from: Some(prior),
            targets,
            ..
        } = node
            && !matches!(candidate.nodes.get(&id), Some(Node::Requirement {
                retained: true, preserve_result_from: Some(current), targets: current_targets, ..
            }) if targets == current_targets && (prior.eq_ignore_ascii_case(current) || revisions.contains(&id)))
        {
            return Err(crate::kernel::failure(
                "result_equivalence_requirement_changed",
                id,
                "retain the approved result requirement or select a revised condition in an approved release plan",
            ));
        }
    }
    Ok(())
}

/// Ordinary review reports all checks. A verified edit can stop at the first refusal in a module.
#[derive(Clone, Copy)]
pub(crate) enum Selection {
    All,
    StopOnModuleFailure,
    DirectFunction(Id),
    Requirement(Id),
}

pub(crate) fn check(path: &Path, candidate: &Graph, selection: Selection) -> Vec<Check> {
    let mut baselines = BTreeMap::new();
    let mut observations = BTreeMap::new();
    let mut checks = Vec::new();
    'requirements: for (&requirement, node) in &candidate.nodes {
        if matches!(selection, Selection::Requirement(wanted) if wanted != requirement) {
            continue;
        }
        let Node::Requirement {
            preserve_result_from: Some(commit),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let &[scope] = targets.as_slice() else {
            unreachable!("result equivalence refers to one validated scope");
        };
        let module = matches!(candidate.nodes[&scope], Node::Module { .. }).then_some(scope);
        if matches!(selection, Selection::DirectFunction(wanted) if module.is_some() || scope != wanted)
        {
            continue;
        }
        let stop = module.is_some() && matches!(selection, Selection::StopOnModuleFailure);
        let commit = commit.to_ascii_lowercase();
        let baseline = baselines
            .entry(commit.clone())
            .or_insert_with(|| baseline(path, &commit, candidate));
        let row = |function, base_function, result| Check {
            requirement,
            function,
            module,
            base_commit: commit.clone(),
            base_function,
            result,
        };
        let reference = match baseline {
            Ok(reference) => reference,
            Err(reason) => {
                checks.push(row(
                    module.is_none().then_some(scope),
                    None,
                    Equivalence::Inconclusive { reason },
                ));
                if stop {
                    break;
                }
                continue;
            }
        };
        let mut current_exports = BTreeSet::new();
        let functions = if let Some(module) = module {
            let Node::Module { exports, .. } = &candidate.nodes[&module] else {
                unreachable!("validated result equivalence module");
            };
            current_exports.extend(exports.iter().copied());
            match reference.graph.nodes.get(&module) {
                Some(Node::Module { exports, .. }) if !exports.is_empty() => exports.as_slice(),
                _ => {
                    checks.push(row(
                        None,
                        None,
                        Equivalence::Inconclusive {
                            reason: "no_approved_module_exports",
                        },
                    ));
                    if stop {
                        break;
                    }
                    continue;
                }
            }
        } else {
            std::slice::from_ref(&scope)
        };

        for &function in functions {
            if module.is_some() && !current_exports.contains(&function) {
                checks.push(row(
                    Some(function),
                    Some(reference.source_id(function)),
                    Equivalence::Inconclusive {
                        reason: "required_module_export_unavailable",
                    },
                ));
                if stop {
                    break 'requirements;
                }
                continue;
            }
            let (prior, result) = observations
                .entry((commit.clone(), function))
                .or_insert_with(|| match reference.equivalence(candidate, function) {
                    Ok((prior, result)) => (Some(prior), result),
                    Err(_) => (
                        None,
                        Equivalence::Inconclusive {
                            reason: "required_function_unavailable",
                        },
                    ),
                });
            checks.push(row(Some(function), *prior, result.clone()));
            if stop && !matches!(result, Equivalence::Equivalent) {
                break 'requirements;
            }
        }
    }
    checks
}

pub(crate) fn summary(checks: &[Check]) -> serde_json::Value {
    let mut equivalent = 0;
    let mut different = 0;
    let mut samples = Vec::new();
    for check in checks {
        match check.result {
            Equivalence::Equivalent => {
                equivalent += 1;
                continue;
            }
            Equivalence::Different { .. } => different += 1,
            _ => {}
        }
        if samples.len() < 4 {
            samples.push(check);
        }
    }
    json!({"total":checks.len(),"equivalent":equivalent,"different":different,
           "unresolved":checks.len()-equivalent-different,"samples":samples})
}

pub(crate) fn require(checks: Vec<Check>) -> Outcome<Vec<Id>> {
    let mut passed = Vec::with_capacity(checks.len());
    let mut diagnostics = Vec::new();
    for check in checks {
        if let Some(diagnostic) = check.diagnostic() {
            diagnostics.push(diagnostic);
        } else {
            passed.push(check.requirement);
        }
    }
    if diagnostics.is_empty() {
        passed.dedup();
        Ok(passed)
    } else {
        Err(diagnostics)
    }
}
