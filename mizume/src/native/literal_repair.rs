//! Fit a change to one integer literal to the native observations of one function.
//! In this fragment every result changes by a fixed multiple of the literal change.
use super::returns::Check;
use crate::kernel::{Outcome, failure};
use crate::model::{Graph, Id, Literal, Node, Operator, Substitution, Type};
use serde::Serialize;
use std::collections::BTreeMap;

const MAX_SITES: usize = 8;
const MAX_DEPTH: usize = 48;
const MAX_VISITS: usize = 4096;
const MAX_REPORTS: usize = 8;

type Weights = BTreeMap<Id, u32>;

#[derive(Serialize)]
pub(super) struct Suggestion {
    function: Id,
    checked_examples: usize,
    alternatives: Vec<Site>,
}

#[derive(Serialize)]
struct Site {
    literal: Id,
    current: i32,
    #[serde(flatten)]
    choice: Choice,
}

#[derive(Serialize, Debug, PartialEq)]
#[serde(untagged)]
enum Choice {
    Unique { value: i32 },
    Congruence { residue: u32, modulus: u64 },
}

impl Choice {
    const ANY: Self = Self::Congruence {
        residue: 0,
        modulus: 1,
    };

    fn residue_and_modulus(&self) -> (u64, u64) {
        match *self {
            Self::Unique { value } => (u64::from(value as u32), 1u64 << 32),
            Self::Congruence { residue, modulus } => (u64::from(residue), modulus),
        }
    }

    fn intersect(self, other: Self) -> Option<Self> {
        let (a, m) = self.residue_and_modulus();
        let (b, n) = other.residue_and_modulus();
        // Every modulus divides 2^32. Compatible classes intersect in the more restrictive one.
        (a % m.min(n) == b % m.min(n)).then_some(if m >= n { self } else { other })
    }
}

// Solve k * (x - current) = difference modulo 2^32. An even k can admit
// several distinct replacements. Keep the entire residue class in the response.
fn solve(current: i32, k: u32, difference: u32) -> Option<Choice> {
    let shift = k.trailing_zeros();
    if k == 0 {
        return (difference == 0).then_some(Choice::ANY);
    }
    if difference.trailing_zeros() < shift {
        return None;
    }
    let inverse = invert_odd_u32(k >> shift);
    let value = (current as u32).wrapping_add(inverse.wrapping_mul(difference >> shift));
    Some(if shift == 0 {
        Choice::Unique {
            value: value as i32,
        }
    } else {
        let modulus = 1u64 << (32 - shift);
        Choice::Congruence {
            residue: value & (modulus - 1) as u32,
            modulus,
        }
    })
}

pub(crate) fn invert_odd_u32(odd: u32) -> u32 {
    debug_assert_eq!(odd & 1, 1);
    let mut inverse = 1u32;
    for _ in 0..5 {
        inverse = inverse.wrapping_mul(2u32.wrapping_sub(odd.wrapping_mul(inverse)));
    }
    inverse
}

fn result(graph: &Graph, function: Id) -> Option<(Id, &[Id])> {
    let Node::Function {
        body,
        result,
        returns: Type::I32,
        params,
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        .then_some((*result, params))
}

fn weights(
    graph: &Graph,
    id: Id,
    local: bool,
    substitute: Option<Substitution>,
    bindings: &BTreeMap<Id, Weights>,
    depth: usize,
    visits: &mut usize,
) -> Option<Weights> {
    if depth >= MAX_DEPTH {
        return None;
    }
    *visits = visits.checked_sub(1)?;
    let mut child = |id| weights(graph, id, local, substitute, bindings, depth + 1, visits);
    match &graph.nodes[&id] {
        Node::I32 { .. } if local => Some(BTreeMap::from([(id, 1)])),
        Node::I32 { .. } => Some(Weights::new()),
        Node::Read { binding } => Some(bindings.get(binding).cloned().unwrap_or_default()),
        Node::Binary {
            op: op @ (Operator::Add | Operator::Subtract),
            left,
            right,
        } => {
            let mut sum = child(*left)?;
            for (site, coefficient) in child(*right)? {
                let value = sum.entry(site).or_default();
                *value = match op {
                    Operator::Add => value.wrapping_add(coefficient),
                    _ => value.wrapping_sub(coefficient),
                };
            }
            (sum.len() <= MAX_SITES).then_some(sum)
        }
        Node::Call { function, args } => {
            let target = substitute
                .filter(|s| s.function == *function)
                .map_or(*function, |s| s.replacement);
            let (expression, params) = result(graph, target)?;
            let args = graph.invocation(*function, args)?.arguments;
            let mut actuals = BTreeMap::new();
            for (&param, &arg) in params.iter().zip(args.iter()) {
                let value = child(arg)?;
                if !value.is_empty() {
                    actuals.insert(param, value);
                }
            }
            weights(
                graph,
                expression,
                false,
                substitute,
                &actuals,
                depth + 1,
                visits,
            )
        }
        _ => None,
    }
}

#[derive(Default)]
struct Observations {
    count: usize,
    differences: BTreeMap<Option<Substitution>, Option<u32>>,
}

fn fit(
    graph: &Graph,
    function: Id,
    observations: Observations,
    visits: &mut usize,
) -> Option<Suggestion> {
    let (expression, _) = result(graph, function)?;
    if !observations
        .differences
        .values()
        .any(|delta| delta.is_some_and(|d| d != 0))
    {
        return None;
    }
    let mut constraints = Vec::new();
    for (substitute, difference) in observations.differences {
        let difference = difference?;
        let coefficients = weights(
            graph,
            expression,
            true,
            substitute,
            &BTreeMap::new(),
            0,
            visits,
        )?;
        constraints.push((difference, coefficients));
    }
    // A location that cannot change this failing result cannot fix the target.
    let (_, failed) = constraints
        .iter()
        .find(|(difference, _)| *difference != 0)?;
    let alternatives: Vec<_> = failed
        .keys()
        .filter_map(|&literal| {
            let Node::I32 { value: current } = graph.nodes[&literal] else {
                unreachable!("weights refer to local integer literals")
            };
            let choice = constraints
                .iter()
                .try_fold(Choice::ANY, |known, (delta, weights)| {
                    let k = weights.get(&literal).copied().unwrap_or(0);
                    known.intersect(solve(current, k, *delta)?)
                })?;
            Some(Site {
                literal,
                current,
                choice,
            })
        })
        .collect();
    (!alternatives.is_empty()).then_some(Suggestion {
        function,
        checked_examples: observations.count,
        alternatives,
    })
}

pub(super) fn suggest(graph: &Graph, checks: &[Check]) -> Vec<Suggestion> {
    if checks.iter().all(|check| check.passed) {
        return Vec::new();
    }
    let mut groups = BTreeMap::<Id, Observations>::new();
    for check in checks {
        let observation = &check.result;
        let difference = match (
            observation.expected.scalar(),
            observation
                .actual
                .as_ref()
                .and_then(|result| result.scalar()),
        ) {
            (Some(Literal::Integer(wanted)), Some(Literal::Integer(actual)))
                if observation.outputs.is_empty() =>
            {
                Some(wanted.wrapping_sub(actual) as u32)
            }
            _ => None,
        };
        let group = groups.entry(observation.function).or_default();
        group.count += 1;
        let agreed = group
            .differences
            .entry(observation.substitute)
            .or_insert(difference);
        if *agreed != difference {
            *agreed = None;
        }
    }
    let mut reports = Vec::new();
    let mut visits = MAX_VISITS;
    for (function, observations) in groups {
        if let Some(report) = fit(graph, function, observations, &mut visits) {
            reports.push(report);
        }
        if visits == 0 || reports.len() == MAX_REPORTS {
            break;
        }
    }
    reports
}

#[derive(Serialize)]
pub(crate) struct Applied {
    function: Id,
    literal: Id,
    previous: i32,
    value: i32,
    checked_examples: usize,
}

pub(super) fn select(report: &super::Verification<'_>) -> Outcome<Applied> {
    let mut failures = report.function_checks.iter().filter(|check| !check.passed);
    let function = failures
        .next()
        .ok_or_else(|| {
            failure(
                "no_failing_function_example",
                None,
                "an integer function example must fail to select a literal repair",
            )
        })?
        .result
        .function;
    if failures.any(|check| check.result.function != function) {
        return Err(failure(
            "ambiguous_literal_repair",
            function,
            "several public functions have failing examples; inspect verify before choosing an edit",
        ));
    }
    let [group] = report.literal_repairs.as_slice() else {
        return Err(failure(
            "no_literal_repair",
            function,
            "no supported local one-literal repair fits all target examples",
        ));
    };
    let [
        Site {
            literal,
            current,
            choice: Choice::Unique { value },
        },
    ] = group.alternatives.as_slice()
    else {
        return Err(failure(
            "ambiguous_literal_repair",
            function,
            "more than one location or value fits the target examples; inspect verify",
        ));
    };
    Ok(Applied {
        function,
        literal: *literal,
        previous: *current,
        value: *value,
        checked_examples: group.checked_examples,
    })
}

pub(crate) fn repair_literal(graph: &mut Graph) -> Outcome<(Applied, Vec<Id>)> {
    let applied = select(&super::verify(graph)?)?;
    // Only this scalar changes. Restore the exact draft if any native or structural check refuses it.
    graph.nodes.insert(
        applied.literal,
        Node::I32 {
            value: applied.value,
        },
    );
    match super::verify(graph).and_then(|report| report.passed_requirements()) {
        Ok(passed) => Ok((applied, passed)),
        Err(errors) => {
            graph.nodes.insert(
                applied.literal,
                Node::I32 {
                    value: applied.previous,
                },
            );
            Err(errors)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paired_modular_constraints_match_exhaustive_low_bits() {
        let old = -3;
        for (k, m) in [(0u32, 2u32), (2, 4), (4, 2), (8, 8), (3, 2)] {
            for (delta, second) in [(0u32, 0u32), (4, 8), (4, 4), (8, 4), (3, 2), (16, 16)] {
                let combined = solve(old, k << 24, delta << 24)
                    .and_then(|one| one.intersect(solve(old, m << 24, second << 24)?));
                for x in 0..256u32 {
                    let change = x.wrapping_sub(old as u32);
                    let valid = change.wrapping_mul(k) % 256 == delta
                        && change.wrapping_mul(m) % 256 == second;
                    let reported = combined.as_ref().is_some_and(|c| {
                        let (residue, modulus) = c.residue_and_modulus();
                        u64::from(x) % modulus == residue
                    });
                    assert_eq!(valid, reported);
                }
            }
        }
        assert_eq!(
            Choice::Unique { value: -1 }.intersect(Choice::Congruence {
                residue: 2_147_483_647,
                modulus: 1 << 31
            }),
            Some(Choice::Unique { value: -1 })
        );
    }

    #[test]
    fn modular_solutions_match_independent_low_bit_enumeration() {
        // Scaling k and delta by 2^24 makes all 256 low-byte values exhaustively testable.
        // Replacement bits 8..31 can vary freely.
        let old = -209;
        for slope in [0u32, 1, 2, 3, 4, 127, 128, 255] {
            for delta in 1..256u32 {
                let choice = solve(old, slope << 24, delta << 24);
                for x in 0..256u32 {
                    let satisfies = slope.wrapping_mul(x.wrapping_sub(old as u32)) % 256 == delta;
                    let reported = match choice {
                        Some(Choice::Congruence { residue, modulus }) => {
                            u64::from(x) % modulus == u64::from(residue)
                        }
                        Some(Choice::Unique { .. }) => panic!("upper 24 bits are free"),
                        None => false,
                    };
                    assert_eq!(reported, satisfies, "k={slope}, delta={delta}, x={x}");
                }
            }
        }
        for k in [1u32, 3, 5, u32::MAX, 0x8000_0001] {
            for next in [i32::MIN, i32::MAX, 0, -1] {
                let delta = k.wrapping_mul(next.wrapping_sub(old) as u32);
                assert_eq!(solve(old, k, delta), Some(Choice::Unique { value: next }));
            }
        }
    }
}
