//! Require the acceptance conditions approved for a release before implementation.
use super::{alignment::AlignedBase, fields};
use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{Graph, Node},
    native::VerifiedRequirements,
};
use serde_json::{Value, json};

pub(crate) fn require(
    commit: String,
    plan: Graph,
    candidate: &Graph,
    verified: &VerifiedRequirements,
) -> Outcome<Value> {
    validate(&plan)?;
    let plan = AlignedBase::prepare(plan, candidate)?;
    let (mut required, mut satisfied, mut manual) = (0, 0, 0);
    let (mut missing, mut revised, mut unchecked) = (0, 0, 0);
    let mut items = Vec::new();
    for (&id, requirement) in &plan.graph.nodes {
        let Node::Requirement {
            retained: true,
            exit_code,
            expected_result,
            delegation,
            allowed_file_effects,
            file_read_limits,
            ..
        } = requirement
        else {
            continue;
        };
        let native = exit_code.is_some() || expected_result.is_some();
        let structural =
            delegation.is_some() || allowed_file_effects.is_some() || file_read_limits.is_some();
        if !native && !structural {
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
            _ if (native && verified.native.binary_search(&id).is_err())
                || (structural && verified.structural.binary_search(&id).is_err()) =>
            {
                unchecked += 1;
                "unchecked"
            }
            _ => {
                satisfied += 1;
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
        return Ok(report);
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
