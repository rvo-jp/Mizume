//! Compare one stable field of an approved public return record.
use super::{
    Equivalence, Purpose, check_public, compare_scalar, confirm_difference, projected_fold, replay,
    smt,
};
use crate::{
    check::field_projection,
    kernel::Outcome,
    model::{Graph, Id, ReturnValue, Type},
};

pub(crate) fn compare_field(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    field: Id,
) -> Outcome<Equivalence> {
    check_public(prior, candidate, target)?;
    let missing_field = |side| Equivalence::Unsupported {
        side,
        node: field,
        reason: "result_field_unavailable",
    };
    let Some((Type::Record(before_record), ty)) = field_projection(prior, target, field) else {
        return Ok(missing_field("baseline"));
    };
    let Some((Type::Record(after_record), candidate_type)) =
        field_projection(candidate, target, field)
    else {
        return Ok(missing_field("candidate"));
    };
    if ty != candidate_type {
        return Ok(Equivalence::Unsupported {
            side: "candidate",
            node: field,
            reason: "result_field_type_changed",
        });
    }
    let model = match (
        projected_fold::Projection::recognize(prior, target, Some(field)),
        projected_fold::Projection::recognize(candidate, target, Some(field)),
    ) {
        (Some(a), Some(b)) => projected_fold::compare((prior, a), (candidate, b)),
        _ => compare_scalar(
            (prior, target),
            (candidate, target),
            smt::Domain::All,
            Purpose::Verification,
            Some((field, ty)),
        ),
    };
    Ok(confirm_difference(model, |inputs, before, after| {
        let observed = |graph, record, value: &ReturnValue| {
            let ReturnValue::Scalar(value) = *value else {
                return false;
            };
            replay(
                graph,
                target,
                inputs,
                &ReturnValue::Record {
                    record,
                    fields: [(field, value.into())].into(),
                },
            )
        };
        observed(prior, before_record, before) && observed(candidate, after_record, after)
    }))
}
