//! Require the acceptance conditions approved for a release before implementation.
use super::{
    alignment::AlignedBase,
    fields, proofs,
    publication::{VerifierChange, verifier_approved_in_plan},
};
use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node, RequirementChecks},
    native::VerifiedRequirements,
};
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub(crate) const MAX_REQUIREMENT_REVISIONS: usize = 64;

pub(crate) struct PreparedPlan {
    commit: String,
    checks: Vec<PlannedCheck>,
    manual: usize,
    publication_verifier: Option<Id>,
}

#[derive(Default)]
pub(crate) struct Revisions {
    pub(crate) requirements: BTreeSet<Id>,
    pub(super) publication_verifier: Option<Id>,
}

struct PlannedCheck {
    id: Id,
    original: Id,
    kinds: RequirementChecks,
}

#[derive(PartialEq, Eq)]
struct RetainedChecks<'a> {
    targets: &'a [Id],
    kinds: RequirementChecks,
}

impl<'a> RetainedChecks<'a> {
    fn retained(node: &'a Node) -> Option<Self> {
        let Node::Requirement {
            retained: true,
            targets,
            ..
        } = node
        else {
            return None;
        };
        Some(Self {
            targets,
            kinds: node.requirement_checks()?,
        })
    }
}

pub(crate) fn prepare(commit: String, plan: Graph, candidate: &Graph) -> Outcome<PreparedPlan> {
    validate(&plan)?;
    let plan = AlignedBase::prepare(plan, candidate)?;
    let mut prepared = PreparedPlan {
        commit,
        checks: Vec::new(),
        manual: 0,
        publication_verifier: verifier_approved_in_plan(&plan.graph, candidate),
    };
    let (mut missing, mut revised) = (0, 0);
    let mut items = Vec::new();
    for (&id, requirement) in &plan.graph.nodes {
        let Some(checks) = RetainedChecks::retained(requirement) else {
            continue;
        };
        if !checks.kinds.native() && !checks.kinds.has_saved_condition() {
            prepared.manual += 1;
            continue;
        }
        let current = candidate.nodes.get(&id);
        let reason = match current {
            Some(node) if node != requirement => {
                revised += 1;
                "revised"
            }
            None => {
                missing += 1;
                "missing"
            }
            _ => {
                prepared.checks.push(PlannedCheck {
                    id,
                    original: plan.source_id(id),
                    kinds: checks.kinds,
                });
                continue;
            }
        };
        if items.len() < 4 {
            let mut item = json!({"id":id,"status":reason});
            if let Some(current) = current.filter(|_| reason == "revised") {
                item["changed_fields"] = json!(fields::changed(requirement, current));
            }
            items.push(item);
        }
    }
    let required = prepared.checks.len() + missing + revised;
    if required != 0 && missing == 0 && revised == 0 {
        return Ok(prepared);
    }
    plan.annotate(&mut items);
    let report = json!({"plan_commit":prepared.commit,"required":required,"matched":prepared.checks.len(),
        "satisfied":0,"missing":missing,"revised":revised,"unchecked":0,"manual":prepared.manual,
        "stage":"plan"});
    Err(rejected(report, items, required == 0))
}

impl PreparedPlan {
    pub(crate) fn verify(
        self,
        verified: &VerifiedRequirements,
        proofs: &proofs::Verified,
    ) -> Outcome<Value> {
        let mut unchecked = 0;
        let mut items = Vec::new();
        for check in &self.checks {
            if (check.kinds.native() && verified.native.binary_search(&check.id).is_err())
                || (check.kinds.structural()
                    && verified.structural.binary_search(&check.id).is_err())
                || (check.kinds.result_equivalence
                    && proofs
                        .verified_result_equivalence
                        .binary_search(&check.id)
                        .is_err())
                || (check.kinds.postcondition.is_some()
                    && proofs
                        .verified_postconditions
                        .binary_search(&check.id)
                        .is_err())
            {
                unchecked += 1;
                if items.len() < 4 {
                    let mut row = json!({"id":check.id,"status":"unchecked"});
                    if check.id != check.original {
                        row["base_id"] = json!(check.original);
                    }
                    items.push(row);
                }
            }
        }
        let required = self.checks.len();
        let report = json!({"plan_commit":self.commit,"required":required,"matched":required,
            "satisfied":required-unchecked,"missing":0,"revised":0,"unchecked":unchecked,"manual":self.manual,
            "stage":"verification"});
        if unchecked == 0 {
            Ok(report)
        } else {
            Err(rejected(report, items, false))
        }
    }
}

fn rejected(mut report: Value, items: Vec<Value>, empty: bool) -> crate::kernel::Failure {
    report["items"] = json!(items);
    let (code, message) = if empty {
        (
            "no_planned_requirements",
            "the approved plan needs at least one retained acceptance condition",
        )
    } else {
        (
            "planned_requirements_unmet",
            "the proposed release did not retain and satisfy every planned condition",
        )
    };
    let mut diagnostics = failure(code, None, message);
    diagnostics[0].planned_requirements = Some(Box::new(report));
    diagnostics
}

pub(super) fn select_revisions(
    previous: &Graph,
    candidate: &Graph,
    verifier_change: Option<VerifierChange>,
    plan: Option<&PreparedPlan>,
    explicit: &BTreeSet<Id>,
    target: Option<Id>,
) -> Outcome<Revisions> {
    let changed_verifier = verifier_change
        .filter(|change| change.requirement == change.candidate_requirement)
        .map(|change| change.requirement);
    let revisions = if let Some(target) = target {
        let selected: BTreeSet<_> = previous
            .nodes
            .iter()
            .filter_map(|(&id, node)| {
                let prior = RetainedChecks::retained(node)?;
                (prior.targets == [target]
                    && (Some(id) == changed_verifier || Some(node) != candidate.nodes.get(&id)))
                .then_some(id)
            })
            .collect();
        if selected.is_empty() {
            return Err(failure(
                "invalid_requirement_revision",
                target,
                "the approved plan has no changed retained requirements for this target",
            ));
        }
        selected
    } else {
        explicit.clone()
    };

    let mut approved = Revisions::default();
    for id in revisions {
        let old = previous.nodes.get(&id);
        let new = candidate.nodes.get(&id);
        let prior = old.and_then(RetainedChecks::retained);
        let selected_verifier = changed_verifier == Some(id);
        if !plan.is_some_and(|plan| {
            plan.checks
                .binary_search_by_key(&id, |check| check.id)
                .is_ok()
        }) || (old == new && !selected_verifier)
            || prior.is_none()
            || prior != new.and_then(RetainedChecks::retained)
        {
            return Err(failure(
                "invalid_requirement_revision",
                id,
                "select a changed retained requirement with the same targets and check kinds and a verified replacement in the approved plan",
            ));
        }
        if selected_verifier {
            if !plan.is_some_and(|plan| plan.publication_verifier == Some(id)) {
                return Err(failure(
                    "unapproved_output_verifier",
                    id,
                    "select a plan with the same output verifier implementation and argument bindings as the candidate",
                ));
            }
            approved.publication_verifier = Some(id);
        } else {
            approved.requirements.insert(id);
        }
    }
    Ok(approved)
}
