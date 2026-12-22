//! Establish a total, unique path value from conditional permissions.
use super::{FileRoles, PathSite, permits};
use crate::{
    check::MAX_DEPTH,
    effects::MAX_GUARDED_WORK,
    kernel::{Outcome, failure, insert_node},
    model::{FileEffect, Graph, Id, Node, Type},
};
use std::{
    cmp::{Ordering, Reverse},
    collections::{BTreeMap, BTreeSet},
};

pub(super) struct ModeChoice {
    pub(super) requirements: BTreeSet<Id>,
    pub(super) decision: Decision,
    pub(super) inserted: usize,
}

pub(super) struct BoundChoice {
    pub(super) plan: ModeChoice,
    pub(super) params: Box<[Id]>,
}

pub(in crate::effects) enum ChoiceFailure {
    NotUnique(Option<ModeCounterexample>),
    WorkLimit,
}

pub(in crate::effects) struct ModeCounterexample {
    pub(in crate::effects) when: BTreeMap<usize, bool>,
    // Empty means no path. A pair proves ambiguity, regardless of any other paths.
    pub(in crate::effects) paths: Option<[usize; 2]>,
}

#[derive(Debug)]
pub(in crate::effects) enum Decision {
    Bind(usize),
    Branch {
        guard: usize,
        when_true: Box<Decision>,
        when_false: Box<Decision>,
    },
}

pub(super) struct AppliedChoices {
    pub(super) requirements: BTreeSet<(Id, Id)>,
    remaining: usize,
}

impl Default for AppliedChoices {
    fn default() -> Self {
        Self {
            requirements: BTreeSet::new(),
            remaining: MAX_GUARDED_WORK,
        }
    }
}

impl AppliedChoices {
    pub(super) fn node(
        &mut self,
        choice: &BoundChoice,
        graph: &mut Graph,
        site: &PathSite,
    ) -> Outcome<Node> {
        let BoundChoice { plan, params } = choice;
        charge(&mut self.remaining, plan.inserted).map_err(|_| {
            failure(
                "file_policy_work_limit",
                site.path,
                "completing the file selections would exceed the edit work budget",
            )
        })?;
        graph
            .next_id
            .checked_add(plan.inserted as u32)
            .ok_or_else(|| failure("id_exhausted", site.path, "no more node IDs are available"))?;
        let node = plan.decision.node(graph, params)?;
        self.requirements.extend(
            plan.requirements
                .iter()
                .map(|&requirement| (site.function, requirement)),
        );
        Ok(node)
    }
}

impl Decision {
    pub(in crate::effects) fn fold<T>(
        &self,
        params: &[Id],
        bind: &mut impl FnMut(Id) -> T,
        select: &mut impl FnMut(Id, T, T) -> T,
    ) -> T {
        match self {
            Self::Bind(position) => bind(params[*position]),
            Self::Branch {
                guard,
                when_true,
                when_false,
            } => {
                let yes = when_true.fold(params, bind, select);
                let no = when_false.fold(params, bind, select);
                select(params[*guard], yes, no)
            }
        }
    }

    pub(in crate::effects) fn visit_bindings(
        &self,
        params: &[Id],
        guard_value: &mut impl FnMut(Id) -> Option<bool>,
        visit: &mut impl FnMut(Id) -> Option<()>,
    ) -> Option<()> {
        match self {
            Self::Bind(position) => visit(params[*position]),
            Self::Branch {
                guard,
                when_true,
                when_false,
            } => {
                let value = guard_value(params[*guard]);
                if value != Some(false) {
                    when_true.visit_bindings(params, guard_value, visit)?;
                }
                if value != Some(true) {
                    when_false.visit_bindings(params, guard_value, visit)?;
                }
                Some(())
            }
        }
    }

    fn node(&self, graph: &mut Graph, params: &[Id]) -> Outcome<Node> {
        match self {
            Self::Bind(position) => Ok(Node::Read {
                binding: params[*position],
            }),
            Self::Branch {
                guard,
                when_true,
                when_false,
            } => {
                let condition = insert_node(
                    graph,
                    Node::Read {
                        binding: params[*guard],
                    },
                )?;
                let yes = when_true.node(graph, params)?;
                let when_true = insert_node(graph, yes)?;
                let no = when_false.node(graph, params)?;
                let when_false = insert_node(graph, no)?;
                Ok(Node::IfValue {
                    condition,
                    when_true,
                    when_false,
                    returns: Type::Path,
                })
            }
        }
    }
}

struct Case {
    position: usize,
    conditions: BTreeMap<usize, bool>,
}

#[derive(Clone, Copy)]
pub(super) enum FailureEvidence {
    Explain,
    Discard,
}

pub(super) fn plan(
    graph: &Graph,
    roles: &FileRoles<'_>,
    params: &[Id],
    effects: &[FileEffect],
    remaining: &mut usize,
    evidence: FailureEvidence,
) -> Result<ModeChoice, ChoiceFailure> {
    let mut requirements = BTreeSet::new();
    let mut cases = Vec::new();
    let unconditional_work = roles.rules().count().saturating_mul(effects.len());
    for (position, &parameter) in params.iter().enumerate() {
        charge(remaining, unconditional_work)?;
        if !matches!(
            graph.nodes[&parameter],
            Node::Parameter { ty: Type::Path, .. }
        ) || !effects
            .iter()
            .all(|&effect| roles.permits(effect, parameter))
        {
            continue;
        }
        let mut conditions = BTreeMap::new();
        let mut possible = true;
        for rule in &roles.guarded {
            charge(remaining, effects.len())?;
            if effects
                .iter()
                .all(|&effect| permits(&rule.allowed, effect, parameter))
            {
                continue;
            }
            let guard = rule.condition;
            // This candidate is possible only when the disallowing rule is inactive.
            if let Some(&(required, previous)) = conditions.get(&guard.position) {
                if required == guard.equals {
                    requirements.extend([previous, rule.requirement]);
                    possible = false;
                    break;
                }
            } else {
                conditions.insert(guard.position, (!guard.equals, rule.requirement));
            }
        }
        if possible {
            cases.push(Case {
                position,
                conditions: conditions
                    .into_iter()
                    .map(|(guard, (value, requirement))| {
                        requirements.insert(requirement);
                        (guard, value)
                    })
                    .collect(),
            });
        }
    }
    // If the volume differs from one, some inputs lack a unique path.
    // Look for them without traversing branches whose volume already equals one.
    let imbalance = volume(cases.iter().map(|case| case.conditions.len()));
    if imbalance != Ordering::Equal {
        let mut explanation = (*remaining).min(MAX_COUNTEREXAMPLE_WORK);
        if matches!(evidence, FailureEvidence::Explain) && cases.len() <= explanation {
            return Err(volume_counterexample(&cases, imbalance, &mut explanation));
        }
        return Err(ChoiceFailure::NotUnique(None));
    }
    let references: Vec<_> = cases.iter().collect();
    let (decision, inserted) =
        decision_tree(&references, &mut BTreeMap::new(), remaining, evidence)?;
    Ok(ModeChoice {
        requirements,
        decision,
        inserted,
    })
}

// A unique, complete selection covers one unit of volume. Each case
// contributes 2^-literals. Carry equal exponents to check that sum without
// enumerating inputs. The number of carries is at most the number of cases
// already charged when they were built.
fn volume(exponents: impl IntoIterator<Item = usize>) -> Ordering {
    let mut volume = BTreeSet::new();
    for mut exponent in exponents {
        while !volume.insert(exponent) {
            volume.remove(&exponent);
            let Some(carried) = exponent.checked_sub(1) else {
                return Ordering::Greater;
            };
            exponent = carried;
        }
    }
    match volume.first() {
        Some(0) => volume.len().cmp(&1),
        _ => Ordering::Less,
    }
}

const MAX_REPORTED_GUARDS: usize = 16;
const MAX_COUNTEREXAMPLE_WORK: usize = 16_384;

fn volume_counterexample(
    cases: &[Case],
    imbalance: Ordering,
    remaining: &mut usize,
) -> ChoiceFailure {
    let mut tested = BTreeMap::new();
    let mut active: Vec<_> = cases
        .iter()
        .map(|case| (case, case.conditions.len()))
        .collect();
    loop {
        if active.is_empty() {
            return rejected(&tested, [], None, FailureEvidence::Explain);
        }
        if charge(remaining, active.len()).is_err() {
            return ChoiceFailure::NotUnique(None);
        }
        let Some((case, _)) = active.iter().find(|(_, exponent)| *exponent != 0) else {
            let paths = [active[0].0.position, active[1].0.position];
            return rejected(&tested, [], Some(paths), FailureEvidence::Explain);
        };
        if tested.len() == MAX_REPORTED_GUARDS || charge(remaining, case.conditions.len()).is_err()
        {
            return ChoiceFailure::NotUnique(None);
        }
        let guard = *case
            .conditions
            .keys()
            .find(|guard| !tested.contains_key(*guard))
            .expect("the case still has untested guards");
        let mut branches = [Vec::new(), Vec::new()];
        for (case, exponent) in active {
            if let Some(&value) = case.conditions.get(&guard) {
                branches[usize::from(value)].push((case, exponent - 1));
            } else {
                for branch in &mut branches {
                    branch.push((case, exponent));
                }
            }
        }
        // The parent volume is the average of the two child volumes.
        // At least one child retains the parent's strict inequality.
        let [no, yes] = branches;
        if volume(yes.iter().map(|(_, exponent)| *exponent)) == imbalance {
            tested.insert(guard, true);
            active = yes;
        } else {
            tested.insert(guard, false);
            active = no;
        }
    }
}

fn rejected(
    tested: &BTreeMap<usize, bool>,
    additional: impl IntoIterator<Item = (usize, bool)>,
    paths: Option<[usize; 2]>,
    evidence: FailureEvidence,
) -> ChoiceFailure {
    if matches!(evidence, FailureEvidence::Discard) {
        return ChoiceFailure::NotUnique(None);
    }
    // A truncated assignment could turn a valid proof into an incorrect hint.
    if tested.len() > MAX_REPORTED_GUARDS {
        return ChoiceFailure::NotUnique(None);
    }
    let mut when = tested.clone();
    for (guard, value) in additional {
        when.insert(guard, value);
        if when.len() > MAX_REPORTED_GUARDS {
            return ChoiceFailure::NotUnique(None);
        }
    }
    ChoiceFailure::NotUnique(Some(ModeCounterexample { when, paths }))
}

// Prove and construct together. Restrict the candidate conditions to
// each branch. A leaf is valid exactly when one candidate covers the
// whole region, and the two branches partition the parent's region.
fn decision_tree(
    cases: &[&Case],
    tested: &mut BTreeMap<usize, bool>,
    remaining: &mut usize,
    evidence: FailureEvidence,
) -> Result<(Decision, usize), ChoiceFailure> {
    match cases {
        [] => return Err(rejected(tested, [], None, evidence)),
        [only] => {
            charge(remaining, only.conditions.len() + 1)?;
            if let Some((&guard, &value)) = only
                .conditions
                .iter()
                .find(|(guard, _)| !tested.contains_key(*guard))
            {
                return Err(rejected(tested, [(guard, !value)], None, evidence));
            }
            return Ok((Decision::Bind(only.position), 0));
        }
        _ => {}
    }
    if tested.len() >= MAX_DEPTH {
        return Err(ChoiceFailure::WorkLimit);
    }
    let mut counts = BTreeMap::<usize, [usize; 2]>::new();
    for case in cases {
        charge(remaining, case.conditions.len() + 1)?;
        let mut constrained = false;
        for (&guard, &value) in &case.conditions {
            if !tested.contains_key(&guard) {
                counts.entry(guard).or_default()[usize::from(value)] += 1;
                constrained = true;
            }
        }
        // Remaining candidates already agree with the tested guards.
        // A candidate covering this entire region overlaps every other case.
        if !constrained {
            let other = if case.position == cases[0].position {
                cases[1]
            } else {
                cases[0]
            };
            let mut paths = [case.position, other.position];
            paths.sort_unstable();
            return Err(rejected(
                tested,
                other
                    .conditions
                    .iter()
                    .map(|(&guard, &value)| (guard, value)),
                Some(paths),
                evidence,
            ));
        }
    }
    // Prefer a guard that duplicates fewer cases between subtrees.
    let (guard, _) = counts
        .into_iter()
        .max_by_key(|&(guard, [no, yes])| (no + yes, no.min(yes), Reverse(guard)))
        .expect("multiple constrained cases contain an untested guard");
    let mut child = |value| {
        charge(remaining, cases.len())?;
        let reachable: Vec<_> = cases
            .iter()
            .copied()
            .filter(|case| {
                case.conditions
                    .get(&guard)
                    .is_none_or(|&condition| condition == value)
            })
            .collect();
        tested.insert(guard, value);
        decision_tree(&reachable, tested, remaining, evidence)
    };
    let (when_true, true_nodes) = child(true)?;
    let (when_false, false_nodes) = child(false)?;
    tested.remove(&guard);
    Ok((
        Decision::Branch {
            guard,
            when_true: Box::new(when_true),
            when_false: Box::new(when_false),
        },
        3 + true_nodes + false_nodes,
    ))
}

fn charge(remaining: &mut usize, work: usize) -> Result<(), ChoiceFailure> {
    *remaining = remaining
        .checked_sub(work)
        .ok_or(ChoiceFailure::WorkLimit)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{effects::policy::ResolvedCondition, model::FilePermission};
    use std::borrow::Cow;

    #[test]
    fn counterexamples_cover_every_extension_of_the_reported_inputs() {
        let cubes: Vec<BTreeMap<_, _>> = [None, Some(false), Some(true)]
            .into_iter()
            .flat_map(|a| [None, Some(false), Some(true)].map(|b| [a, b]))
            .map(|values| {
                values
                    .into_iter()
                    .enumerate()
                    .filter_map(|(guard, value)| value.map(|value| (guard, value)))
                    .collect()
            })
            .collect();
        for a in &cubes {
            for b in &cubes {
                for c in &cubes {
                    let cases: Vec<_> = [a, b, c]
                        .into_iter()
                        .enumerate()
                        .map(|(position, conditions)| Case {
                            position,
                            conditions: conditions.clone(),
                        })
                        .collect();
                    check_witness(&cases);
                }
            }
        }
    }

    fn check_witness(cases: &[Case]) {
        let imbalance = volume(cases.iter().map(|case| case.conditions.len()));
        let mut work = MAX_COUNTEREXAMPLE_WORK;
        let failure = if imbalance == Ordering::Equal {
            let active: Vec<_> = cases.iter().collect();
            let Err(failure) = decision_tree(
                &active,
                &mut BTreeMap::new(),
                &mut work,
                FailureEvidence::Explain,
            ) else {
                return;
            };
            failure
        } else {
            volume_counterexample(cases, imbalance, &mut work)
        };
        let ChoiceFailure::NotUnique(Some(example)) = failure else {
            panic!("this small case must produce an explanation");
        };
        let satisfies = |bits: usize, map: &BTreeMap<usize, bool>| {
            map.iter()
                .all(|(&guard, &value)| (bits & (1 << guard) != 0) == value)
        };
        for bits in (0..4).filter(|&bits| satisfies(bits, &example.when)) {
            let permitted: Vec<_> = cases
                .iter()
                .filter(|case| satisfies(bits, &case.conditions))
                .map(|case| case.position)
                .collect();
            match example.paths {
                None => assert!(permitted.is_empty()),
                Some([a, b]) => assert!(a != b && permitted.contains(&a) && permitted.contains(&b)),
            }
        }
    }

    #[test]
    fn proves_a_dense_mode_table_within_the_work_budget() {
        const PATHS: u32 = 256;
        let mut graph = Graph::default();
        let mut params: Vec<_> = (1..=PATHS).map(Id).collect();
        let mut roles = FileRoles::new(Cow::Owned(BTreeSet::from([FilePermission::Any(
            FileEffect::Read,
        )])));
        for &id in &params {
            graph
                .nodes
                .insert(id, Node::parameter(format!("path{id}"), Type::Path));
        }
        for bit in 0..PATHS.ilog2() {
            let flag = Id(PATHS + 1 + bit);
            graph
                .nodes
                .insert(flag, Node::parameter(format!("mode{bit}"), Type::Bool));
            params.push(flag);
            for equals in [true, false] {
                let permissions = params
                    .iter()
                    .copied()
                    .filter(|id| id.0 <= PATHS && (((id.0 - 1) & (1 << bit) != 0) == equals))
                    .map(|parameter| FilePermission::Parameter {
                        effect: FileEffect::Read,
                        parameter,
                    })
                    .collect();
                roles.add(
                    Id(flag.0 * 2 + u32::from(equals)),
                    Some(ResolvedCondition {
                        parameter: flag,
                        position: (PATHS + bit) as usize,
                        equals,
                    }),
                    Cow::Owned(permissions),
                );
            }
        }
        let mut remaining = MAX_GUARDED_WORK;
        let Ok(mode) = plan(
            &graph,
            &roles,
            &params,
            &[FileEffect::Read],
            &mut remaining,
            FailureEvidence::Discard,
        ) else {
            panic!("all Boolean inputs have exactly one path and fit the analysis budget");
        };
        for wanted in 0..PATHS {
            let mut observed = Vec::new();
            let _ = mode.decision.visit_bindings(
                &params,
                &mut |flag| Some(wanted & (1 << (flag.0 - PATHS - 1)) != 0),
                &mut |path| {
                    observed.push(path);
                    Some(())
                },
            );
            assert_eq!(observed, [Id(wanted + 1)]);
        }
    }
}
