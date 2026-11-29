//! Check retained output equivalence against the exact approved revisions.
mod repair;

pub(crate) use repair::{
    ExpressionRepair, ModuleExpressionRepair, Repair, restore_expression, restore_fields,
    restore_independent_module_expressions, restore_module_expression,
};

use super::{alignment::AlignedBase, proofs::CheckContext};
use crate::{
    check::validate,
    diagnostic::Diagnostic,
    history,
    kernel::Outcome,
    model::{DomainCompatibility, Graph, Id, Node},
    native::equivalence::{self, Equivalence},
};
use serde::Serialize;
use serde_json::json;
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
};

pub(super) type EvidenceKey = (String, Id, Id, Option<Id>, Option<DomainCompatibility>);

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
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    domain: Option<DomainCompatibility>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub(crate) reused: bool,
    #[serde(flatten)]
    pub(crate) result: Equivalence,
}

pub(crate) struct ModuleRegression {
    requirement: Id,
    module: Id,
    function: Id,
    pub(crate) commit: String,
}

impl Check {
    pub(super) fn evidence_key(&self) -> Option<EvidenceKey> {
        if !matches!(self.result, Equivalence::Equivalent) {
            return None;
        }
        Some((
            self.base_commit.clone(),
            self.base_function?,
            self.function?,
            self.field,
            self.domain.clone(),
        ))
    }

    pub(crate) fn direct_regression(&self) -> Option<(Id, Id, &str)> {
        let function = self.function?;
        (self.module.is_none()
            && self.field.is_none()
            && self.domain.is_none()
            && self.base_function == Some(function)
            && matches!(self.result, Equivalence::Different { .. }))
        .then_some((self.requirement, function, &self.base_commit))
    }

    pub(crate) fn module_regression(&self) -> Option<ModuleRegression> {
        matches!(self.result, Equivalence::Different { .. }).then_some(())?;
        Some(ModuleRegression {
            requirement: self.requirement,
            module: self.module?,
            function: self.function?,
            commit: self.base_commit.clone(),
        })
    }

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

pub(super) fn baseline(
    path: &Path,
    commit: &str,
    candidate: &Graph,
) -> Result<AlignedBase, &'static str> {
    align_baseline(load_baseline(path, commit)?, candidate)
}

pub(super) fn load_baseline(path: &Path, commit: &str) -> Result<Arc<Graph>, &'static str> {
    let (_, graph) =
        history::snapshot_at(path, commit).map_err(|_| "approved_snapshot_unavailable")?;
    validate(&graph).map_err(|_| "invalid_approved_snapshot")?;
    Ok(Arc::new(graph))
}

pub(super) fn align_baseline(
    graph: Arc<Graph>,
    candidate: &Graph,
) -> Result<AlignedBase, &'static str> {
    AlignedBase::prepare(graph, candidate).map_err(|_| "unrelated_approved_snapshot")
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
            }) if targets == current_targets && ((prior.field() == current.field()
                && prior.domain() == current.domain()
                && prior.commit().eq_ignore_ascii_case(current.commit())) || revisions.contains(&id)))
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
pub(crate) enum Selection<'a> {
    All,
    StopOnModuleFailure,
    ModulesUntilFailure,
    DirectFunctions,
    Requirements(&'a BTreeSet<Id>),
    Requirement(Id),
}

pub(crate) fn check(context: &mut CheckContext<'_>, selection: Selection<'_>) -> Vec<Check> {
    let candidate = context.candidate;
    let mut observations = BTreeMap::new();
    let mut checks = Vec::new();
    let mut reuse = context.reuse();

    let requirements = candidate
        .nodes
        .iter()
        .filter_map(|(&id, node)| {
            if matches!(selection, Selection::Requirement(wanted) if wanted != id)
                || matches!(selection, Selection::Requirements(wanted) if !wanted.contains(&id))
            {
                return None;
            }
            match node {
                Node::Requirement {
                    preserve_result_from: Some(approval),
                    targets,
                    ..
                } => Some((id, approval, targets)),
                _ => None,
            }
        })
        .collect::<Vec<_>>();
    let mut field_groups = BTreeMap::<_, BTreeSet<_>>::new();
    if reuse.is_none()
        && !matches!(
            selection,
            Selection::ModulesUntilFailure | Selection::Requirement(_)
        )
    {
        for &(_, approval, targets) in &requirements {
            if let (Some(field), &[scope]) = (approval.field(), targets.as_slice()) {
                field_groups
                    .entry((approval.commit().to_ascii_lowercase(), scope))
                    .or_default()
                    .insert(field);
            }
        }
    }
    let mut group_results = BTreeMap::new();

    'requirements: for (requirement, approval, targets) in requirements {
        let &[scope] = targets.as_slice() else {
            unreachable!("result equivalence refers to one validated scope");
        };
        let module = matches!(candidate.nodes[&scope], Node::Module { .. }).then_some(scope);
        if (module.is_some() && matches!(selection, Selection::DirectFunctions))
            || (module.is_none() && matches!(selection, Selection::ModulesUntilFailure))
        {
            continue;
        }
        let stop = module.is_some()
            && matches!(
                selection,
                Selection::StopOnModuleFailure | Selection::ModulesUntilFailure
            );
        let commit = approval.commit().to_ascii_lowercase();
        let field = approval.field();
        let domain = approval.domain();
        let baseline = context.baseline(&commit);
        let row = |function, base_function, reused, result| Check {
            requirement,
            function,
            module,
            base_commit: commit.clone(),
            base_function,
            field,
            domain: domain.cloned(),
            reused,
            result,
        };
        let reference = match baseline {
            Ok(reference) => reference,
            Err(reason) => {
                checks.push(row(
                    module.is_none().then_some(scope),
                    None,
                    false,
                    Equivalence::Inconclusive { reason },
                ));
                if stop {
                    break;
                }
                continue;
            }
        };
        let mut current_exports = BTreeSet::new();
        let mut functions = if let Some(module) = module {
            let Node::Module { exports, .. } = &candidate.nodes[&module] else {
                unreachable!("validated result equivalence module");
            };
            current_exports.extend(exports.iter().copied());
            match reference.graph.nodes.get(&module) {
                Some(Node::Module { exports, .. }) if !exports.is_empty() => {
                    Cow::Borrowed(exports.as_slice())
                }
                _ => {
                    checks.push(row(
                        None,
                        None,
                        false,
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
            Cow::Borrowed(std::slice::from_ref(&scope))
        };
        if module.is_some()
            && let Selection::Requirements(impacted) = selection
        {
            functions = Cow::Owned(
                functions
                    .iter()
                    .copied()
                    .filter(|id| impacted.contains(id))
                    .collect(),
            );
        }

        let proved_fields = field.is_some() && {
            let key = (commit.clone(), scope);
            field_groups.get(&key).is_some_and(|fields| {
                fields.len() > 1
                    && *group_results.entry(key).or_insert_with(|| {
                        equivalence::proves_field_group(&reference.graph, candidate, scope, fields)
                    })
            })
        };
        let observed = observations
            .entry(commit.clone())
            .or_insert_with(BTreeMap::new);
        for targets in functions.chunks(equivalence::SCALAR_GROUP_SIZE) {
            let proved = module.is_some()
                && reuse.is_none()
                && targets.len() > 1
                && targets.iter().all(|id| {
                    current_exports.contains(id) && !observed.contains_key(&(*id, field, domain))
                })
                && equivalence::proves_scalar_group(&reference.graph, candidate, targets);
            for &function in targets {
                if module.is_some() && !current_exports.contains(&function) {
                    checks.push(row(
                        Some(function),
                        Some(reference.source_id(function)),
                        false,
                        Equivalence::Inconclusive {
                            reason: "required_module_export_unavailable",
                        },
                    ));
                    if stop {
                        break 'requirements;
                    }
                    continue;
                }
                let (prior, reused, result) = observed
                    .entry((function, field, domain))
                    .or_insert_with(|| {
                        let prior = reference.source_id(function);
                        if proved || proved_fields {
                            return (Some(prior), false, Equivalence::Equivalent);
                        }
                        if reference.graph.nodes.contains_key(&function)
                            && reuse.as_mut().is_some_and(|previous| {
                                previous.equality(&(
                                    commit.clone(),
                                    prior,
                                    function,
                                    field,
                                    domain.cloned(),
                                ))
                            })
                        {
                            return (Some(prior), true, Equivalence::Equivalent);
                        }
                        if module.is_some() {
                            let result = reference.compare_module_export(candidate, function);
                            return (Some(prior), false, result);
                        }
                        if let Some(domain) = domain {
                            let result = match equivalence::compare_domain(
                                &reference.graph,
                                candidate,
                                function,
                                domain,
                            ) {
                                Ok(result) => result,
                                Err(_) => Equivalence::Inconclusive {
                                    reason: "unavailable_domain_report",
                                },
                            };
                            return (Some(prior), false, result);
                        }
                        match reference.equivalence_for(candidate, function, field) {
                            Ok((prior, result)) => (Some(prior), false, result),
                            Err(_) => (
                                None,
                                false,
                                Equivalence::Inconclusive {
                                    reason: "required_function_unavailable",
                                },
                            ),
                        }
                    });
                checks.push(row(Some(function), *prior, *reused, result.clone()));
                if stop && !matches!(result, Equivalence::Equivalent) {
                    break 'requirements;
                }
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

pub(crate) fn require(checks: &[Check]) -> Outcome<Vec<Id>> {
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
