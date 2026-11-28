use super::{
    AffectedRoots, CheckCandidate, MAX_TRIALS, Repair, Selection, Verification, ambiguous,
    coverage, example_root, no_proven_repair, reachable, returns, scalar_restoration, verify,
};
use crate::{
    check::validate,
    diagnostic::Execution,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node, Substitution},
};
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

type Root = (Id, Option<Substitution>);
type Scopes = BTreeMap<Root, BTreeSet<Id>>;

pub(super) fn select(
    graph: &Graph,
    reference: &Graph,
    current: &Verification<'_>,
    roots: &AffectedRoots,
    eligible: &BTreeSet<Id>,
    check_candidate: Option<&mut CheckCandidate<'_>>,
    minimize_questions: bool,
) -> Outcome<Option<(Repair, Vec<Id>)>> {
    if roots.len() < 2 || !current.exited_normally() {
        return Ok(None);
    }

    // A restoration requires evidence from an unchanged failing example.
    // Track the prior owner just as in the single-restoration search.
    let mut pool = BTreeSet::new();
    for (&(root, substitute), &historical) in roots {
        if !historical {
            continue;
        }
        let now = reachable(graph, root, substitute);
        let old = reachable(reference, root, substitute);
        pool.extend(
            eligible
                .iter()
                .copied()
                .filter(|id| now.get(id).is_some_and(|owner| old.get(id) == Some(owner))),
        );
    }
    if pool.len() < 2 {
        return Ok(None);
    }
    // A changed call target, binding, or shape can introduce new dependencies.
    // This search keeps the reachable program structure fixed for every trial.
    if pool.iter().any(|id| !scalar_restoration(&graph.nodes[id])) {
        return Ok(None);
    }
    if pool.len() > coverage::MAX_PROBES {
        return Err(search_limit(pool.len()));
    }

    let mut scopes = Scopes::new();
    for check in &current.function_checks {
        let root = (example_root(check), check.result.substitute);
        if let Entry::Vacant(scope) = scopes.entry(root) {
            let reachable = reachable(graph, root.0, root.1);
            scope.insert(
                pool.iter()
                    .copied()
                    .filter(|id| reachable.contains_key(id))
                    .collect(),
            );
        }
        if !check.passed && scopes[&root].is_empty() {
            return Ok(None);
        }
    }
    // Include passing observations: a passing caller can couple two failures
    // that look independent from the failing roots alone.
    let components = components(&pool, &scopes);
    if components.len() < 2 {
        return if pool.len() > MAX_TRIALS {
            Err(search_limit(pool.len()))
        } else {
            Ok(None)
        };
    }
    if components.len() > MAX_TRIALS {
        return Err(search_limit(pool.len()));
    }

    let mut jobs: Vec<_> = components
        .into_iter()
        .map(|component| {
            let examples: Vec<_> = current
                .function_checks
                .iter()
                .filter(|check| {
                    !component.is_disjoint(&scopes[&(example_root(check), check.result.substitute)])
                })
                .cloned()
                .collect();
            (component, examples)
        })
        .collect();
    let mut observed = None;
    if pool.len() > MAX_TRIALS {
        let representative = jobs
            .iter()
            .filter_map(|(_, examples)| examples.iter().find(|check| !check.passed));
        if let Some(trace) = coverage::measure(graph, representative, &pool) {
            let excluded = jobs
                .iter_mut()
                .map(|(component, examples)| trace.filter(component, examples))
                .sum();
            observed = trace.receipt(excluded);
        }
    }
    let candidates: usize = jobs.iter().map(|(component, _)| component.len()).sum();
    if candidates > MAX_TRIALS {
        return Err(search_limit(candidates));
    }

    let mut work = graph.clone();
    let mut group_solutions = Vec::new();
    let mut native_trials = 0;
    for (component, examples) in &jobs {
        let mut solutions = Vec::new();
        for &id in component {
            work.nodes.insert(id, reference.nodes[&id].clone());
            if validate(&work).is_ok() {
                native_trials += 1;
                let checks = observations(&work, examples)?;
                if !checks
                    .iter()
                    .all(|check| matches!(check.result.execution, Execution::Exited { .. }))
                {
                    return Err(failure(
                        "inconclusive_repair_trial",
                        id,
                        "candidate verification did not exit normally",
                    ));
                }
                if checks.iter().all(|check| check.passed) {
                    solutions.push(id);
                }
            }
            work.nodes.insert(id, graph.nodes[&id].clone());
        }
        if solutions.is_empty() {
            return Ok(None);
        }
        group_solutions.push(solutions);
    }

    let mut proven = None;
    if group_solutions.iter().any(|solutions| solutions.len() > 1)
        && let Some(check) = check_candidate
    {
        let combinations = proven_combinations(graph, reference, &group_solutions, check)?;
        for (group, solutions) in group_solutions.iter_mut().enumerate() {
            solutions.retain(|id| combinations.iter().any(|nodes| *id == nodes[group]));
        }
        proven = Some(combinations);
    }

    let mut selected = Vec::new();
    let mut unresolved = Vec::new();
    for (group, ((component, examples), solutions)) in jobs.iter().zip(&group_solutions).enumerate()
    {
        if let [id] = solutions.as_slice() {
            selected.push(*id);
            continue;
        }
        let mut diagnostics = ambiguous(
            &mut work,
            reference,
            examples,
            solutions,
            "restoring this expression passes the connected function examples",
        );
        for item in &mut diagnostics {
            item.repair_group = component.first().copied();
        }
        unresolved.push((group, diagnostics));
    }
    if !unresolved.is_empty() {
        if minimize_questions && let Some(combinations) = &proven {
            // Only use a group to distinguish combinations if its diagnostic
            // has an observable input for each remaining candidate.
            let observable_groups = unresolved
                .iter()
                .filter(|(_, diagnostics)| {
                    diagnostics
                        .iter()
                        .all(|item| item.distinguishing_example.is_some())
                })
                .fold(0, |groups, (group, _)| groups | (1 << group));
            if let Some(needed) = distinguishing_groups(combinations, observable_groups) {
                unresolved.retain(|(group, _)| needed & (1 << group) != 0);
            }
        }
        return Err(unresolved
            .into_iter()
            .flat_map(|(_, diagnostics)| diagnostics)
            .collect());
    }
    selected.sort_unstable();
    for &id in &selected {
        work.nodes.insert(id, reference.nodes[&id].clone());
    }
    // Observe all current contracts in one full native run before publishing.
    let passed = verify(&work)?.passed_requirements()?;
    Ok(Some((
        Repair {
            reference_revision: reference.revision,
            selection: Selection::Multiple { nodes: selected },
            candidates,
            native_trials,
            pair_trials: None,
            coverage: observed,
            retained_example: None,
            retained_examples: Vec::new(),
        },
        passed,
    )))
}

fn proven_combinations(
    graph: &Graph,
    reference: &Graph,
    groups: &[Vec<Id>],
    check: &mut CheckCandidate<'_>,
) -> Outcome<Vec<Vec<Id>>> {
    // The sum of group sizes cannot exceed eight native trials. At most 18
    // combinations remain, even when every native trial passes.
    let mut combinations = vec![Vec::new()];
    for group in groups {
        combinations = combinations
            .into_iter()
            .flat_map(|prefix| {
                group.iter().map(move |&id| {
                    let mut nodes = prefix.clone();
                    nodes.push(id);
                    nodes
                })
            })
            .collect();
    }

    let mut proven = Vec::new();
    for nodes in combinations {
        // A retained proof may span two groups that are independent in the
        // native examples. Check the whole combination with the current rules.
        let mut trial = graph.clone();
        for &id in &nodes {
            trial.nodes.insert(id, reference.nodes[&id].clone());
        }
        if check(&trial)? {
            proven.push(nodes);
        }
    }
    if proven.is_empty() {
        return Err(no_proven_repair());
    }
    Ok(proven)
}

fn distinguishing_groups(combinations: &[Vec<Id>], observable_groups: usize) -> Option<usize> {
    // The selected groups must distinguish every surviving combination. An
    // answer that fixes a choice in each group determines the other choices.
    let mut best: Option<usize> = None;
    for groups in 1..=observable_groups {
        if groups & !observable_groups != 0
            || best.is_some_and(|best| groups.count_ones() >= best.count_ones())
        {
            continue;
        }
        let distinct: BTreeSet<_> = combinations
            .iter()
            .map(|nodes| {
                nodes
                    .iter()
                    .enumerate()
                    .filter_map(|(group, node)| (groups & (1 << group) != 0).then_some(node))
                    .collect::<Vec<_>>()
            })
            .collect();
        if distinct.len() == combinations.len() {
            best = Some(groups);
        }
    }
    best
}

fn search_limit(count: usize) -> crate::kernel::Failure {
    failure(
        "repair_search_limit",
        None,
        format!("{count} eligible expressions exceed the limit of {MAX_TRIALS}"),
    )
}

fn components(pool: &BTreeSet<Id>, scopes: &Scopes) -> Vec<BTreeSet<Id>> {
    let mut groups: Vec<_> = pool.iter().map(|&id| BTreeSet::from([id])).collect();
    for scope in scopes.values().filter(|scope| scope.len() > 1) {
        let mut joined = BTreeSet::new();
        groups.retain(|group| {
            if group.is_disjoint(scope) {
                true
            } else {
                joined.extend(group);
                false
            }
        });
        groups.push(joined);
    }
    groups
}

fn observations(graph: &Graph, examples: &[returns::Check]) -> Outcome<Vec<returns::Check>> {
    let mut groups = BTreeMap::new();
    for check in examples {
        let Node::Requirement {
            expected_result: Some(expected),
            targets,
            inputs,
            substitute,
            ..
        } = &graph.nodes[&check.requirement]
        else {
            unreachable!("observed function examples are still present");
        };
        groups.entry(*substitute).or_insert_with(Vec::new).push((
            check.requirement,
            targets.as_slice(),
            inputs.as_slice(),
            expected,
        ));
    }
    returns::verify(graph, &groups, None, crate::native::CheckRun::Full, None)
        .map(|(checked, _)| checked)
}
