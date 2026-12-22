//! Establish a total, unique path value from conditional permissions.
use super::{FileRoles, PathSite, permits};
use crate::{
    check::MAX_DEPTH,
    effects::MAX_GUARDED_WORK,
    kernel::{Outcome, failure, insert_node},
    model::{FileEffect, Graph, Id, Node, Type},
};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BTreeSet},
};

pub(super) struct ModeChoice {
    pub(super) requirements: BTreeSet<Id>,
    pub(super) decision: Decision,
    pub(super) inserted: usize,
}

pub(in crate::effects) enum ChoiceFailure {
    NotUnique,
    WorkLimit,
}

#[derive(Debug)]
pub(crate) enum Decision {
    Bind(Id),
    Branch {
        guard: Id,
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
        choice: &ModeChoice,
        graph: &mut Graph,
        site: &PathSite,
    ) -> Outcome<Node> {
        charge(&mut self.remaining, choice.inserted).map_err(|_| {
            failure(
                "file_policy_work_limit",
                site.path,
                "completing the file selections would exceed the edit work budget",
            )
        })?;
        graph
            .next_id
            .checked_add(choice.inserted as u32)
            .ok_or_else(|| failure("id_exhausted", site.path, "no more node IDs are available"))?;
        let node = choice.decision.node(graph)?;
        self.requirements.extend(
            choice
                .requirements
                .iter()
                .map(|&requirement| (site.function, requirement)),
        );
        Ok(node)
    }
}

impl Decision {
    pub(in crate::effects) fn visit_bindings(
        &self,
        guard_value: &mut impl FnMut(Id) -> Option<bool>,
        visit: &mut impl FnMut(Id) -> Option<()>,
    ) -> Option<()> {
        match self {
            Self::Bind(binding) => visit(*binding),
            Self::Branch {
                guard,
                when_true,
                when_false,
            } => {
                let value = guard_value(*guard);
                if value != Some(false) {
                    when_true.visit_bindings(guard_value, visit)?;
                }
                if value != Some(true) {
                    when_false.visit_bindings(guard_value, visit)?;
                }
                Some(())
            }
        }
    }

    fn node(&self, graph: &mut Graph) -> Outcome<Node> {
        match self {
            Self::Bind(binding) => Ok(Node::Read { binding: *binding }),
            Self::Branch {
                guard,
                when_true,
                when_false,
            } => {
                let condition = insert_node(graph, Node::Read { binding: *guard })?;
                let yes = when_true.node(graph)?;
                let when_true = insert_node(graph, yes)?;
                let no = when_false.node(graph)?;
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
    binding: Id,
    conditions: BTreeMap<Id, bool>,
}

pub(super) fn plan(
    graph: &Graph,
    roles: &FileRoles<'_>,
    params: &[Id],
    effects: &[FileEffect],
    remaining: &mut usize,
) -> Result<ModeChoice, ChoiceFailure> {
    let mut requirements = BTreeSet::new();
    let mut cases = Vec::new();
    let unconditional_work = roles.rules().count().saturating_mul(effects.len());
    for &parameter in params {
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
            if let Some(&(required, previous)) = conditions.get(&guard.parameter) {
                if required == guard.equals {
                    requirements.extend([previous, rule.requirement]);
                    possible = false;
                    break;
                }
            } else {
                conditions.insert(guard.parameter, (!guard.equals, rule.requirement));
            }
        }
        if possible {
            cases.push(Case {
                binding: parameter,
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
    prove_partition(&cases, remaining)?;
    let references: Vec<_> = cases.iter().collect();
    let (decision, inserted) = decision_tree(&references, &mut BTreeSet::new(), remaining)?;
    Ok(ModeChoice {
        requirements,
        decision,
        inserted,
    })
}

fn prove_partition(cases: &[Case], remaining: &mut usize) -> Result<(), ChoiceFailure> {
    let guard_count = cases
        .iter()
        .flat_map(|case| case.conditions.keys())
        .collect::<BTreeSet<_>>()
        .len();

    // Each case fixes some of the guards. Add its volume as a binary
    // exponent, carrying equal powers without computing 2^guard_count.
    let mut volume = BTreeSet::new();
    for case in cases {
        charge(remaining, case.conditions.len() + 1)?;
        let mut exponent = guard_count - case.conditions.len();
        while !volume.insert(exponent) {
            charge(remaining, 1)?;
            volume.remove(&exponent);
            exponent += 1;
            if exponent > guard_count {
                return Err(ChoiceFailure::NotUnique);
            }
        }
    }
    if volume.len() != 1 || !volume.contains(&guard_count) {
        return Err(ChoiceFailure::NotUnique);
    }
    for (at, case) in cases.iter().enumerate() {
        for other in &cases[..at] {
            let (shorter, longer) = if case.conditions.len() <= other.conditions.len() {
                (&case.conditions, &other.conditions)
            } else {
                (&other.conditions, &case.conditions)
            };
            charge(remaining, shorter.len() + 1)?;
            if !shorter
                .iter()
                .any(|(guard, value)| longer.get(guard).is_some_and(|seen| seen != value))
            {
                return Err(ChoiceFailure::NotUnique);
            }
        }
    }
    Ok(())
}

fn decision_tree(
    cases: &[&Case],
    tested: &mut BTreeSet<Id>,
    remaining: &mut usize,
) -> Result<(Decision, usize), ChoiceFailure> {
    if let [only] = cases {
        return Ok((Decision::Bind(only.binding), 0));
    }
    if tested.len() >= MAX_DEPTH {
        return Err(ChoiceFailure::WorkLimit);
    }
    let mut counts = BTreeMap::<Id, [usize; 2]>::new();
    for case in cases {
        charge(remaining, case.conditions.len() + 1)?;
        for (&guard, &value) in &case.conditions {
            if !tested.contains(&guard) {
                counts.entry(guard).or_default()[usize::from(value)] += 1;
            }
        }
    }
    // Prefer a guard that duplicates fewer cases between subtrees.
    let (guard, _) = counts
        .into_iter()
        .max_by_key(|&(guard, [no, yes])| (no + yes, no.min(yes), Reverse(guard)))
        .ok_or(ChoiceFailure::NotUnique)?;
    tested.insert(guard);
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
        decision_tree(&reachable, tested, remaining)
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
