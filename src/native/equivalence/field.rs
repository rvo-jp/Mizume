//! Compare one stable field of an approved public return record.
use super::{
    Equivalence, Purpose, check_public, compare_scalar, confirm_difference, projected_fold,
    remap_scratch_issue, replay, smt, solver,
};
use crate::{
    check::field_projection,
    kernel::{Outcome, insert_node},
    model::{Graph, Id, Node, ReturnValue, Type},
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
        _ => compare_scalar_field(prior, candidate, target, field, ty)?,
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
                    fields: [(field, value)].into(),
                },
            )
        };
        observed(prior, before_record, before) && observed(candidate, after_record, after)
    }))
}

fn compare_scalar_field(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    field: Id,
    ty: Type,
) -> Outcome<Result<Option<solver::Counterexample>, Equivalence>> {
    let (before, a) = field_wrapper(prior, target, field, ty)?;
    let (after, b) = field_wrapper(candidate, target, field, ty)?;
    Ok(compare_scalar(
        (&before, a),
        (&after, b),
        smt::Domain::All,
        Purpose::Verification,
    )
    .map_err(|issue| remap_scratch_issue(issue, prior, candidate, target)))
}

fn field_wrapper(graph: &Graph, function: Id, field: Id, ty: Type) -> Outcome<(Graph, Id)> {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a selected public result is a function");
    };
    let mut trial = graph.clone();
    let mut parameters = Vec::with_capacity(params.len());
    let mut args = Vec::with_capacity(params.len());
    for param in params {
        let binding = insert_node(&mut trial, graph.nodes[param].clone())?;
        parameters.push(binding);
        args.push(insert_node(&mut trial, Node::Read { binding })?);
    }
    let value = insert_node(&mut trial, Node::Call { function, args })?;
    let result = insert_node(&mut trial, Node::RecordGet { value, field })?;
    let body = insert_node(&mut trial, Node::Block { statements: vec![] })?;
    let adapter = insert_node(
        &mut trial,
        Node::Function {
            name: "observed_field".into(),
            params: parameters,
            returns: ty,
            body,
            result,
        },
    )?;
    Ok((trial, adapter))
}
