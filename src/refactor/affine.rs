//! Construct a wrapping i32 affine expression from retained examples.
use super::{clear_function_body, retained_examples, retained_return_example, validate};
use crate::{
    diagnostic::{AffineSynthesisEvidence, AffineWitness},
    effects::EffectIndex,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Literal, Node, Operator, ReturnValue, Type},
    native::{self, equivalence, invert_odd_u32},
};
use serde::Serialize;
use serde_json::json;

const MAX_PARAMETERS: usize = 16;
const MAX_EXAMPLES: usize = 128;

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    hole: Id,
    constant: i32,
    coefficients: Vec<i32>,
    examples: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    reference: Option<Reference>,
}

#[derive(Serialize)]
struct Reference {
    commit: String,
    requirement: Id,
    generated_examples: usize,
}

fn signature(graph: &Graph, function: Id) -> Option<(&[Id], Id, Id)> {
    let Node::Function {
        params,
        body,
        returns: Type::I32,
        result,
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    (params.len() <= MAX_PARAMETERS
        && params
            .iter()
            .all(|id| graph.nodes[id].declared_type() == Some(Type::I32))
        && graph
            .function_memberships()
            .get(&function)
            .is_some_and(|member| member.exported))
    .then_some((params, *body, *result))
}

fn is_stub(graph: &Graph, body: Id, result: Id) -> bool {
    matches!(&graph.nodes[&body], Node::Block { statements } if statements.is_empty())
        && matches!(&graph.nodes[&result], Node::Hole { ty: Type::I32 })
}

pub(crate) fn from_reference(
    graph: &mut Graph,
    function: Id,
    approved: &Graph,
    commit: String,
) -> Outcome<(Completion, Vec<Id>)> {
    validate(graph)?;
    validate(approved)?;
    let invalid = || {
        failure(
            "invalid_affine_reference",
            function,
            "select the same public i32 function in both versions, with a pure reference and a pure or empty draft",
        )
    };
    let (parameters, body, result) = signature(graph, function).ok_or_else(invalid)?;
    let (original, _, _) = signature(approved, function).ok_or_else(invalid)?;
    if parameters.len() != original.len()
        || !EffectIndex::build(approved, false).is_pure(function)
        || (!is_stub(graph, body, result) && !EffectIndex::build(graph, false).is_pure(function))
    {
        return Err(invalid());
    }
    let zero = vec![Input::I32(0); parameters.len()];
    let inputs = std::iter::once(zero.clone())
        .chain((0..parameters.len()).map(|index| {
            let mut basis = zero.clone();
            basis[index] = Input::I32(1);
            basis
        }))
        .collect::<Vec<_>>();
    let targets = [function];
    let sample_type = ReturnValue::from(Literal::Integer(0));
    let cases: Vec<_> = inputs
        .iter()
        .map(|point| (function, targets.as_slice(), point.as_slice(), &sample_type))
        .collect();
    let unavailable = || {
        failure(
            "affine_reference_observation_failed",
            function,
            "the approved implementation did not return its basis observations",
        )
    };
    let observed = native::probe_return_examples(approved, &cases)?.ok_or_else(unavailable)?;
    if observed.len() != inputs.len() {
        return Err(unavailable());
    }
    let mut trial = graph.clone();
    clear_function_body(&mut trial, function);
    let saved: Vec<_> = retained_examples(graph)
        .filter(|example| example.target == function)
        .collect();
    let mut generated_examples = 0;
    for (input, row) in inputs.into_iter().zip(observed) {
        let actual = row.result.actual.ok_or_else(unavailable)?;
        if !saved
            .iter()
            .any(|example| example.inputs == input && *example.expected == actual)
        {
            insert_node(
                &mut trial,
                retained_return_example(
                    function,
                    format!("Keep an affine basis observation from {commit}"),
                    input,
                    actual,
                ),
            )?;
            generated_examples += 1;
        }
    }
    let (mut completed, verified) = complete(&mut trial, function)?;
    let evidence = equivalence::compare(approved, &trial, function)?;
    if !matches!(evidence, equivalence::Equivalence::Equivalent) {
        let mut issues = failure(
            "affine_reference_unproved",
            function,
            "the fitted expression must preserve every return of the approved implementation",
        );
        issues[0].result_equivalence = Some(Box::new(json!(evidence)));
        return Err(issues);
    }

    let existing = trial.nodes.iter().find_map(|(&id, node)| {
        matches!(node, Node::Requirement { targets, retained: true,
            preserve_result_from: Some(source), .. } if targets.as_slice() == [function] && *source == commit)
            .then_some(id)
    });
    let requirement = if let Some(id) = existing {
        id
    } else {
        insert_node(
            &mut trial,
            Node::Requirement {
                retained: true,
                preserve_reference: false,
                preserve_result_from: Some(commit.clone()),
                postcondition: None,
                delegation: None,
                allowed_file_effects: None,
                file_read_limits: None,
                forbid_calls: None,
                parameter_flow: None,
                statement: "Preserve every return of the approved implementation".into(),
                targets: vec![function],
                expected_result: None,
                substitute: None,
                exit_code: None,
                inputs: Vec::new(),
                files: None,
            },
        )?
    };
    validate(&trial)?;
    completed.reference = Some(Reference {
        commit,
        requirement,
        generated_examples,
    });
    *graph = trial;
    Ok((completed, verified))
}

pub(crate) fn complete(graph: &mut Graph, function: Id) -> Outcome<(Completion, Vec<Id>)> {
    validate(graph)?;
    let invalid = || {
        failure(
            "invalid_affine_target",
            function,
            "select an empty public function with an i32 result Hole and at most 16 i32 parameters",
        )
    };
    let (params, body, result) = signature(graph, function).ok_or_else(invalid)?;
    if !is_stub(graph, body, result) {
        return Err(invalid());
    }

    let mut rows = Vec::new();
    for sample in retained_examples(graph).filter(|example| example.target == function) {
        if rows.len() == MAX_EXAMPLES {
            return Err(failure(
                "affine_example_limit",
                function,
                "use at most 128 retained affine examples",
            ));
        }
        let mut row = vec![1];
        row.extend(sample.inputs.iter().map(|input| {
            let Input::I32(value) = *input else {
                unreachable!("validated i32 affine input");
            };
            value as u32
        }));
        let Some(Literal::Integer(expected)) = sample.expected.scalar() else {
            unreachable!("validated i32 affine result");
        };
        row.push(expected as u32);
        rows.push(row);
    }
    let examples = rows.len();
    if examples == 0 {
        return Err(failure(
            "missing_affine_examples",
            function,
            "retain expected results for this function first",
        ));
    }
    let anchor: Vec<_> = rows[0][1..params.len() + 1]
        .iter()
        .map(|&bits| bits as i32)
        .collect();
    let coefficients = match solve(rows, params.len() + 1) {
        Solution::Unique(values) => values,
        Solution::Inconsistent => {
            return Err(failure(
                "inconsistent_affine_examples",
                function,
                "no wrapping i32 affine expression satisfies all retained examples",
            ));
        }
        Solution::Ambiguous {
            first,
            second,
            parity_rank,
        } => {
            let mut errors = failure(
                "underdetermined_affine_expression",
                function,
                "the affine family needs more independent input observations",
            );
            errors[0].affine_synthesis = Some(Box::new(AffineSynthesisEvidence {
                examples,
                independent_inputs_needed: params.len() + 1 - parity_rank,
                witness: witness(&first, &second, anchor),
            }));
            return Err(errors);
        }
    };

    let mut trial = graph.clone();
    let expression = expression(&mut trial, params, &coefficients)?;
    trial.nodes.insert(result, expression);
    validate(&trial)?;
    let verified = native::verify(&trial)?.passed_requirements()?;
    let completion = Completion {
        function,
        hole: result,
        constant: coefficients[0] as i32,
        coefficients: coefficients[1..].iter().map(|&bits| bits as i32).collect(),
        examples,
        reference: None,
    };
    *graph = trial;
    Ok((completion, verified))
}

fn expression(graph: &mut Graph, params: &[Id], values: &[u32]) -> Outcome<Node> {
    let mut expression = Node::I32 {
        value: values[0] as i32,
    };
    for (&param, &weight) in params.iter().zip(&values[1..]) {
        if weight == 0 {
            continue;
        }
        let read = Node::Read { binding: param };
        let term = if weight == 1 {
            read
        } else {
            Node::Binary {
                op: Operator::Multiply,
                left: insert_node(
                    graph,
                    Node::I32 {
                        value: weight as i32,
                    },
                )?,
                right: insert_node(graph, read)?,
            }
        };
        expression = if matches!(expression, Node::I32 { value: 0 }) {
            term
        } else {
            Node::Binary {
                op: Operator::Add,
                left: insert_node(graph, expression)?,
                right: insert_node(graph, term)?,
            }
        };
    }
    Ok(expression)
}

#[derive(Debug, PartialEq)]
enum Solution {
    Inconsistent,
    Unique(Vec<u32>),
    Ambiguous {
        first: Vec<u32>,
        second: Vec<u32>,
        parity_rank: usize,
    },
}

fn solve(mut rows: Vec<Vec<u32>>, width: usize) -> Solution {
    let mut columns: Vec<_> = (0..width).collect();
    let mut pivots = Vec::new();
    while pivots.len() < width && pivots.len() < rows.len() {
        let next = pivots.len();
        let Some((row, column, shift)) = rows
            .iter()
            .enumerate()
            .skip(next)
            .flat_map(|(row, values)| {
                values[..width]
                    .iter()
                    .enumerate()
                    .skip(next)
                    .map(move |(column, value)| (row, column, value.trailing_zeros()))
            })
            .min_by_key(|&(_, _, shift)| shift)
            .filter(|&(_, _, shift)| shift < u32::BITS)
        else {
            break;
        };
        rows.swap(next, row);
        columns.swap(next, column);
        for row in &mut rows {
            row.swap(next, column);
        }
        let (processed, remaining) = rows.split_at_mut(next + 1);
        let pivot = &mut processed[next];
        let inverse = invert_odd_u32(pivot[next] >> shift);
        for item in &mut pivot[next..] {
            *item = item.wrapping_mul(inverse);
        }
        // The least valuation pivot divides every remaining coefficient.
        for row in remaining {
            let scale = row[next] >> shift;
            for (value, &source) in row[next..].iter_mut().zip(&pivot[next..]) {
                *value = value.wrapping_sub(scale.wrapping_mul(source));
            }
        }
        pivots.push(shift);
    }
    if rows[pivots.len()..].iter().any(|row| row[width] != 0) {
        return Solution::Inconsistent;
    }
    let mut first = vec![0; width];
    if !finish(&rows, &pivots, &mut first) {
        return Solution::Inconsistent;
    }

    let parity_rank = pivots.iter().filter(|&&shift| shift == 0).count();
    let reorder = |values: &[u32]| {
        let mut ordered = vec![0; width];
        for (&column, &value) in columns.iter().zip(values) {
            ordered[column] = value;
        }
        ordered
    };
    if parity_rank == width {
        return Solution::Unique(reorder(&first));
    }
    // A free coordinate or an even pivot admits a high-bit change.
    // Recompute earlier rows while keeping this chosen difference.
    let mut second = first.clone();
    second[parity_rank] ^= 1 << 31;
    assert!(finish(&rows, &pivots[..parity_rank], &mut second));
    Solution::Ambiguous {
        first: reorder(&first),
        second: reorder(&second),
        parity_rank,
    }
}

fn finish(rows: &[Vec<u32>], pivots: &[u32], answer: &mut [u32]) -> bool {
    let width = answer.len();
    for index in (0..pivots.len()).rev() {
        let row = &rows[index];
        let shift = pivots[index];
        let rhs = row[index + 1..width]
            .iter()
            .zip(&answer[index + 1..])
            .fold(row[width], |rest, (&a, &x)| {
                rest.wrapping_sub(a.wrapping_mul(x))
            });
        if rhs.trailing_zeros() < shift {
            return false;
        }
        answer[index] = rhs >> shift;
    }
    true
}

fn witness(first: &[u32], second: &[u32], mut inputs: Vec<i32>) -> AffineWitness {
    // Both fits agree at the first observation. Changing one differing
    // coordinate by one supplies a new independent row modulo two.
    let parameter = first[1..]
        .iter()
        .zip(&second[1..])
        .position(|(left, right)| left != right)
        .expect("different fits agree at the observed input");
    inputs[parameter] = inputs[parameter].checked_add(1).unwrap_or(i32::MAX - 1);
    let output = |fit: &[u32]| {
        inputs
            .iter()
            .zip(&fit[1..])
            .fold(fit[0], |sum, (&input, &coefficient)| {
                sum.wrapping_add((input as u32).wrapping_mul(coefficient))
            }) as i32
    };
    let results = [output(first), output(second)];
    AffineWitness { inputs, results }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restores_coefficient_order_and_detects_incompatible_overdetermination() {
        let consistent = vec![vec![2, 1, 9], vec![1, 0, 3], vec![3, 2, 15]];
        assert_eq!(solve(consistent.clone(), 2), Solution::Unique(vec![3, 3]));
        let mut inconsistent = consistent;
        inconsistent[2][2] = 16;
        assert_eq!(solve(inconsistent, 2), Solution::Inconsistent);
    }

    #[test]
    fn modular_elimination_matches_exhaustive_two_bit_systems() {
        let cases: Vec<_> = (0u32..4)
            .flat_map(|a| (0..4).flat_map(move |b| (0..4).map(move |c| [a, b, c])))
            .collect();
        let matches = |[a, b, c]: [u32; 3], x: u32, y: u32| {
            a.wrapping_mul(x).wrapping_add(b.wrapping_mul(y)) & 3 == c
        };
        for &first in &cases {
            for &second in &cases {
                let exact =
                    (0..4).any(|x| (0..4).any(|y| matches(first, x, y) && matches(second, x, y)));
                let embedded = [first, second]
                    .into_iter()
                    .map(|row| row.into_iter().map(|value| value << 30).collect())
                    .collect();
                match solve(embedded, 2) {
                    Solution::Inconsistent => assert!(!exact, "{first:?}, {second:?}"),
                    Solution::Ambiguous {
                        first: a,
                        second: b,
                        parity_rank,
                    } => {
                        assert!(exact);
                        assert_eq!(parity_rank, 0);
                        assert_ne!(a, b);
                        for candidate in [a, b] {
                            assert!(matches(first, candidate[0], candidate[1]));
                            assert!(matches(second, candidate[0], candidate[1]));
                        }
                    }
                    Solution::Unique(_) => {
                        panic!("a two-bit system leaves the high coefficients open")
                    }
                }
            }
        }
    }
}
