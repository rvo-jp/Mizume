//! Require the acceptance conditions approved for a release before implementation.
use super::{alignment::AlignedBase, fields};
use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    native::VerifiedRequirements,
};
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub(crate) const MAX_REQUIREMENT_REVISIONS: usize = 64;

pub(crate) struct VerifiedPlan {
    pub(crate) receipt: Value,
    confirmed: BTreeSet<Id>,
}

#[derive(PartialEq, Eq)]
struct Checks<'a> {
    targets: &'a [Id],
    exit: bool,
    returns: bool,
    delegation: bool,
    file_effects: bool,
    read_limits: bool,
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
        })
    }

    fn native(&self) -> bool {
        self.exit || self.returns
    }

    fn structural(&self) -> bool {
        self.delegation || self.file_effects || self.read_limits
    }
}

pub(crate) fn require(
    commit: String,
    plan: Graph,
    candidate: &Graph,
    verified: &VerifiedRequirements,
    revisions: &BTreeSet<Id>,
) -> Outcome<VerifiedPlan> {
    validate(&plan)?;
    let plan = AlignedBase::prepare(plan, candidate)?;
    let (mut required, mut satisfied, mut manual) = (0, 0, 0);
    let (mut missing, mut revised, mut unchecked) = (0, 0, 0);
    let mut items = Vec::new();
    let mut confirmed = BTreeSet::new();
    for (&id, requirement) in &plan.graph.nodes {
        let Some(checks) = Checks::retained(requirement) else {
            continue;
        };
        if !checks.native() && !checks.structural() {
            manual += 1;
            continue;
        }
        required += 1;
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
            _ if (checks.native() && verified.native.binary_search(&id).is_err())
                || (checks.structural() && verified.structural.binary_search(&id).is_err()) =>
            {
                unchecked += 1;
                "unchecked"
            }
            _ => {
                satisfied += 1;
                if revisions.contains(&id) {
                    confirmed.insert(id);
                }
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
    let mut report = json!({"plan_commit":commit,"required":required,"satisfied":satisfied,
        "missing":missing,"revised":revised,"unchecked":unchecked,"manual":manual});
    if required != 0 && required == satisfied {
        return Ok(VerifiedPlan {
            receipt: report,
            confirmed,
        });
    }
    plan.annotate(&mut items);
    report["items"] = json!(items);
    let (code, message) = if required == 0 {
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
    Err(diagnostics)
}

pub(super) fn validate_revisions(
    previous: &Graph,
    candidate: &Graph,
    plan: Option<&VerifiedPlan>,
    revisions: &BTreeSet<Id>,
) -> Outcome<()> {
    for &id in revisions {
        let old = previous.nodes.get(&id);
        let new = candidate.nodes.get(&id);
        let prior = old.and_then(Checks::retained);
        if !plan.is_some_and(|plan| plan.confirmed.contains(&id))
            || old == new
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
    Ok(())
}
