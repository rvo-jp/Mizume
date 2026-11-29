//! Trial historical expressions and C entry bindings against current contracts.
mod coverage;
mod independent;
mod pairs;
use super::{Verification, returns, verify, verify_candidate};
use crate::{
    check::{input_values_compatible, return_value_compatible, signature_matches, validate},
    diagnostic::{
        ArgumentChanges, ArgumentOverride, Diagnostic, DistinguishingExample, DistinguishingInputs,
    },
    identity::keeps_old_numbers,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Literal, Node, ReturnValue, Role, Substitution, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

const MAX_TRIALS: usize = 8;

pub(super) type CheckCandidate<'a> = dyn FnMut(&Graph) -> Outcome<bool> + 'a;

#[derive(Serialize)]
pub(crate) struct Repair {
    reference_revision: u32,
    #[serde(flatten)]
    selection: Selection,
    candidates: usize,
    native_trials: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pair_trials: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    coverage: Option<coverage::Coverage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    retained_example: Option<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    retained_examples: Vec<Id>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ReferenceExample {
    from_requirement: Id,
    expected_result: Option<ReturnValue>,
    statement: Option<String>,
    with_argument: Option<ArgumentOverride>,
    with_arguments: Option<[ArgumentOverride; 2]>,
}

impl ReferenceExample {
    pub(crate) fn derived(&self) -> bool {
        self.with_argument.is_some() || self.with_arguments.is_some()
    }
}

#[derive(Serialize)]
#[serde(untagged)]
enum Selection {
    Single { node: Id },
    Multiple { nodes: Vec<Id> },
}

impl Repair {
    pub(crate) fn nodes(&self) -> &[Id] {
        match &self.selection {
            Selection::Single { node } => std::slice::from_ref(node),
            Selection::Multiple { nodes } => nodes,
        }
    }

    pub(crate) fn record_examples(&mut self, ids: &[Id]) {
        match ids {
            [id] => self.retained_example = Some(*id),
            ids => self.retained_examples = ids.to_vec(),
        }
    }
}

// A validated graph has unique containment. Calls add a separate transitive edge.
// Substitution changes the body being run, including calls inside the replacement.
fn reachable(graph: &Graph, root: Id, substitute: Option<Substitution>) -> BTreeMap<Id, Id> {
    let mut owners = BTreeMap::new();
    let mut pending = vec![(root, root)];
    while let Some((id, owner)) = pending.pop() {
        let Entry::Vacant(slot) = owners.entry(id) else {
            continue;
        };
        slot.insert(owner);
        let node = &graph.nodes[&id];
        node.children(|child, _| pending.push((child, owner)));
        match node {
            Node::Call { function, .. } => {
                let target = substitute
                    .filter(|s| s.function == *function)
                    .map_or(*function, |s| s.replacement);
                pending.push((target, target));
            }
            Node::CExport { function, .. } => pending.push((*function, *function)),
            _ => {}
        }
    }
    owners
}

fn example_root(check: &returns::Check) -> Id {
    check.result.c_export.unwrap_or(check.result.function)
}

fn children(node: &Node) -> Vec<Id> {
    let mut ids = Vec::new();
    node.children(|id, _| ids.push(id));
    ids
}

// Probe at most one failed public API, two passing restorations and four input tuples.
// Observations can explain a choice. Only a caller can supply the intended result.
fn distinguish(
    trial: &mut Graph,
    reference: &Graph,
    checks: &[returns::Check],
    candidates: [Id; 2],
) -> Option<[DistinguishingExample; 2]> {
    let (check, arity) = checks
        .iter()
        .filter(|check| !check.passed)
        .find_map(|check| {
            let Node::Function { params, .. } = &trial.nodes[&check.result.function] else {
                return None;
            };
            ((1..=2).contains(&params.len())
                && params
                    .iter()
                    .all(|p| matches!(trial.nodes[p], Node::Parameter { ty: Type::Bool, .. })))
            .then_some((check, params.len()))
        })?;
    let function = [example_root(check)];
    let substitute = check.result.substitute;
    let tuples: Vec<Vec<_>> = (0..1 << arity)
        .map(|mask| {
            (0..arity)
                .map(|i| Input::Bool(mask & (1 << i) != 0))
                .collect()
        })
        .collect();
    let examples: Vec<_> = tuples
        .iter()
        .map(|inputs| {
            (
                check.requirement,
                function.as_slice(),
                inputs.as_slice(),
                &check.result.expected,
            )
        })
        .collect();
    let (index, observed) = different_returns(trial, reference, candidates, substitute, &examples)?;
    let derived_pair = match &trial.nodes[&check.requirement] {
        Node::Requirement {
            retained: true,
            inputs,
            ..
        } => {
            let changes: Vec<_> = inputs
                .iter()
                .zip(&tuples[index])
                .enumerate()
                .filter_map(|(position, (old, new))| match new {
                    Input::Bool(value) if old != new => Some(ArgumentOverride {
                        position,
                        value: Literal::Boolean(*value),
                    }),
                    _ => None,
                })
                .collect();
            <[ArgumentOverride; 2]>::try_from(changes).ok()
        }
        _ => None,
    };
    Some(observed.map(|value| DistinguishingExample {
        function: function[0],
        substitute,
        input_source: derived_pair.map_or_else(
            || DistinguishingInputs::Inline {
                inputs: tuples[index].clone(),
            },
            |with_arguments| DistinguishingInputs::Derived {
                revision: trial.revision,
                from_requirement: check.requirement,
                changes: ArgumentChanges::Pair { with_arguments },
            },
        ),
        observed: value,
    }))
}

fn different_returns(
    trial: &mut Graph,
    reference: &Graph,
    candidates: [Id; 2],
    substitute: Option<Substitution>,
    examples: &[returns::Example<'_>],
) -> Option<(usize, [ReturnValue; 2])> {
    let mut observe = |id: Id| {
        let current = trial.nodes.insert(id, reference.nodes[&id].clone())?;
        let result = returns::run_group(trial, substitute, examples, None);
        trial.nodes.insert(id, current);
        result.ok()
    };
    let left = observe(candidates[0])?;
    let right = observe(candidates[1])?;
    left.into_iter()
        .zip(right)
        .enumerate()
        .find_map(|(index, (a, b))| {
            let values = [a.result.actual?, b.result.actual?];
            (values[0] != values[1]).then_some((index, values))
        })
}

fn distinguish_prior(
    trial: &mut Graph,
    reference: &Graph,
    checks: &[returns::Check],
    candidates: [Id; 2],
) -> Option<[DistinguishingExample; 2]> {
    for check in checks.iter().filter(|check| !check.passed) {
        let function = [example_root(check)];
        let substitute = check.result.substitute;
        let examples: Vec<_> = reference
            .nodes
            .iter()
            .filter_map(|(&id, node)| {
                let Node::Requirement {
                    inputs,
                    targets,
                    expected_result: Some(expected),
                    substitute: using,
                    ..
                } = node
                else {
                    return None;
                };
                (targets.as_slice() == function
                    && *using == substitute
                    && !trial.nodes.get(&id).is_some_and(|prior| prior == node)
                    && return_value_compatible(trial, expected)
                    && input_values_compatible(trial, inputs)
                    && signature_matches(
                        trial,
                        check.result.function,
                        expected.ty(),
                        inputs.iter().map(Input::ty),
                    ))
                .then_some((
                    id,
                    targets.as_slice(),
                    inputs.as_slice(),
                    expected,
                ))
            })
            .take(4)
            .collect();
        if examples.is_empty() {
            continue;
        }
        let (index, values) =
            different_returns(trial, reference, candidates, substitute, &examples)?;
        let (requirement, _, inputs, expected) = examples[index];
        return Some(values.map(|observed| DistinguishingExample {
            function: function[0],
            substitute,
            input_source: DistinguishingInputs::Reference {
                reference_requirement: requirement,
                reference_expected: expected.clone(),
                input_count: inputs.len(),
            },
            observed,
        }));
    }
    None
}

// Ask about one saved failed example. Reserve at most one of eight probes for
// toggling two Boolean inputs together. Byte fixtures are shared with the original.
fn distinguish_derived(
    trial: &mut Graph,
    reference: &Graph,
    checks: &[returns::Check],
    candidates: [Id; 2],
) -> Option<[DistinguishingExample; 2]> {
    let (check, variants) = checks
        .iter()
        .filter(|check| !check.passed)
        .find_map(|check| {
            let Node::Requirement {
                inputs,
                retained: true,
                ..
            } = &trial.nodes[&check.requirement]
            else {
                return None;
            };
            let pair = inputs
                .iter()
                .enumerate()
                .filter_map(|(position, input)| match input {
                    Input::Bool(value) => Some(ArgumentOverride {
                        position,
                        value: Literal::Boolean(!value),
                    }),
                    _ => None,
                })
                .take(2)
                .collect::<Vec<_>>();
            let together = <[ArgumentOverride; 2]>::try_from(pair)
                .ok()
                .map(|with_arguments| ArgumentChanges::Pair { with_arguments });
            let variants: Vec<_> = inputs
                .iter()
                .enumerate()
                .flat_map(|(position, input)| {
                    probe_values(input).map(move |value| ArgumentOverride { position, value })
                })
                .take(8 - usize::from(together.is_some()))
                .map(|with_argument| ArgumentChanges::Single { with_argument })
                .chain(together)
                .map(|changes| {
                    let mut arguments = inputs.clone();
                    replace_example_arguments(&mut arguments, changes.as_slice())
                        .expect("generated scalar overrides fit the input");
                    (changes, arguments)
                })
                .collect();
            (!variants.is_empty()).then_some((check, variants))
        })?;
    let function = [example_root(check)];
    let substitute = check.result.substitute;
    let examples: Vec<_> = variants
        .iter()
        .map(|(_, inputs)| {
            (
                check.requirement,
                function.as_slice(),
                inputs.as_slice(),
                &check.result.expected,
            )
        })
        .collect();
    let (index, observed) = different_returns(trial, reference, candidates, substitute, &examples)?;
    Some(observed.map(|value| DistinguishingExample {
        function: function[0],
        substitute,
        input_source: DistinguishingInputs::Derived {
            revision: trial.revision,
            from_requirement: check.requirement,
            changes: variants[index].0,
        },
        observed: value,
    }))
}

fn probe_values(input: &Input) -> impl Iterator<Item = Literal> {
    let mut values = [None; 4];
    match input {
        Input::I32(value) => {
            for (slot, trial) in values.iter_mut().zip([0, 1, -1, i32::MIN]) {
                *slot = (trial != *value).then_some(Literal::Integer(trial));
            }
        }
        Input::Bool(value) => values[0] = Some(Literal::Boolean(!value)),
        Input::Size { size } => {
            for (slot, trial) in values.iter_mut().zip([0, 1, u32::MAX.into(), u64::MAX]) {
                *slot = (trial != *size).then_some(Literal::Size { size: trial });
            }
        }
        _ => {}
    }
    values.into_iter().flatten()
}

fn override_input(value: Literal) -> Input {
    match value {
        Literal::Integer(value) => Input::I32(value),
        Literal::Boolean(value) => Input::Bool(value),
        Literal::Choice(value) => Input::Choice(value),
        Literal::Size { size } => Input::Size { size },
    }
}

pub(super) fn replace_example_arguments(
    inputs: &mut [Input],
    changes: &[ArgumentOverride],
) -> Option<()> {
    if let [left, right] = changes
        && left.position == right.position
    {
        return None;
    }
    for change in changes {
        let replacement = override_input(change.value);
        let argument = inputs
            .get_mut(change.position)
            .filter(|argument| argument.ty() == replacement.ty() && **argument != replacement)?;
        *argument = replacement;
    }
    Some(())
}

pub(crate) fn chosen_example(
    graph: &Graph,
    reference: &Graph,
    choice: &ReferenceExample,
) -> Outcome<Node> {
    check_reference(graph, reference)?;
    let changes = match (choice.with_argument, choice.with_arguments) {
        (None, None) => None,
        (Some(with_argument), None) => Some(ArgumentChanges::Single { with_argument }),
        (None, Some(with_arguments)) => Some(ArgumentChanges::Pair { with_arguments }),
        (Some(_), Some(_)) => {
            return Err(failure(
                "invalid_derived_repair_argument",
                choice.from_requirement,
                "supply with_argument or with_arguments",
            ));
        }
    };
    let source = if changes.is_some() { graph } else { reference };
    let Some(Node::Requirement {
        retained,
        targets,
        inputs,
        expected_result: Some(expected),
        substitute,
        statement,
        ..
    }) = source.nodes.get(&choice.from_requirement)
    else {
        return Err(failure(
            "invalid_reference_example",
            choice.from_requirement,
            "select a function return example from the specified snapshot",
        ));
    };
    let required = choice.expected_result.as_ref().unwrap_or(expected);
    let mut inputs = inputs.clone();
    if let Some(changes) = changes {
        if !retained || choice.expected_result.is_none() {
            return Err(failure(
                "invalid_derived_repair_example",
                choice.from_requirement,
                "select a retained current example and give the expected result for the modified inputs",
            ));
        }
        if replace_example_arguments(&mut inputs, changes.as_slice()).is_none() {
            return Err(failure(
                "invalid_derived_repair_argument",
                choice.from_requirement,
                "select distinct zero-based scalar arguments and supply different values of the same types",
            ));
        }
    }
    if (required != expected || changes.is_some())
        && choice
            .statement
            .as_ref()
            .is_none_or(|text| text.trim().is_empty())
    {
        return Err(failure(
            "missing_reference_statement",
            choice.from_requirement,
            "provide the new requirement statement for modified inputs or a modified historical result",
        ));
    }
    Ok(Node::return_example(
        choice.statement.as_ref().unwrap_or(statement).clone(),
        targets.clone(),
        inputs,
        required.clone(),
        *substitute,
        true,
    ))
}

pub(crate) fn repair(
    graph: &mut Graph,
    reference: &Graph,
    retain: Option<&ReferenceExample>,
) -> Outcome<(Repair, Vec<Id>)> {
    validate(graph)?;
    let mut staged = if let Some(choice) = retain {
        let mut trial = graph.clone();
        let retained = insert_node(&mut trial, chosen_example(graph, reference, choice)?)?;
        Some((trial, retained))
    } else {
        None
    };
    let draft = staged.as_mut().map_or(&mut *graph, |(trial, _)| trial);
    let (mut repair, passed) = propose(draft, reference, None)?;
    for &id in repair.nodes() {
        draft.nodes.insert(id, reference.nodes[&id].clone());
    }
    if let Some((trial, retained)) = staged {
        repair.record_examples(&[retained]);
        *graph = trial;
    }
    Ok((repair, passed))
}

/// Only trial copies receive candidate edits. A caller that has already verified
/// this graph can reuse its observations for candidate selection.
pub(crate) fn propose(
    graph: &Graph,
    reference: &Graph,
    report: Option<&Verification<'_>>,
) -> Outcome<(Repair, Vec<Id>)> {
    check_reference(graph, reference)?;
    validate(reference)?;
    let fresh;
    let current = match report {
        Some(report) => report,
        None => {
            fresh = verify(graph)?;
            &fresh
        }
    };
    let roots = affected_roots(graph, reference, current)?;
    verify(reference)?.passed_requirements()?;
    select_restoration(graph, reference, current, roots, None, false)
}

/// The base and draft share a revision because the current transaction has not
/// committed. The base is the actual committed graph held by the Kernel.
pub(crate) fn propose_from_base(
    draft: &Graph,
    base: &Graph,
    current: &Verification<'_>,
    check_candidate: Option<&mut CheckCandidate<'_>>,
) -> Outcome<(Repair, Vec<Id>)> {
    if !current.exited_normally() {
        return Err(failure(
            "inconclusive_repair_trial",
            None,
            "the draft must finish the saved native checks normally before repair",
        ));
    }
    for check in current.function_checks.iter().filter(|check| !check.passed) {
        let id = check.requirement;
        if !matches!(
            draft.nodes.get(&id),
            Some(Node::Requirement { retained: true, .. })
        ) || draft.nodes.get(&id) != base.nodes.get(&id)
        {
            return Err(failure(
                "changed_base_repair_contract",
                id,
                "automatic base repair needs unchanged retained failing function examples",
            ));
        }
    }
    let roots = affected_roots(draft, base, current)?;
    verify(base)?.passed_requirements()?;
    select_restoration(draft, base, current, roots, check_candidate, true)
}

fn check_reference(graph: &Graph, reference: &Graph) -> Outcome<()> {
    if reference.revision >= graph.revision
        || reference.next_id > graph.next_id
        || !keeps_old_numbers(reference, graph)
    {
        return Err(failure(
            "invalid_repair_reference",
            None,
            "supply an earlier snapshot of this project",
        ));
    }
    Ok(())
}

/// The automatic history path has validated and verified this reference while selecting it.
pub(super) fn propose_against_passing(
    graph: &Graph,
    reference: &Graph,
    current: &Verification<'_>,
    check_candidate: Option<&mut CheckCandidate<'_>>,
    minimize_questions: bool,
) -> Outcome<(Repair, Vec<Id>)> {
    let roots = affected_roots(graph, reference, current)?;
    select_restoration(
        graph,
        reference,
        current,
        roots,
        check_candidate,
        minimize_questions,
    )
}

type AffectedRoots = BTreeMap<(Id, Option<Substitution>), bool>;

fn affected_roots(
    graph: &Graph,
    reference: &Graph,
    current: &Verification<'_>,
) -> Outcome<AffectedRoots> {
    let mut roots = BTreeMap::new();
    for check in current.function_checks.iter().filter(|c| !c.passed) {
        let id = check.requirement;
        let historical = reference.nodes.get(&id) == graph.nodes.get(&id);
        *roots
            .entry((example_root(check), check.result.substitute))
            .or_default() |= historical;
    }
    if roots.is_empty() {
        return Err(failure(
            "no_failing_function_example",
            None,
            "expected a failing saved function example",
        ));
    }
    if !roots.values().any(|historical| *historical) {
        return Err(failure(
            "no_matching_regression_example",
            None,
            "at least one failing example must be unchanged from the passing reference",
        ));
    }
    Ok(roots)
}

fn select_restoration(
    graph: &Graph,
    reference: &Graph,
    current: &Verification<'_>,
    roots: AffectedRoots,
    mut check_candidate: Option<&mut CheckCandidate<'_>>,
    minimize_questions: bool,
) -> Outcome<(Repair, Vec<Id>)> {
    let eligible: BTreeSet<_> = graph
        .nodes
        .iter()
        .filter_map(|(&id, node)| {
            let old = reference.nodes.get(&id)?;
            (old != node && eligible_restoration(old, node)).then_some(id)
        })
        .collect();
    let mut candidates = eligible.clone();
    for (&(root, substitute), &historical) in &roots {
        if candidates.is_empty() {
            break;
        }
        let now = reachable(graph, root, substitute);
        let old = historical.then(|| reachable(reference, root, substitute));
        candidates.retain(|id| {
            now.get(id).is_some_and(|owner| {
                old.as_ref()
                    .is_none_or(|prior| prior.get(id) == Some(owner))
            })
        });
    }
    if candidates.is_empty()
        && let Some(result) = independent::select(
            graph,
            reference,
            current,
            &roots,
            &eligible,
            check_candidate.take(),
            minimize_questions,
        )?
    {
        return Ok(result);
    }
    let coverage = if candidates.len() > MAX_TRIALS {
        coverage::prune(graph, current, &mut candidates)
    } else {
        None
    };
    if candidates.len() > MAX_TRIALS {
        return Err(failure(
            "repair_search_limit",
            None,
            format!(
                "{} eligible restorations exceed the limit of {MAX_TRIALS}",
                candidates.len()
            ),
        ));
    }

    let mut trial = graph.clone();
    let mut solutions = Vec::new();
    let mut native_trials = 0;
    for &id in &candidates {
        trial.nodes.insert(id, reference.nodes[&id].clone());
        if validate(&trial).is_ok() {
            native_trials += 1;
            let report = verify(&trial)?;
            if let Ok(passed) = report.passed_requirements() {
                solutions.push(([id], passed));
            } else if !report.exited_normally() {
                return Err(inconclusive_trial(id));
            }
        }
        trial.nodes.insert(id, graph.nodes[&id].clone());
    }
    if solutions.len() > 1
        && let Some(check) = check_candidate.take()
    {
        keep_proven_solutions(&mut trial, graph, reference, &mut solutions, check)?;
    }
    if solutions.len() > 1 {
        let ids: Vec<_> = solutions.iter().map(|&([id], _)| id).collect();
        return Err(ambiguous(
            &mut trial,
            reference,
            &current.function_checks,
            &ids,
            "restoring this node passes the saved checks",
        ));
    }
    let Some(([id], passed)) = solutions.pop() else {
        if coverage.is_none()
            && let Some(result) = pairs::select(
                &mut trial,
                graph,
                reference,
                &candidates,
                native_trials,
                check_candidate,
            )?
        {
            return Ok(result);
        }
        return Err(failure(
            "no_snapshot_repair",
            None,
            format!(
                "no supported restoration among {} eligible edits passed",
                candidates.len()
            ),
        ));
    };
    Ok((
        Repair {
            reference_revision: reference.revision,
            selection: Selection::Single { node: id },
            candidates: candidates.len(),
            native_trials,
            pair_trials: None,
            coverage,
            retained_example: None,
            retained_examples: Vec::new(),
        },
        passed,
    ))
}

fn keep_proven_solutions<const N: usize>(
    trial: &mut Graph,
    original: &Graph,
    reference: &Graph,
    solutions: &mut Vec<([Id; N], Vec<Id>)>,
    check: &mut CheckCandidate<'_>,
) -> Outcome<()> {
    for (nodes, passed) in std::mem::take(solutions) {
        for id in nodes {
            trial.nodes.insert(id, reference.nodes[&id].clone());
        }
        let accepted = check(trial)?;
        for id in nodes {
            trial.nodes.insert(id, original.nodes[&id].clone());
        }
        if accepted {
            solutions.push((nodes, passed));
        }
    }
    if solutions.is_empty() {
        return Err(no_proven_repair());
    }
    Ok(())
}

fn no_proven_repair() -> crate::kernel::Failure {
    failure(
        "no_proven_snapshot_repair",
        None,
        "all restorations that pass saved examples violate a required proof",
    )
}

fn eligible_restoration(old: &Node, current: &Node) -> bool {
    if let Node::CExport { function, .. } = current {
        let mut expected = old.clone();
        let Node::CExport {
            function: prior, ..
        } = &mut expected
        else {
            return false;
        };
        *prior = *function;
        // Restore the implementation edge only, preserving the current foreign ABI.
        return expected == *current;
    }
    current.role() == Role::Expression
        && !matches!(current, Node::Hole { .. })
        && std::mem::discriminant(old) == std::mem::discriminant(current)
        && children(old) == children(current)
}

fn scalar_restoration(node: &Node) -> bool {
    matches!(
        node,
        Node::I32 { .. } | Node::Bool { .. } | Node::Size { .. } | Node::Binary { .. }
    )
}

fn inconclusive_trial(id: Id) -> crate::kernel::Failure {
    failure(
        "inconclusive_repair_trial",
        id,
        "candidate verification did not exit normally",
    )
}

fn ambiguous(
    trial: &mut Graph,
    reference: &Graph,
    checks: &[returns::Check],
    candidates: &[Id],
    message: &str,
) -> crate::kernel::Failure {
    let mut diagnostics: Vec<_> = candidates
        .iter()
        .map(|&id| Diagnostic::new("ambiguous_snapshot_repair", id, message))
        .collect();
    if let [a, b] = candidates
        && let Some(observations) = distinguish(trial, reference, checks, [*a, *b])
            .or_else(|| distinguish_prior(trial, reference, checks, [*a, *b]))
            .or_else(|| distinguish_derived(trial, reference, checks, [*a, *b]))
    {
        for (diagnostic, observed) in diagnostics.iter_mut().zip(observations) {
            diagnostic.distinguishing_example = Some(Box::new(observed));
        }
    }
    diagnostics
}
