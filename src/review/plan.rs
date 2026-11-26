//! Require the acceptance conditions approved for a release before implementation.
use super::{alignment::AlignedBase, fields, proofs};
use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    native::VerifiedRequirements,
};
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub(crate) const MAX_REQUIREMENT_REVISIONS: usize = 64;

pub(crate) struct PreparedPlan {
    commit: String,
    checks: Vec<PlannedCheck>,
    manual: usize,
}

struct PlannedCheck {
    id: Id,
    original: Id,
    native: bool,
    structural: bool,
    result_equivalence: bool,
    postcondition: bool,
}

#[derive(PartialEq, Eq)]
struct Checks<'a> {
    targets: &'a [Id],
    exit: bool,
    returns: bool,
    delegation: bool,
    file_effects: bool,
    read_limits: bool,
    call_scope: bool,
    parameter_flow: bool,
    result_equivalence: bool,
    postcondition: bool,
}

impl<'a> Checks<'a> {
    fn retained(node: &'a Node) -> Option<Self> {
        let Node::Requirement {
            retained: true,
            targets,
            exit_code,
            expected_result,
            delegation,
            allowed_file_effects,
            file_read_limits,
            forbid_calls,
            parameter_flow,
            preserve_result_from,
            postcondition,
            ..
        } = node
        else {
            return None;
        };
        Some(Self {
            targets,
            exit: exit_code.is_some(),
            returns: expected_result.is_some(),
            delegation: delegation.is_some(),
            file_effects: allowed_file_effects.is_some(),
            read_limits: file_read_limits.is_some(),
            call_scope: forbid_calls.is_some(),
            parameter_flow: parameter_flow.is_some(),
            result_equivalence: preserve_result_from.is_some(),
            postcondition: postcondition.is_some(),
        })
    }

    fn native(&self) -> bool {
        self.exit || self.returns
    }

    fn structural(&self) -> bool {
        self.delegation
            || self.file_effects
            || self.read_limits
            || self.call_scope
            || self.parameter_flow
    }
}

pub(crate) fn prepare(commit: String, plan: Graph, candidate: &Graph) -> Outcome<PreparedPlan> {
    validate(&plan)?;
    let plan = AlignedBase::prepare(plan, candidate)?;
    let mut prepared = PreparedPlan {
        commit,
        checks: Vec::new(),
        manual: 0,
    };
    let (mut missing, mut revised) = (0, 0);
    let mut items = Vec::new();
    for (&id, requirement) in &plan.graph.nodes {
        let Some(checks) = Checks::retained(requirement) else {
            continue;
        };
        if !checks.native()
            && !checks.structural()
            && !checks.result_equivalence
            && !checks.postcondition
        {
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
                    native: checks.native(),
                    structural: checks.structural(),
                    result_equivalence: checks.result_equivalence,
                    postcondition: checks.postcondition,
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
            if (check.native && verified.native.binary_search(&check.id).is_err())
                || (check.structural && verified.structural.binary_search(&check.id).is_err())
                || (check.result_equivalence
                    && proofs
                        .verified_result_equivalence
                        .binary_search(&check.id)
                        .is_err())
                || (check.postcondition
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
    plan: Option<&PreparedPlan>,
    explicit: &BTreeSet<Id>,
    target: Option<Id>,
) -> Outcome<BTreeSet<Id>> {
    let revisions = if let Some(target) = target {
        let selected: BTreeSet<_> = previous
            .nodes
            .iter()
            .filter_map(|(&id, node)| {
                let prior = Checks::retained(node)?;
                (prior.targets == [target] && Some(node) != candidate.nodes.get(&id)).then_some(id)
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

    for &id in &revisions {
        let old = previous.nodes.get(&id);
        let new = candidate.nodes.get(&id);
        let prior = old.and_then(Checks::retained);
        if !plan.is_some_and(|plan| {
            plan.checks
                .binary_search_by_key(&id, |check| check.id)
                .is_ok()
        }) || old == new
            || prior.is_none()
            || prior != new.and_then(Checks::retained)
        {
            return Err(failure(
                "invalid_requirement_revision",
                id,
                "select a changed retained requirement with the same targets and check kinds and a verified replacement in the approved plan",
            ));
        }
    }
    Ok(revisions)
}
