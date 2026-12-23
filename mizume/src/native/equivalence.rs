//! Compare exact return values of an explicitly selected pure public function.
mod byte_fold;
mod field;
pub(crate) use crate::check::byte_report::byte_update;
pub(crate) use field::compare_field;
mod integer_holes;
mod postcondition;
mod projected_fold;
pub(crate) mod proof_receipt;
mod report_composition;
mod shape;

pub(crate) use integer_holes::{Assignment, MAX_HOLES, fit_integer_holes};
pub(crate) use postcondition::{
    DeterminationVerifier, Postcondition, matches_record_frame, proves_postcondition_group,
    verify_pinned_postcondition, verify_postcondition, verify_record_frame,
};
pub(crate) use smt::AbstractCaller;
mod smt;
mod solver;

use crate::{
    check::field_projection,
    diagnostic::Execution,
    kernel::{Outcome, failure},
    model::{DomainCompatibility, DomainDirection, Graph, Id, Input, Node, ReturnValue, Type},
    native::run_function_examples,
};
use serde::Serialize;
use solver::Purpose;
use std::collections::BTreeSet;

#[derive(Clone, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub(crate) enum Equivalence {
    Equivalent,
    Different {
        inputs: Vec<Input>,
        baseline_result: ReturnValue,
        candidate_result: ReturnValue,
    },
    Unsupported {
        side: &'static str,
        node: Id,
        reason: &'static str,
    },
    Inconclusive {
        reason: &'static str,
    },
}

pub(crate) fn compare(prior: &Graph, candidate: &Graph, target: Id) -> Outcome<Equivalence> {
    check_public(prior, candidate, target)?;
    Ok(compare_results(prior, candidate, target))
}

fn check_public(prior: &Graph, candidate: &Graph, target: Id) -> Outcome<()> {
    if !is_public_function(prior, target) || !is_public_function(candidate, target) {
        return Err(failure(
            "invalid_equivalence_target",
            target,
            "select the same public SPG function in both snapshots",
        ));
    }
    Ok(())
}

pub(crate) const SCALAR_GROUP_SIZE: usize = 64;

/// Prove all unary i32 boundaries together. An unresolved group leaves each comparison to its caller.
pub(crate) fn proves_scalar_group(prior: &Graph, candidate: &Graph, targets: &[Id]) -> bool {
    use shape::{Boundary, ValueShape};
    let signature = Boundary {
        params: vec![ValueShape::Scalar(Type::I32)],
        returns: ValueShape::Scalar(Type::I32),
        choices: Default::default(),
    };
    match smt::scalar_group_query(prior, candidate, targets, &signature) {
        Ok(None) => true,
        Ok(Some((query, strategy))) => matches!(
            solver::solve(query, &signature, &[], strategy, Purpose::Verification),
            Ok(None)
        ),
        Err(_) => false,
    }
}

/// A passing shared proof establishes every selected record field. A failed
/// attempt leaves each field to its normal comparison and native witness.
pub(crate) fn proves_field_group(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    fields: &BTreeSet<Id>,
) -> bool {
    is_public_function(prior, target)
        && is_public_function(candidate, target)
        && projected_fold::prove_fields(prior, candidate, target, fields).is_some()
}

pub(crate) fn compare_domain(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    spec: &DomainCompatibility,
) -> Outcome<Equivalence> {
    check_public(prior, candidate, target)?;
    let accept = spec.accept;
    let prior_shape = match field_projection(prior, target, accept) {
        Some((Type::Record(record), Type::Bool)) => prior.record_fields(record).unwrap_or_default(),
        _ => {
            return Err(failure(
                "invalid_domain_field",
                accept,
                "select an approved Boolean acceptance field",
            ));
        }
    };
    let mut fields: BTreeSet<_> = spec
        .fields
        .as_deref()
        .unwrap_or(prior_shape)
        .iter()
        .copied()
        .collect();
    fields.insert(accept);
    for &field in &fields {
        let prior_type = field_projection(prior, target, field).map(|(_, ty)| ty);
        let current_type = field_projection(candidate, target, field).map(|(_, ty)| ty);
        if prior_type.is_none()
            || prior_type != current_type
            || (field == accept && prior_type != Some(Type::Bool))
        {
            return Err(failure(
                "invalid_domain_field",
                field,
                "select stable, same-typed result fields and a Boolean acceptance field",
            ));
        }
    }
    let relation = match spec.direction {
        DomainDirection::Extend => super::affine_fold::Relation::Extend(accept),
        DomainDirection::Restrict => super::affine_fold::Relation::Restrict(accept),
    };
    let view_report = [prior, candidate].into_iter().any(|graph| {
        let Some(Node::Function { returns, .. }) = graph.nodes.get(&target) else {
            return false;
        };
        crate::check::signature_matches(graph, target, *returns, [Type::ByteView].into_iter())
    });
    let proof = if view_report {
        projected_fold::compare_domain(prior, candidate, target, &fields, relation)
    } else {
        compare_scalar_domain(prior, candidate, target, &fields, spec)
    };
    Ok(confirm_difference(proof, |input, before, after| {
        replay(prior, target, input, before) && replay(candidate, target, input, after)
    }))
}

fn compare_scalar_domain(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    fields: &BTreeSet<Id>,
    spec: &DomainCompatibility,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    let boundary = |graph, side| {
        let mut signature = shape::Boundary::for_function(graph, target)
            .map_err(|issue| unsupported(side, issue))?;
        let shape::ValueShape::Record {
            fields: observed, ..
        } = &mut signature.returns
        else {
            unreachable!("accepted-domain targets are already checked record functions");
        };
        observed.retain(|field, _| fields.contains(field));
        Ok(signature)
    };
    let before = boundary(prior, "baseline")?;
    let after = boundary(candidate, "candidate")?;
    if before.params != after.params || before.choices != after.choices {
        return Err(Equivalence::Unsupported {
            side: "candidate",
            reason: "different_signature",
            node: target,
        });
    }
    let Some((query, plan)) = smt::domain_query(
        (prior, target, &before),
        (candidate, target, &after),
        spec.accept,
        spec.direction,
    )
    .map_err(|(side, issue)| unsupported(side, issue))?
    else {
        return Ok(None);
    };
    solver::solve(
        query,
        &before,
        &[(smt::BEFORE, &before.returns), (smt::AFTER, &after.returns)],
        plan,
        Purpose::Verification,
    )
    .map_err(|reason| Equivalence::Inconclusive { reason })
}

/// Compare returns after the caller has established the function's scope.
pub(crate) fn compare_results(prior: &Graph, candidate: &Graph, target: Id) -> Equivalence {
    confirm_difference(
        comparison(prior, candidate, target),
        |inputs, before, after| {
            replay(prior, target, inputs, before) && replay(candidate, target, inputs, after)
        },
    )
}

fn confirm_difference(
    result: Result<Option<solver::Counterexample>, Equivalence>,
    confirmed: impl Fn(&[Input], &ReturnValue, &ReturnValue) -> bool,
) -> Equivalence {
    match result {
        Ok(None) => Equivalence::Equivalent,
        Ok(Some(model)) => {
            let [before, after]: [ReturnValue; 2] =
                model.outputs.try_into().expect("two requested outputs");
            if before != after && confirmed(&model.inputs, &before, &after) {
                Equivalence::Different {
                    inputs: model.inputs,
                    baseline_result: before,
                    candidate_result: after,
                }
            } else {
                Equivalence::Inconclusive {
                    reason: "native_witness_not_confirmed",
                }
            }
        }
        Err(result) => result,
    }
}

/// A positional proof may justify reusing callers only while the positions
/// refer to the same formals, including callers bound by identity.
pub(crate) fn proves_same_result(prior: &Graph, candidate: &Graph, target: Id) -> bool {
    let (Some(Node::Function { params: before, .. }), Some(Node::Function { params: after, .. })) =
        (prior.nodes.get(&target), candidate.nodes.get(&target))
    else {
        return false;
    };
    before == after && matches!(comparison(prior, candidate, target), Ok(None))
}

/// The file runtime zero-extends each byte. The state remains unconstrained.
pub(super) fn prove_byte_update(
    original: (&Graph, Id),
    replacement: (&Graph, Id),
) -> Result<(), &'static str> {
    match compare_scalar(
        original,
        replacement,
        smt::Domain::BytesAfterSeed,
        Purpose::FoldPlanning,
        None,
    ) {
        Ok(None) => Ok(()),
        Ok(Some(_)) => Err("different_result"),
        Err(Equivalence::Unsupported { reason, .. } | Equivalence::Inconclusive { reason }) => {
            Err(reason)
        }
        Err(_) => unreachable!("scalar comparison returns a model or a proof issue"),
    }
}

pub(super) fn prove_modular_byte_update(
    graph: &Graph,
    function: Id,
    derive_multiplier: bool,
) -> Result<bool, &'static str> {
    prove_condition(graph, function, Purpose::FoldPlanning, |signature| {
        smt::modular_byte_query(graph, function, signature, derive_multiplier)
    })
}

pub(super) fn prove_record_byte_update(
    graph: &Graph,
    function: Id,
    record: Id,
    mode: &[Id],
) -> Result<bool, &'static str> {
    prove_condition(graph, function, Purpose::FoldPlanning, |signature| {
        smt::record_byte_query(graph, function, record, signature, mode, None)
    })
}

pub(super) fn proves_mode_reset(
    graph: &Graph,
    function: Id,
    record: Id,
    mode: &[Id],
    reset: Id,
) -> bool {
    matches!(
        prove_condition(graph, function, Purpose::FoldPlanning, |signature| {
            smt::record_byte_query(graph, function, record, signature, mode, Some(reset))
        }),
        Ok(true)
    )
}

/// An affine table is its value at zero XOR the columns selected by its index.
/// Check every entry before replacing the lookup with this representation.
pub(super) fn affine_table_columns(table: &[i32]) -> Option<Vec<u32>> {
    if !table.len().is_power_of_two() {
        return None;
    }
    let baseline = table[0] as u32;
    let columns: Vec<_> = (0..table.len().trailing_zeros())
        .map(|bit| table[1usize << bit] as u32 ^ baseline)
        .collect();
    table
        .iter()
        .enumerate()
        .all(|(index, &expected)| {
            let mut found = baseline;
            for (bit, &column) in columns.iter().enumerate() {
                if index & (1 << bit) != 0 {
                    found ^= column;
                }
            }
            found == expected as u32
        })
        .then_some(columns)
}

fn prove_condition(
    graph: &Graph,
    function: Id,
    purpose: Purpose,
    condition: impl FnOnce(&shape::Boundary) -> smt::Lowered<(String, solver::Strategy)>,
) -> Result<bool, &'static str> {
    let signature = shape::Boundary::for_function(graph, function).map_err(|issue| issue.reason)?;
    let (query, strategy) = condition(&signature).map_err(|issue| issue.reason)?;
    let counterexample = solver::solve(
        query,
        &signature,
        &[
            (smt::BEFORE, &signature.returns),
            (smt::AFTER, &signature.returns),
        ],
        strategy,
        purpose,
    )?;
    Ok(counterexample.is_none())
}

fn comparison(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    if let Some(proof) = compare_view_report(prior, candidate, target, None) {
        return proof;
    }
    use byte_fold::composition;
    match (composition(prior, target), composition(candidate, target)) {
        (Some(before), Some(after)) => {
            compare_byte_walks((prior, &before), (candidate, &after), target)
        }
        (before, after) if before.is_some() || after.is_some() => Err(Equivalence::Unsupported {
            side: if before.is_some() {
                "candidate"
            } else {
                "baseline"
            },
            node: target,
            reason: "byte_traversal_not_supported",
        }),
        _ => compare_scalar(
            (prior, target),
            (candidate, target),
            smt::Domain::All,
            Purpose::Verification,
            None,
        ),
    }
}

fn compare_view_report(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    field: Option<(Id, Type)>,
) -> Option<Result<Option<solver::Counterexample>, Equivalence>> {
    let selected = field.map(|(id, _)| id);
    let affine = projected_fold::Projection::recognize(prior, target, selected)
        .zip(projected_fold::Projection::recognize(
            candidate, target, selected,
        ))
        .map(|(before, after)| projected_fold::compare((prior, before), (candidate, after)));
    if matches!(affine, Some(Ok(_))) {
        return affine;
    }
    match report_composition::prove(prior, candidate, target, field) {
        Some(Ok(())) => Some(Ok(None)),
        result => affine.or_else(|| result.map(|proof| proof.map(|()| None))),
    }
}

fn compare_byte_walks(
    (prior, before): (&Graph, &byte_fold::Composition),
    (candidate, after): (&Graph, &byte_fold::Composition),
    target: Id,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    if before.parameters != after.parameters
        || shape::ValueShape::for_type(prior, before.state)
            != shape::ValueShape::for_type(candidate, after.state)
    {
        return Err(Equivalence::Unsupported {
            side: "candidate",
            node: target,
            reason: "different_signature",
        });
    }
    let order = |walk: &byte_fold::Composition| {
        walk.segments
            .iter()
            .map(|segment| segment.input)
            .collect::<Vec<_>>()
    };
    let compare_steps = |old: smt::ComparisonFunction<'_>, new: smt::ComparisonFunction<'_>| {
        compare_scalar(
            old,
            new,
            smt::Domain::BytesAfterSeed,
            Purpose::Verification,
            None,
        )
        .map_err(|issue| remap_scratch_issue(issue, prior, candidate, target))
    };
    if let Some(positions) = byte_fold::distinguishing_inputs(&order(before), &order(after)) {
        let exhausted = |_| Equivalence::Inconclusive {
            reason: "sample_graph_allocation_failed",
        };
        let (old_sample, old) =
            byte_fold::single_byte_sample(prior, before, &positions).map_err(exhausted)?;
        let (new_sample, new) =
            byte_fold::single_byte_sample(candidate, after, &positions).map_err(exhausted)?;
        let sample = compare_steps((&old_sample, old).into(), (&new_sample, new).into())?;
        return match sample {
            Some(model) => byte_witness(model, before.parameters, &positions).map(Some),
            None => Err(Equivalence::Unsupported {
                side: "candidate",
                node: target,
                reason: "different_byte_walk_order",
            }),
        };
    }
    let mut checked = BTreeSet::new();
    for (left, right) in before.segments.iter().zip(&after.segments) {
        if !checked.insert((left.step, right.step)) {
            continue;
        }
        // Each equal step implies equality over the complete view by induction.
        // Distinct views can be empty independently, so a one-byte difference
        // in this view is reachable with the original initial state.
        if let Some(model) =
            compare_steps((prior, left.step).into(), (candidate, right.step).into())?
        {
            return byte_witness(model, before.parameters, &[left.input]).map(Some);
        }
    }
    Ok(None)
}

fn byte_witness(
    mut model: solver::Counterexample,
    parameters: usize,
    positions: &[usize],
) -> Result<solver::Counterexample, Equivalence> {
    let invalid = || Equivalence::Inconclusive {
        reason: "unexpected_solver_model",
    };
    let Some((seed, bytes)) = model.inputs.split_first() else {
        return Err(invalid());
    };
    if bytes.len() != positions.len() {
        return Err(invalid());
    }
    let mut inputs = vec![Input::Bytes(Default::default()); parameters];
    inputs[0] = seed.clone();
    for (&position, input) in positions.iter().zip(bytes) {
        let Input::I32(value) = input else {
            return Err(invalid());
        };
        let byte = u8::try_from(*value).map_err(|_| invalid())?;
        inputs[position] = Input::Bytes([byte].into());
    }
    model.inputs = inputs;
    Ok(model)
}

fn compare_scalar<'a>(
    prior: impl Into<smt::ComparisonFunction<'a>>,
    candidate: impl Into<smt::ComparisonFunction<'a>>,
    domain: smt::Domain,
    purpose: Purpose,
    selected: Option<(Id, Type)>,
) -> Result<Option<solver::Counterexample>, Equivalence> {
    let prior = prior.into();
    let candidate = candidate.into();
    let baseline = match prior.boundary() {
        Ok(signature) => signature,
        Err(issue) => return Err(unsupported("baseline", issue)),
    };
    let mut signature = match candidate.boundary() {
        Ok(signature) => signature,
        Err(issue) => return Err(unsupported("candidate", issue)),
    };
    if baseline.params != signature.params
        || baseline.choices != signature.choices
        || (selected.is_none() && baseline.returns != signature.returns)
    {
        return Err(Equivalence::Unsupported {
            side: "candidate",
            reason: "different_signature",
            node: candidate.id,
        });
    }
    if let Some((_, ty)) = selected {
        signature.returns = shape::ValueShape::Scalar(ty);
    }
    let (query, strategy) = match smt::query(
        prior,
        candidate,
        &signature,
        domain,
        selected.map(|(field, _)| field),
    ) {
        Ok(Some(query)) => query,
        Ok(None) => return Ok(None),
        Err((side, issue)) => return Err(unsupported(side, issue)),
    };
    solver::solve(
        query,
        &signature,
        &[
            (smt::BEFORE, &signature.returns),
            (smt::AFTER, &signature.returns),
        ],
        strategy,
        purpose,
    )
    .map_err(|reason| Equivalence::Inconclusive { reason })
}

pub(crate) fn supports_scalar_comparison(graph: &Graph, function: Id) -> bool {
    smt::can_lower_function(graph, function)
}

pub(crate) struct CandidateWitness {
    pub inputs: Vec<Input>,
    pub outputs: Vec<ReturnValue>,
    pub max_remaining: usize,
}

pub(crate) enum CandidateDistinction {
    Witness(CandidateWitness),
    Equivalent,
}

/// Find an observation that separates several proposed implementations at once.
pub(crate) fn separate_candidates(
    graph: &Graph,
    candidates: &[Id],
) -> Option<CandidateDistinction> {
    let count = candidates.len();
    if !(3..=8).contains(&count) {
        return None;
    }
    let signature = shape::Boundary::for_function(graph, candidates[0]).ok()?;
    if candidates[1..].iter().any(|&id| {
        !shape::Boundary::for_function(graph, id).is_ok_and(|boundary| boundary == signature)
    }) {
        return None;
    }
    let names: Vec<_> = (0..count).map(|index| format!("output{index}")).collect();
    let outputs: Vec<_> = names
        .iter()
        .map(|name| (name.as_str(), &signature.returns))
        .collect();
    let (query, strategy) = smt::split_candidates(graph, candidates, &signature, &names).ok()?;
    let minimum = if matches!(
        signature.returns,
        shape::ValueShape::Scalar(crate::model::Type::Bool)
    ) {
        count.div_ceil(2)
    } else {
        1
    };
    // Try the best possible division, a half-size limit, then any real split.
    // These are per-query bounds. Unsupported or inconclusive solving preserves ambiguity.
    let limits = BTreeSet::from([minimum, count.div_ceil(2), count - 1]);
    for limit in limits {
        let mut bounded = query.clone();
        smt::group_limit(&mut bounded, count, limit);
        let model = match solver::solve(
            bounded,
            &signature,
            &outputs,
            strategy,
            Purpose::Verification,
        ) {
            Ok(Some(model)) => model,
            Ok(None) if limit == count - 1 => return Some(CandidateDistinction::Equivalent),
            Ok(None) | Err(_) => continue,
        };
        let largest = model
            .outputs
            .iter()
            .map(|result| {
                model
                    .outputs
                    .iter()
                    .filter(|other| *other == result)
                    .count()
            })
            .max()?;
        if largest > limit {
            return None;
        }
        let targets: Vec<_> = candidates.iter().map(|&function| [function]).collect();
        let examples: Vec<_> = candidates
            .iter()
            .zip(&targets)
            .zip(&model.outputs)
            .map(|((&id, target), result)| (id, target.as_slice(), model.inputs.as_slice(), result))
            .collect();
        return run_function_examples(graph, None, &examples, None)
            .is_ok_and(|checks| checks.len() == count && checks.iter().all(|check| check.passed))
            .then_some(CandidateDistinction::Witness(CandidateWitness {
                inputs: model.inputs,
                outputs: model.outputs,
                max_remaining: largest,
            }));
    }
    None
}

fn is_public_function(graph: &Graph, id: Id) -> bool {
    graph
        .function_memberships()
        .get(&id)
        .is_some_and(|entry| entry.exported)
}

fn remap_scratch_issue(
    mut issue: Equivalence,
    prior: &Graph,
    candidate: &Graph,
    target: Id,
) -> Equivalence {
    if let Equivalence::Unsupported { side, node, .. } = &mut issue {
        let original = if *side == "baseline" {
            prior
        } else {
            candidate
        };
        if !original.nodes.contains_key(node) {
            *node = target;
        }
    }
    issue
}

fn unsupported(side: &'static str, issue: smt::Unsupported) -> Equivalence {
    Equivalence::Unsupported {
        side,
        node: issue.node,
        reason: issue.reason,
    }
}

fn replay(graph: &Graph, target: Id, inputs: &[Input], expected: &ReturnValue) -> bool {
    replay_examples(graph, &[(target, &[target], inputs, expected)])
}

fn replay_examples(graph: &Graph, examples: &[super::returns::Example<'_>]) -> bool {
    run_function_examples(graph, None, examples, None).is_ok_and(|results| {
        results.len() == examples.len()
            && results.iter().all(|check| {
                check.passed && matches!(check.result.execution, Execution::Exited { code: 0 })
            })
    })
}

#[cfg(test)]
mod tests {
    use super::affine_table_columns;

    #[test]
    fn compact_table_requires_every_entry_to_follow_the_xor_basis() {
        let base = 0x9876_5432u32;
        let columns = [1, 0x8000_0000, 0x4321_0000];
        let mut table = Vec::new();
        for index in 0..8 {
            let mut value = base;
            for (bit, column) in columns.into_iter().enumerate() {
                if index & (1 << bit) != 0 {
                    value ^= column;
                }
            }
            table.push(value as i32);
        }
        assert_eq!(
            affine_table_columns(&table).as_deref(),
            Some(columns.as_slice())
        );
        table[7] ^= 1;
        assert_eq!(affine_table_columns(&table), None);
        assert_eq!(affine_table_columns(&table[..7]), None);
        assert_eq!(affine_table_columns(&[]), None);
    }
}
