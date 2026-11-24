//! Fit a change to one integer literal to the native observations of one function.
//! In this fragment every result changes by a fixed multiple of the literal change.
use super::returns::Check;
use crate::kernel::{Outcome, failure};
use crate::model::{Graph, Id, Literal, Node, Operator, Type};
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

// Solve k * (x - current) = difference modulo 2^32. An even k can admit
// several distinct replacements. Keep the entire residue class in the response.
fn solve(current: i32, k: u32, difference: u32) -> Option<Choice> {
    let shift = k.trailing_zeros();
    if k == 0 || difference.trailing_zeros() < shift {
        return None;
    }
    let odd = k >> shift;
    let mut inverse = 1u32;
    for _ in 0..5 {
        inverse = inverse.wrapping_mul(2u32.wrapping_sub(odd.wrapping_mul(inverse)));
    }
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
    bindings: &BTreeMap<Id, Weights>,
    depth: usize,
    visits: &mut usize,
) -> Option<Weights> {
    if depth >= MAX_DEPTH {
        return None;
    }
    *visits = visits.checked_sub(1)?;
    let mut child = |id| weights(graph, id, local, bindings, depth + 1, visits);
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
            let (expression, params) = result(graph, *function)?;
            let mut actuals = BTreeMap::new();
            for (&param, &arg) in params.iter().zip(args) {
                let value = child(arg)?;
                if !value.is_empty() {
                    actuals.insert(param, value);
                }
            }
            weights(graph, expression, false, &actuals, depth + 1, visits)
        }
        _ => None,
    }
}

pub(super) fn suggest(graph: &Graph, checks: &[Check]) -> Vec<Suggestion> {
    if checks.iter().all(|check| check.passed) {
        return Vec::new();
    }
    // Include passing examples of the same target: preserving one rules out any nonzero shift.
    let mut groups = BTreeMap::new();
    for check in checks {
        let observation = check.result;
        // The weights below are for the production call graph. A substituted example
        // of this target precludes a candidate derived from that ordinary graph.
        let difference = match (
            observation.substitute,
            observation.expected,
            observation.actual,
        ) {
            (None, Literal::Integer(wanted), Some(Literal::Integer(actual))) => {
                Some(wanted.wrapping_sub(actual) as u32)
            }
            _ => None,
        };
        let (count, agreed) = groups
            .entry(observation.function)
            .or_insert((0, difference));
        *count += 1;
        if *agreed != difference {
            *agreed = None;
        }
    }
    let mut reports = Vec::new();
    let mut visits = MAX_VISITS;
    for (function, (count, difference)) in groups {
        let Some(delta) = difference.filter(|d| *d != 0) else {
            continue;
        };
        let Some((expression, _)) = result(graph, function) else {
            continue;
        };
        if let Some(coefficients) =
            weights(graph, expression, true, &BTreeMap::new(), 0, &mut visits)
        {
            let alternatives: Vec<_> = coefficients
                .into_iter()
                .filter_map(|(literal, k)| {
                    let Node::I32 { value } = graph.nodes[&literal] else {
                        unreachable!()
                    };
                    Some(Site {
                        literal,
                        current: value,
                        choice: solve(value, k, delta)?,
                    })
                })
                .collect();
            if !alternatives.is_empty() {
                reports.push(Suggestion {
                    function,
                    checked_examples: count,
                    alternatives,
                });
            }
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

pub(crate) fn repair_literal(graph: &mut Graph) -> Outcome<(Applied, Vec<Id>)> {
    let report = super::verify(graph)?;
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
    let applied = Applied {
        function,
        literal: *literal,
        previous: *current,
        value: *value,
        checked_examples: group.checked_examples,
    };
    drop(report);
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
