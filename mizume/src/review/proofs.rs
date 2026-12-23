//! Evaluate all retained proofs before verifying a commit, merge, or release.
mod composition;
mod module_groups;

use super::{alignment::AlignedBase, result_equivalence};
use crate::{
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    model::{
        ApprovedPostcondition, DeterminedResult, EdgeKind, Graph, Id, Node, PredicateObservation,
        RecordFrame, ResultEquation,
    },
    model::{same_function_dependencies, same_function_slice},
    native::equivalence::{
        DeterminationVerifier, Postcondition, matches_record_frame, proves_same_result,
        supports_scalar_comparison, verify_pinned_postcondition, verify_record_frame,
    },
};
use composition::Composition;
use module_groups::ModuleGroups;
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
};

const MIN_SHARED_CALL_SITES: usize = 4;
const MAX_SHARED_PROOFS: usize = 2;

#[derive(Default, Serialize)]
pub(crate) struct Verified {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_result_equivalence: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) verified_postconditions: Vec<Id>,
    #[serde(skip)]
    pub(crate) reused_result_equivalence: usize,
    #[serde(skip)]
    pub(crate) reused_postconditions: usize,
}

#[derive(Serialize)]
pub(crate) struct Check {
    requirement: Id,
    function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    module: Option<Id>,
    #[serde(flatten)]
    condition: Condition,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub(crate) reused: bool,
    #[serde(flatten)]
    composition: Option<composition::Evidence>,
    #[serde(flatten)]
    pub(crate) result: Postcondition,
}

#[derive(Clone, Serialize)]
#[serde(untagged)]
enum Condition {
    Predicate {
        base_commit: String,
        base_predicate: Id,
    },
    Pinned {
        pinned_predicate: Id,
        #[serde(skip_serializing_if = "Vec::is_empty")]
        observes: Vec<PredicateObservation>,
    },
    Determined(DeterminedResult),
    KeepsFields {
        keeps_fields: RecordFrame,
    },
}

impl Condition {
    fn predicate(&self) -> Option<(&str, Id)> {
        match self {
            Self::Predicate {
                base_commit,
                base_predicate,
            } => Some((base_commit, *base_predicate)),
            Self::Pinned { .. } | Self::Determined(_) | Self::KeepsFields { .. } => None,
        }
    }
}

pub(crate) struct Evidence {
    graph: Arc<Graph>,
    equality: BTreeSet<result_equivalence::EvidenceKey>,
    postconditions: BTreeSet<(String, Id, Id)>,
}

impl Evidence {
    pub(crate) fn new(
        graph: Arc<Graph>,
        equality: &[result_equivalence::Check],
        postconditions: &[Check],
    ) -> Option<Self> {
        let equality = equality
            .iter()
            .filter_map(result_equivalence::Check::evidence_key)
            .collect();
        let postconditions = postconditions
            .iter()
            .filter(|check| matches!(check.result, Postcondition::Satisfied))
            .filter_map(|check| {
                let (commit, predicate) = check.condition.predicate()?;
                Some((commit.to_owned(), predicate, check.function))
            })
            .collect();
        let evidence = Self {
            graph,
            equality,
            postconditions,
        };
        (!evidence.equality.is_empty() || !evidence.postconditions.is_empty()).then_some(evidence)
    }

    pub(super) fn reuse_for<'a>(&'a self, current: &'a Graph) -> Reuse<'a> {
        Reuse {
            evidence: self,
            current,
            shared: None,
            equivalent: BTreeMap::new(),
            budget: MAX_SHARED_PROOFS,
        }
    }
}

pub(super) struct Reuse<'a> {
    evidence: &'a Evidence,
    current: &'a Graph,
    shared: Option<BTreeSet<Id>>,
    equivalent: BTreeMap<Id, bool>,
    budget: usize,
}

impl Reuse<'_> {
    pub(super) fn equality(&mut self, key: &result_equivalence::EvidenceKey) -> bool {
        self.evidence.equality.contains(key) && self.unchanged(key.2)
    }

    fn satisfies(&mut self, key: &(String, Id, Id)) -> bool {
        self.evidence.postconditions.contains(key) && self.unchanged(key.2)
    }

    fn unchanged(&mut self, root: Id) -> bool {
        let prior = &self.evidence.graph;
        let current = self.current;
        if same_function_slice(prior, current, root, None) {
            return true;
        }
        let shared = self.shared.get_or_insert_with(|| {
            let mut callers = BTreeMap::<Id, usize>::new();
            for node in current.nodes.values() {
                if let Node::Call { function, .. } = node {
                    *callers.entry(*function).or_default() += 1;
                }
            }
            callers
                .into_iter()
                .filter(|(_, uses)| *uses >= MIN_SHARED_CALL_SITES)
                .map(|(id, _)| id)
                .collect()
        });
        same_function_dependencies(prior, current, root, None, |dependency| {
            // This changes only one premise of the prior proof. A helper's
            // effect-free total result must match for every input before its
            // dependents can reuse their statements.
            shared.contains(&dependency)
                && *self.equivalent.entry(dependency).or_insert_with(|| {
                    if same_function_slice(prior, current, dependency, None) {
                        return true;
                    }
                    if self.budget == 0 {
                        return false;
                    }
                    self.budget -= 1;
                    proves_same_result(prior, current, dependency)
                })
        })
    }
}

pub(crate) fn has_checks(graph: &Graph) -> bool {
    graph.nodes.values().any(|node| {
        matches!(
            node,
            Node::Requirement {
                preserve_result_from: Some(_),
                ..
            } | Node::Requirement {
                postcondition: Some(_),
                ..
            }
        )
    })
}

pub(crate) fn require_preserved(
    committed: &Graph,
    candidate: &Graph,
    revisions: &BTreeSet<Id>,
) -> Outcome<()> {
    result_equivalence::require_preserved(committed, candidate, revisions)?;
    require_unchanged_postconditions(committed, candidate, revisions, |_| true)
}

pub(crate) fn require_portable_postconditions(committed: &Graph, candidate: &Graph) -> Outcome<()> {
    require_unchanged_postconditions(committed, candidate, &BTreeSet::new(), |condition| {
        matches!(condition, ApprovedPostcondition::Pinned { .. })
    })
}

fn require_unchanged_postconditions(
    committed: &Graph,
    candidate: &Graph,
    revisions: &BTreeSet<Id>,
    retain: impl Fn(&ApprovedPostcondition) -> bool,
) -> Outcome<()> {
    for (&id, node) in &committed.nodes {
        let Node::Requirement {
            postcondition: Some(prior),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let mut publishers = committed
            .incoming()
            .to(id)
            .iter()
            .filter(|edge| edge.kind == EdgeKind::ModuleContract)
            .peekable();
        if !retain(prior) && publishers.peek().is_none() {
            continue;
        }
        if !matches!(candidate.nodes.get(&id), Some(Node::Requirement {
                retained: true, postcondition: Some(current), targets: current_targets, ..
            }) if targets == current_targets && (prior == current || revisions.contains(&id)))
        {
            return Err(failure(
                "postcondition_requirement_changed",
                id,
                "retain the approved postcondition or select its revision in an approved release plan",
            ));
        }
        if publishers.any(|edge| {
            !matches!(candidate.nodes.get(&edge.source), Some(Node::Module { contracts, .. })
                if contracts.contains(&id))
        }) {
            return Err(failure(
                "module_contract_changed",
                id,
                "keep the retained postcondition in its publishing module",
            ));
        }
    }
    Ok(())
}

/// Keep one parsed approval across alternatives. Alignment and proof results
/// remain specific to each candidate.
pub(crate) struct ProofBatch<'a> {
    path: &'a Path,
    first_baseline: Option<(String, Arc<Graph>)>,
}

impl<'a> ProofBatch<'a> {
    pub(crate) fn new(path: &'a Path) -> Self {
        Self {
            path,
            first_baseline: None,
        }
    }

    pub(crate) fn context<'b>(
        &'b mut self,
        candidate: &'b Graph,
        evidence: Option<&'b Evidence>,
    ) -> CheckContext<'b> {
        let mut context = CheckContext::new(self.path, candidate, evidence);
        context.first_baseline = Some(&mut self.first_baseline);
        context
    }
}

pub(crate) struct CheckContext<'a> {
    path: &'a Path,
    pub(super) candidate: &'a Graph,
    evidence: Option<&'a Evidence>,
    first_baseline: Option<&'a mut Option<(String, Arc<Graph>)>>,
    baselines: BTreeMap<String, Result<AlignedBase, &'static str>>,
}

impl<'a> CheckContext<'a> {
    pub(crate) fn new(
        path: &'a Path,
        candidate: &'a Graph,
        evidence: Option<&'a Evidence>,
    ) -> Self {
        Self {
            path,
            candidate,
            evidence,
            first_baseline: None,
            baselines: BTreeMap::new(),
        }
    }

    pub(super) fn baseline(&mut self, commit: &str) -> &Result<AlignedBase, &'static str> {
        self.baselines.entry(commit.to_owned()).or_insert_with(|| {
            let Some(first) = self.first_baseline.as_deref_mut() else {
                return result_equivalence::baseline(self.path, commit, self.candidate);
            };
            let raw = match first {
                Some((saved, graph)) if saved == commit => Arc::clone(graph),
                _ => result_equivalence::load_baseline(self.path, commit)?,
            };
            first.get_or_insert_with(|| (commit.to_owned(), Arc::clone(&raw)));
            result_equivalence::align_baseline(raw, self.candidate)
        })
    }

    pub(super) fn reuse(&self) -> Option<Reuse<'a>> {
        self.evidence.map(|prior| prior.reuse_for(self.candidate))
    }

    pub(crate) fn verify(&mut self) -> Outcome<Verified> {
        let equality =
            result_equivalence::check(self, result_equivalence::Selection::StopOnModuleFailure);
        let verified_result_equivalence = result_equivalence::require(&equality)?;
        let postconditions = check_postconditions(self, Selection::StopOnFailure);
        let verified_postconditions = require_postconditions(&postconditions)?;
        Ok(Verified {
            verified_result_equivalence,
            verified_postconditions,
            reused_result_equivalence: equality.iter().filter(|check| check.reused).count(),
            reused_postconditions: postconditions.iter().filter(|check| check.reused).count(),
        })
    }
}

pub(crate) fn verify(
    path: &Path,
    candidate: &Graph,
    evidence: Option<&Evidence>,
) -> Outcome<Verified> {
    CheckContext::new(path, candidate, evidence).verify()
}

pub(crate) fn require_postconditions(checks: &[Check]) -> Outcome<Vec<Id>> {
    let mut verified = Vec::new();
    for check in checks {
        let (code, message) = match check.result {
            Postcondition::Satisfied => {
                if verified.last() != Some(&check.requirement) {
                    verified.push(check.requirement);
                }
                continue;
            }
            Postcondition::Violated { .. } => (
                "postcondition_failed",
                "native observations violate the approved postcondition",
            ),
            _ => (
                "postcondition_unresolved",
                "the approved postcondition could not be established",
            ),
        };
        let mut diagnostic = Diagnostic::new(code, check.requirement, message);
        diagnostic.postcondition = Some(Box::new(json!(check)));
        return Err(vec![diagnostic]);
    }
    Ok(verified)
}

#[derive(Clone, Copy)]
pub(crate) enum Selection<'a> {
    All,
    StopOnFailure,
    Affected(&'a BTreeSet<Id>),
}

struct Obligation {
    requirement: Id,
    function: Id,
    module: Option<Id>,
    condition: Condition,
}

impl Obligation {
    fn predicate(&self) -> Option<(&str, Id)> {
        self.condition.predicate()
    }
}

pub(crate) fn has_affected_postconditions(graph: &Graph, impacted: &BTreeSet<Id>) -> bool {
    obligations(graph, Selection::Affected(impacted))
        .next()
        .is_some()
}

fn obligations<'a>(
    graph: &'a Graph,
    selection: Selection<'a>,
) -> impl Iterator<Item = Obligation> + 'a {
    graph
        .nodes
        .iter()
        .filter_map(move |(&requirement, node)| {
            let Node::Requirement {
                postcondition: Some(condition),
                targets,
                ..
            } = node else {
                return None;
            };
            if matches!(selection, Selection::Affected(impacted) if !impacted.contains(&requirement)) {
                return None;
            }
            let [target] = targets.as_slice() else {
                unreachable!("validated postcondition has one target");
            };
            let module = matches!(graph.nodes[target], Node::Module { .. }).then_some(*target);
            let functions = node.requirement_targets(graph).expect("requirement node");
            let condition = match condition.as_ref() {
                ApprovedPostcondition::Predicate { commit, predicate } => Condition::Predicate {
                    base_commit: commit.to_ascii_lowercase(),
                    base_predicate: *predicate,
                },
                ApprovedPostcondition::Pinned { pinned_predicate, observes } => Condition::Pinned {
                    pinned_predicate: pinned_predicate.function,
                    observes: observes.clone(),
                },
                ApprovedPostcondition::Determined(result) => Condition::Determined(result.clone()),
                ApprovedPostcondition::KeepsFields { keeps_fields } => Condition::KeepsFields { keeps_fields: keeps_fields.clone() },
            };
            let relevant = functions.iter().copied().filter(move |function| {
                !matches!(selection, Selection::Affected(impacted) if !impacted.contains(function))
            });
            Some(relevant.map(move |function| Obligation {
                requirement,
                function,
                module,
                condition: condition.clone(),
            }))
        })
        .flatten()
}

pub(crate) fn check_postconditions(
    context: &mut CheckContext<'_>,
    selection: Selection<'_>,
) -> Vec<Check> {
    let candidate = context.candidate;
    let mut checks = Vec::new();
    let mut reuse = context.reuse();
    let applicable: Vec<_> = obligations(candidate, selection).collect();
    if !context.baselines.is_empty() {
        let commits: BTreeSet<_> = applicable
            .iter()
            .filter_map(|obligation| obligation.predicate().map(|(commit, _)| commit))
            .collect();
        context
            .baselines
            .retain(|commit, _| commits.contains(commit.as_str()));
    }

    let strict = matches!(selection, Selection::StopOnFailure);
    let (mut composition, prerequisites) = Composition::new(candidate, &applicable, strict);
    let mut module_groups = if reuse.is_none() && !matches!(selection, Selection::Affected(_)) {
        ModuleGroups::for_verification()
    } else {
        None
    };
    let mut determinations = DeterminationVerifier::new(candidate);
    let mut equations = BTreeMap::new();
    let mut total_functions = BTreeMap::new();
    let mut total = |function| {
        *total_functions
            .entry(function)
            .or_insert_with(|| supports_scalar_comparison(candidate, function))
    };
    let mut evaluate = |context: &mut CheckContext<'_>, position: usize, in_order: bool| {
        let obligation = &applicable[position];
        let Obligation {
            requirement,
            function,
            module,
            condition,
        } = obligation;
        let (requirement, function) = (*requirement, *function);
        let (commit, predicate) = match condition {
            Condition::Predicate {
                base_commit,
                base_predicate,
            } => (base_commit, *base_predicate),
            Condition::Pinned {
                pinned_predicate,
                observes,
            } => {
                let exact_equation = equations
                    .entry(*pinned_predicate)
                    .or_insert_with(|| ResultEquation::read(candidate, *pinned_predicate))
                    .as_ref()
                    .and_then(|equation| equation.bind(candidate, function, observes))
                    .is_some_and(|bound| {
                        bound.matches_return(candidate, function)
                            && total(*pinned_predicate)
                            && (bound.field.is_none() || total(function))
                    });
                let result = if exact_equation {
                    Postcondition::Satisfied
                } else {
                    verify_pinned_postcondition(candidate, *pinned_predicate, function, observes)
                        .unwrap_or(Postcondition::Inconclusive {
                            reason: "approved_predicate_unavailable",
                        })
                };
                return Check {
                    requirement,
                    function,
                    module: *module,
                    condition: condition.clone(),
                    reused: false,
                    composition: None,
                    result,
                };
            }
            Condition::Determined(_) => {
                let (result, used) = determinations.verify(requirement);
                return Check {
                    requirement,
                    function,
                    module: *module,
                    condition: condition.clone(),
                    reused: false,
                    composition: (!used.is_empty()).then_some(composition::Evidence {
                        composed_from: used,
                        inferred_total: Vec::new(),
                    }),
                    result,
                };
            }
            Condition::KeepsFields { keeps_fields } => {
                return Check {
                    requirement,
                    function,
                    module: *module,
                    condition: condition.clone(),
                    reused: false,
                    composition: None,
                    result: if matches_record_frame(candidate, function, keeps_fields)
                        && total(function)
                    {
                        Postcondition::Satisfied
                    } else {
                        verify_record_frame(candidate, function, keeps_fields)
                    },
                };
            }
        };
        let has_baseline = context.baseline(commit).is_ok();
        let key = (commit.clone(), predicate, function);
        let reused = has_baseline && reuse.as_mut().is_some_and(|prior| prior.satisfies(&key));
        let composition_evidence = if !reused && has_baseline {
            composition.prove(context, position, obligation).cloned()
        } else {
            None
        };
        let proved_with_group = in_order
            && has_baseline
            && composition_evidence.is_none()
            && module_groups
                .as_mut()
                .is_some_and(|groups| groups.prove(context, &applicable, position, &composition));
        let result = match context.baseline(commit) {
            Ok(_) if reused || composition_evidence.is_some() || proved_with_group => {
                Postcondition::Satisfied
            }
            Ok(reference) => reference
                .postcondition(candidate, function, predicate)
                .unwrap_or(Postcondition::Inconclusive {
                    reason: "approved_predicate_unavailable",
                }),
            Err(reason) => Postcondition::Inconclusive { reason },
        };
        if matches!(result, Postcondition::Satisfied) {
            composition.record(function, requirement, commit, predicate);
        }
        Check {
            requirement,
            function,
            module: *module,
            condition: condition.clone(),
            reused,
            composition: composition_evidence,
            result,
        }
    };
    let mut prechecked = BTreeMap::new();
    for (position, obligation) in applicable.iter().enumerate() {
        let check = if let Some(check) = prechecked.remove(&position) {
            check
        } else {
            if let Some(dependencies) = prerequisites.get(&position)
                && obligation
                    .predicate()
                    .is_some_and(|(commit, _)| context.baseline(commit).is_ok())
            {
                for &dependency in dependencies {
                    prechecked
                        .entry(dependency)
                        .or_insert_with(|| evaluate(context, dependency, false));
                }
            }
            evaluate(context, position, true)
        };
        let failed = !matches!(check.result, Postcondition::Satisfied);
        checks.push(check);
        if failed && matches!(selection, Selection::StopOnFailure) {
            break;
        }
    }
    checks
}

pub(crate) fn postcondition_summary(checks: &[Check]) -> Value {
    let mut satisfied = 0;
    let mut violated = 0;
    let mut samples = Vec::new();
    for check in checks {
        match check.result {
            Postcondition::Satisfied => {
                satisfied += 1;
                continue;
            }
            Postcondition::Violated { .. } => violated += 1,
            _ => {}
        }
        if samples.len() < 4 {
            samples.push(check);
        }
    }
    json!({"total":checks.len(),"satisfied":satisfied,"violated":violated,
           "unresolved":checks.len()-satisfied-violated,"samples":samples})
}
