//! Restore approved result conditions with bounded edits to current expressions and field associations.
use super::{
    AlignedBase, Check, CheckContext, ModuleRegression, Selection, baseline, check, require,
};
use crate::{
    check::validate,
    diagnostic::Diagnostic,
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{CallArguments, Graph, Id, Node},
    native::equivalence::{Equivalence, byte_update},
};
use serde::Serialize;
use serde_json::json;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

#[derive(Serialize)]
pub(crate) struct Repair {
    requirement: Id,
    reference_commit: String,
    repaired_functions: usize,
    repaired_records: usize,
}

const MAX_EXPRESSION_RESTORATIONS: usize = 8;

#[derive(Serialize)]
pub(crate) struct ExpressionRepair {
    requirement: Id,
    function: Id,
    node: Id,
    candidates: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    public_function: Option<Id>,
}

pub(crate) fn restore_expression(
    path: &Path,
    graph: &mut Graph,
    requirement: Id,
    function: Id,
    commit: &str,
) -> Outcome<Option<ExpressionRepair>> {
    let reference = baseline(path, commit, graph).map_err(|reason| {
        failure(
            "invalid_result_repair_reference",
            requirement,
            format!("could not load the retained result reference: {reason}"),
        )
    })?;
    let approved = local_nodes(&reference.graph, function);
    let local = local_nodes(graph, function);
    let alternatives = local.intersection(&approved).map(|&node| (node, function));
    choose_expression(
        graph,
        &reference.graph,
        requirement,
        function,
        alternatives,
        |trial| {
            reference
                .equivalence(trial, function)
                .map(|(_, result)| result)
        },
    )
}

pub(crate) fn restore_module_expression(
    path: &Path,
    graph: &mut Graph,
    regression: &ModuleRegression,
) -> Outcome<Option<ExpressionRepair>> {
    let ModuleRegression {
        requirement,
        function,
        ref commit,
        ..
    } = *regression;
    let reference = baseline(path, commit, graph).map_err(|reason| {
        failure(
            "invalid_result_repair_reference",
            requirement,
            format!("could not load the retained module result reference: {reason}"),
        )
    })?;
    if graph.tracked_ids.is_none() || reference.historical().tracked_ids.is_none() {
        return Err(failure(
            "invalid_result_repair_reference",
            requirement,
            "module recovery needs a tracked snapshot from the approved lineage",
        ));
    }

    let approved = called_nodes(&reference.graph, function);
    let alternatives = called_nodes(graph, function)
        .into_iter()
        .filter(|(node, owner)| approved.get(node) == Some(owner));
    let Some(mut restored) = choose_expression(
        graph,
        &reference.graph,
        requirement,
        function,
        alternatives,
        |trial| Ok(reference.compare_module_export(trial, function)),
    )?
    else {
        return Ok(None);
    };
    authorize_module_restoration(path, graph, regression, &reference, restored.function)?;
    restored.public_function = Some(function);
    Ok(Some(restored))
}

#[derive(Serialize)]
pub(crate) struct ModuleExpressionRepair {
    reference_commit: String,
    #[serde(flatten)]
    expression: ExpressionRepair,
}

pub(crate) fn restore_independent_module_expressions(
    path: &Path,
    graph: &mut Graph,
    mut regression: ModuleRegression,
) -> Outcome<Vec<ModuleExpressionRepair>> {
    // The permitted operator and literal edits preserve the call graph.
    let effects = EffectIndex::shared(graph, false);
    let mut already_affected = BTreeSet::new();
    let mut repairs = Vec::new();
    loop {
        let Some(expression) = restore_module_expression(path, graph, &regression)? else {
            return Err(failure(
                "no_unique_expression_recovery",
                regression.function,
                "no single expression repair restores the selected public result",
            ));
        };
        let affected = effects.caller_closure([expression.function]);
        if let Some(function) = already_affected.intersection(&affected).next() {
            return Err(failure(
                "overlapping_expression_recovery",
                *function,
                "automatic batch recovery requires disjoint caller sets",
            ));
        }
        already_affected.extend(affected);
        repairs.push(ModuleExpressionRepair {
            reference_commit: regression.commit,
            expression,
        });

        let checks = check(
            &mut CheckContext::new(path, graph, None),
            Selection::ModulesUntilFailure,
        );
        let Err(failed) = require(&checks) else {
            return Ok(repairs);
        };
        regression = checks
            .iter()
            .find_map(Check::module_regression)
            .ok_or(failed)?;
    }
}

fn choose_expression(
    graph: &mut Graph,
    approved: &Graph,
    requirement: Id,
    observed_function: Id,
    nodes: impl Iterator<Item = (Id, Id)>,
    compare: impl Fn(&Graph) -> Outcome<Equivalence>,
) -> Outcome<Option<ExpressionRepair>> {
    let alternatives: Vec<_> = nodes
        .filter_map(|(id, owner)| {
            let replacement = earlier_expression(&graph.nodes[&id], &approved.nodes[&id])?;
            Some((id, owner, replacement))
        })
        .take(MAX_EXPRESSION_RESTORATIONS + 1)
        .collect();
    if alternatives.is_empty() {
        return Ok(None);
    }
    if alternatives.len() > MAX_EXPRESSION_RESTORATIONS {
        return Err(failure(
            "expression_recovery_limit",
            observed_function,
            format!("proof recovery can compare at most {MAX_EXPRESSION_RESTORATIONS} local edits"),
        ));
    }

    let mut trial = graph.clone();
    let mut passing = Vec::new();
    let mut unresolved = Vec::new();
    for (id, _, replacement) in &alternatives {
        let current = trial
            .nodes
            .insert(*id, replacement.clone())
            .expect("candidate is present");
        if validate(&trial).is_ok() {
            match compare(&trial) {
                Ok(Equivalence::Equivalent) => passing.push(*id),
                Ok(Equivalence::Different { .. }) => {}
                _ => unresolved.push(*id),
            }
        }
        trial.nodes.insert(*id, current);
    }
    if passing.is_empty() && unresolved.is_empty() {
        return Ok(None);
    }
    if passing.len() != 1 || !unresolved.is_empty() {
        return Err(expression_repair_diagnostic(
            observed_function,
            passing,
            unresolved,
        ));
    }

    let candidates = alternatives.len();
    let (id, owner, replacement) = alternatives
        .into_iter()
        .find(|(id, _, _)| *id == passing[0])
        .expect("selected expression belongs to the trial set");
    graph.nodes.insert(id, replacement);
    Ok(Some(ExpressionRepair {
        requirement,
        function: owner,
        node: id,
        candidates,
        public_function: None,
    }))
}

fn earlier_expression(current: &Node, previous: &Node) -> Option<Node> {
    match (current, previous) {
        (Node::Binary { op, left, right }, Node::Binary { op: old, .. }) if op != old => {
            Some(Node::Binary {
                op: *old,
                left: *left,
                right: *right,
            })
        }
        (Node::I32 { .. }, Node::I32 { .. })
        | (Node::Bool { .. }, Node::Bool { .. })
        | (Node::Size { .. }, Node::Size { .. })
            if current != previous =>
        {
            Some(previous.clone())
        }
        _ => None,
    }
}

fn called_nodes(graph: &Graph, root: Id) -> BTreeMap<Id, Id> {
    let mut nodes = BTreeMap::new();
    let mut pending = vec![root];
    while let Some(function) = pending.pop() {
        if nodes.contains_key(&function) {
            continue;
        }
        for node in local_nodes(graph, function) {
            if let Node::Call {
                function: callee, ..
            } = graph.nodes[&node]
            {
                pending.push(callee);
            }
            nodes.insert(node, function);
        }
    }
    nodes
}

fn authorize_module_restoration(
    path: &Path,
    graph: &Graph,
    regression: &ModuleRegression,
    reference: &AlignedBase,
    repaired_function: Id,
) -> Outcome<()> {
    let effects = EffectIndex::of(graph, false);
    let affected = effects.caller_closure([repaired_function]);
    // C exports already require membership in a public module.
    let mut uncovered: BTreeSet<_> = graph
        .function_memberships()
        .iter()
        .filter_map(|(&function, member)| member.exported.then_some(function))
        .chain(graph.entry)
        .filter(|function| affected.contains(function))
        .collect();
    remove_covered_exports(graph, &reference.graph, regression.module, &mut uncovered);

    let mut references = BTreeMap::new();
    for node in graph.nodes.values() {
        if uncovered.is_empty() {
            break;
        }
        let Node::Requirement {
            retained: true,
            preserve_result_from: Some(approval),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let [module] = targets.as_slice() else {
            continue;
        };
        if !matches!(&graph.nodes[module], Node::Module { exports, .. }
            if exports.iter().any(|id| uncovered.contains(id)))
        {
            continue;
        }
        let commit = approval.commit().to_ascii_lowercase();
        let approved = if commit == regression.commit {
            Some(reference)
        } else {
            references
                .entry(commit.clone())
                .or_insert_with(|| baseline(path, &commit, graph).ok())
                .as_ref()
        };
        if let Some(approved) = approved
            && approved.historical().tracked_ids.is_some()
        {
            remove_covered_exports(graph, &approved.graph, *module, &mut uncovered);
        }
    }
    if let Some(function) = uncovered.first() {
        return Err(failure(
            "uncovered_recovery_boundary",
            *function,
            "retained module result conditions must cover every affected public function",
        ));
    }
    if let Some(function) = affected
        .into_iter()
        .find(|&function| !effects.is_pure(function))
    {
        return Err(failure(
            "effectful_recovery_path",
            function,
            "module recovery needs pure functions along all affected call paths",
        ));
    }
    Ok(())
}

fn remove_covered_exports(
    graph: &Graph,
    approved: &Graph,
    module: Id,
    uncovered: &mut BTreeSet<Id>,
) {
    let (
        Some(Node::Module { exports, .. }),
        Some(Node::Module {
            exports: historical,
            ..
        }),
    ) = (graph.nodes.get(&module), approved.nodes.get(&module))
    else {
        return;
    };
    let current: BTreeSet<_> = exports.iter().collect();
    for function in historical {
        if current.contains(function) {
            uncovered.remove(function);
        }
    }
}

fn expression_repair_diagnostic(
    function: Id,
    passing: Vec<Id>,
    unresolved: Vec<Id>,
) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new(
        "no_unique_expression_recovery",
        function,
        "the retained proof did not establish a single local restoration",
    );
    diagnostic.result_equivalence =
        Some(Box::new(json!({"passing":passing,"unresolved":unresolved})));
    vec![diagnostic]
}

fn local_nodes(graph: &Graph, function: Id) -> BTreeSet<Id> {
    let mut nodes = BTreeSet::new();
    let mut pending = vec![function];
    while let Some(id) = pending.pop() {
        if nodes.insert(id) {
            graph.nodes[&id].children(|child, _| pending.push(child));
        }
    }
    nodes
}

pub(crate) fn restore_fields(
    path: &Path,
    graph: &mut Graph,
    requirement: Id,
    reference_commit: &str,
) -> Outcome<Repair> {
    validate(graph)?;
    let Some(contract) = graph.nodes.get(&requirement).filter(|node| {
        matches!(node, Node::Requirement { retained: true, preserve_result_from: Some(approval), .. }
                 if matches!(approval.as_ref(), crate::model::ApprovedResult::Whole(_)))
    }) else {
        return Err(failure(
            "expected_result_equivalence",
            requirement,
            "select a retained equivalence requirement for the whole result",
        ));
    };
    let reference = baseline(path, reference_commit, graph).map_err(|reason| {
        failure(
            "invalid_result_repair_reference",
            requirement,
            format!("select an exact, approved Git commit: {reason}"),
        )
    })?;
    if graph.tracked_ids.is_none()
        || reference.historical().tracked_ids.is_none()
        || reference.graph.nodes.get(&requirement) != Some(contract)
    {
        return Err(failure(
            "invalid_result_repair_reference",
            requirement,
            "select a tracked snapshot from the same lineage with the same retained condition",
        ));
    }

    let failures: Vec<_> = check(
        &mut CheckContext::new(path, graph, None),
        Selection::Requirement(requirement),
    )
    .into_iter()
    .filter(|check| !matches!(check.result, Equivalence::Equivalent))
    .collect();
    if failures.is_empty() {
        return Err(failure(
            "no_result_regression",
            requirement,
            "the selected result condition already passes",
        ));
    }

    if let Some(blocked) = failures
        .iter()
        .find(|failure| !matches!(failure.result, Equivalence::Different { .. }))
    {
        return Err(vec![
            blocked
                .diagnostic()
                .expect("unresolved proof has a diagnostic"),
        ]);
    }

    let mut replacements = BTreeMap::new();
    for failure in &failures {
        let function = failure
            .function
            .expect("confirmed difference has a function");
        let mut alternatives = candidates(graph, &reference.graph, function).into_iter();
        match (alternatives.next(), alternatives.next()) {
            (Some((id, node)), None) => {
                replacements.insert(id, node);
            }
            (Some((first, _)), Some((second, _))) => {
                return Err(unresolved(failure, &[first, second]));
            }
            // Another protected function may be its callee. Full verification of the
            // proposed revision decides whether the local restorations cover every failure.
            (None, _) => {}
        }
    }
    if replacements.is_empty() {
        return Err(unresolved(&failures[0], &[]));
    }
    let receipt = Repair {
        requirement,
        reference_commit: reference_commit.to_ascii_lowercase(),
        repaired_functions: failures.len(),
        repaired_records: replacements.len(),
    };

    let mut trial = graph.clone();
    trial.nodes.extend(replacements);
    validate(&trial)?;
    *graph = trial;
    Ok(receipt)
}

fn unresolved(failure: &super::Check, candidates: &[Id]) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new(
        "no_unique_result_repair",
        failure.function,
        "the failing function needs one confirmed prior record association at the same call",
    );
    diagnostic.result_equivalence = Some(Box::new(json!({
        "check":failure, "candidate_records":candidates
    })));
    vec![diagnostic]
}

/// Follow the same argument binding across snapshots. Ordinary calls can
/// restore a direct record argument, and byte updates their direct result.
fn candidates(graph: &Graph, reference: &Graph, function: Id) -> BTreeMap<Id, Node> {
    let previous: BTreeSet<_> = local_calls(reference, function).collect();
    let mut repairs = BTreeMap::new();
    for call in local_calls(graph, function) {
        if !previous.contains(&call) {
            continue;
        }
        let Node::Call { function, args } = &graph.nodes[&call] else {
            unreachable!("local calls are call nodes");
        };
        let Node::Call {
            function: old_function,
            args: old_args,
        } = &reference.nodes[&call]
        else {
            unreachable!("previous calls are call nodes");
        };
        if function != old_function {
            continue;
        }
        let (Some(here), Some(before)) =
            (graph.call_arguments(call), reference.call_arguments(call))
        else {
            continue;
        };
        let argument_slots = match (args, old_args) {
            (CallArguments::Positional(_), CallArguments::Positional(_)) => None,
            _ => {
                let (Node::Function { params: here, .. }, Node::Function { params: before, .. }) =
                    (&graph.nodes[function], &reference.nodes[function])
                else {
                    unreachable!("checked callee");
                };
                let old: BTreeMap<_, _> = before
                    .iter()
                    .enumerate()
                    .map(|(slot, &id)| (id, slot))
                    .collect();
                Some(
                    here.iter()
                        .map(|id| old.get(id).copied())
                        .collect::<Vec<_>>(),
                )
            }
        };
        for (slot, &id) in here.iter().enumerate() {
            let previous = argument_slots
                .as_ref()
                .map_or(Some(slot), |slots| slots[slot]);
            if previous.and_then(|slot| before.get(slot)) == Some(&id)
                && let Some(repaired) = association(&graph.nodes[&id], &reference.nodes[&id])
            {
                repairs.insert(id, repaired);
            }
        }
    }
    if let Some((id, repaired)) = byte_update_result(graph, reference, function) {
        repairs.insert(id, repaired);
    }
    repairs
}

fn byte_update_result(graph: &Graph, reference: &Graph, function: Id) -> Option<(Id, Node)> {
    let current = byte_update(graph, function)?;
    let previous = byte_update(reference, function)?;
    if current.call != previous.call || current.step.function != previous.step.function {
        return None;
    }
    let Node::Function { result, .. } = graph.nodes.get(&current.step.function)? else {
        return None;
    };
    let Node::Function {
        result: approved, ..
    } = reference.nodes.get(&previous.step.function)?
    else {
        return None;
    };
    if result != approved {
        return None;
    }
    association(graph.nodes.get(result)?, reference.nodes.get(approved)?)
        .map(|repaired| (*result, repaired))
}

fn local_calls(graph: &Graph, function: Id) -> impl Iterator<Item = Id> + '_ {
    local_nodes(graph, function)
        .into_iter()
        .filter(|id| matches!(&graph.nodes[id], Node::Call { .. }))
}

fn association(current: &Node, previous: &Node) -> Option<Node> {
    let (
        Node::RecordValue { record, fields },
        Node::RecordValue {
            record: old_record,
            fields: old_fields,
        },
    ) = (current, previous)
    else {
        return None;
    };
    if record != old_record || fields.len() != old_fields.len() {
        return None;
    }
    let old: BTreeMap<_, _> = old_fields
        .iter()
        .map(|field| (field.value, field.field))
        .collect();
    let mut repaired = fields.clone();
    for field in &mut repaired {
        field.field = *old.get(&field.value)?;
    }
    (repaired != *fields).then_some(Node::RecordValue {
        record: *record,
        fields: repaired,
    })
}
