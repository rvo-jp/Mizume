//! Synthesize a two-way dispatcher from a flag and retained observations.
use super::{
    delegation::forwarding_reads,
    synthesis::{MAX_TRIALS, pure_exports},
};
use crate::{
    check::validate,
    diagnostic::{Diagnostic, DispatchExample, DispatchSynthesisEvidence, SynthesisReturn},
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Literal, Node, ReturnValue, Type},
    native::{self, probe_return_examples},
};
use serde::Serialize;
use std::collections::BTreeMap;

const MAX_EXAMPLES: usize = 64;

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    hole: Id,
    flag: Id,
    when_false: Id,
    when_true: Id,
    candidate_functions: usize,
    retained_examples: usize,
}

struct Example<'a> {
    flag: bool,
    arguments: Vec<Input>,
    expected: &'a ReturnValue,
}

pub(crate) fn complete(
    graph: &mut Graph,
    target: Id,
    library: Id,
    flag: Id,
) -> Outcome<(Completion, Vec<Id>)> {
    validate(graph)?;
    let Some(Node::Function {
        params,
        body,
        returns,
        result,
        ..
    }) = graph.nodes.get(&target)
    else {
        return Err(expected_stub(target));
    };
    if !returns.is_native_scalar()
        || !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty())
        || !matches!(graph.nodes.get(result), Some(Node::Hole { .. }))
    {
        return Err(expected_stub(target));
    }
    let Some(position) = params
        .iter()
        .position(|&parameter| parameter == flag)
        .filter(|_| {
            matches!(
                graph.nodes.get(&flag),
                Some(Node::Parameter { ty: Type::Bool, .. })
            )
        })
    else {
        return Err(failure(
            "invalid_dispatch_flag",
            flag,
            "select a Boolean parameter of the target",
        ));
    };
    let body = *body;
    let hole = *result;
    let returns = *returns;
    let Some(Node::Module { exports, .. }) = graph.nodes.get(&library) else {
        return Err(failure(
            "expected_library",
            library,
            "select a module of reusable functions",
        ));
    };
    let mut forwarded = params.clone();
    forwarded.remove(position);
    let types: Vec<_> = forwarded
        .iter()
        .map(|id| graph.nodes[id].declared_type().unwrap())
        .collect();
    let cases = examples(graph, target, position)?;
    let candidates = pure_exports(graph, exports, returns, &types);
    if candidates.is_empty() || candidates.len() > MAX_TRIALS {
        return Err(failure(
            "invalid_dispatch_library",
            library,
            "select one to eight pure exports with the forwarded signature",
        ));
    }
    let [when_false, when_true] = choose(graph, target, position, &cases, &candidates)?;
    let mut trial = graph.clone();
    let initial = match returns {
        Type::I32 => Literal::Integer(0),
        Type::Bool => Literal::Boolean(false),
        Type::Size => Literal::Size { size: 0 },
        _ => unreachable!("dispatch requires a native scalar"),
    };
    let value = insert_node(&mut trial, initial.node())?;
    let result = insert_node(
        &mut trial,
        Node::Let {
            name: "result".into(),
            ty: returns,
            value,
        },
    )?;
    let mut branch = |function| {
        let args = forwarding_reads(&mut trial, &forwarded)?;
        let value = insert_node(&mut trial, Node::Call { function, args })?;
        let write = insert_node(
            &mut trial,
            Node::Set {
                binding: result,
                value,
            },
        )?;
        insert_node(
            &mut trial,
            Node::Block {
                statements: vec![write],
            },
        )
    };
    let then_block = branch(when_true)?;
    let else_block = branch(when_false)?;
    let condition = insert_node(&mut trial, Node::Read { binding: flag })?;
    let select = insert_node(
        &mut trial,
        Node::If {
            condition,
            then_block,
            else_block,
        },
    )?;
    trial.nodes.insert(
        body,
        Node::Block {
            statements: vec![result, select],
        },
    );
    trial.nodes.insert(hole, Node::Read { binding: result });
    let verified = native::verify(&trial)?.passed_requirements()?;
    let completion = Completion {
        function: target,
        hole,
        flag,
        when_false,
        when_true,
        candidate_functions: candidates.len(),
        retained_examples: cases.len(),
    };
    *graph = trial;
    Ok((completion, verified))
}

fn examples(graph: &Graph, target: Id, position: usize) -> Outcome<BTreeMap<Id, Example<'_>>> {
    let mut examples = BTreeMap::new();
    let mut flags = [false; 2];
    for (&id, node) in &graph.nodes {
        if let Node::Requirement {
            retained: true,
            targets,
            expected_result: Some(expected),
            inputs,
            substitute: None,
            ..
        } = node
            && targets.as_slice() == [target]
        {
            let mut arguments = inputs.clone();
            let Input::Bool(flag) = arguments.remove(position) else {
                unreachable!("validated Boolean input");
            };
            if examples.len() == MAX_EXAMPLES {
                return Err(failure(
                    "too_many_dispatch_examples",
                    target,
                    "a dispatch trial uses at most 64 retained examples",
                ));
            }
            flags[usize::from(flag)] = true;
            examples.insert(
                id,
                Example {
                    flag,
                    arguments,
                    expected,
                },
            );
        }
    }
    if !flags.into_iter().all(|present| present) {
        return Err(failure(
            "missing_dispatch_examples",
            target,
            "save a retained example for each value of the flag",
        ));
    }
    Ok(examples)
}

fn choose(
    graph: &Graph,
    target: Id,
    flag_position: usize,
    cases: &BTreeMap<Id, Example<'_>>,
    candidates: &[Id],
) -> Outcome<[Id; 2]> {
    let requests = candidates
        .iter()
        .flat_map(|candidate| {
            cases.iter().map(move |(&id, case)| {
                (
                    id,
                    std::slice::from_ref(candidate),
                    case.arguments.as_slice(),
                    case.expected,
                )
            })
        })
        .collect::<Vec<_>>();
    let mut inconclusive = Vec::new();
    let checked = if let Some(checked) = probe_return_examples(graph, &requests)? {
        checked
    } else {
        let mut checked = Vec::new();
        for (&function, cases) in candidates.iter().zip(requests.chunks(cases.len())) {
            if let Some(rows) = probe_return_examples(graph, cases)? {
                checked.extend(rows);
            } else {
                inconclusive.push(function);
            }
        }
        checked
    };
    let known = candidates
        .iter()
        .copied()
        .filter(|id| !inconclusive.contains(id))
        .collect::<Vec<_>>();
    let mut passing = [known.clone(), known];
    let mut observed = BTreeMap::new();
    for row in checked {
        let branch = usize::from(cases[&row.requirement].flag);
        if !row.passed {
            passing[branch].retain(|&function| function != row.result.function);
        }
        if let Some(value) = row.result.actual.as_ref().and_then(ReturnValue::scalar) {
            observed.insert((row.requirement, row.result.function), value);
        }
    }
    if inconclusive.is_empty()
        && let [[no], [yes]] = [passing[0].as_slice(), passing[1].as_slice()]
    {
        return Ok([*no, *yes]);
    }
    let (code, message) = if !inconclusive.is_empty() {
        (
            "dispatch_inconclusive",
            "at least one candidate did not finish a native check",
        )
    } else if passing.iter().any(Vec::is_empty) {
        (
            "no_satisfying_dispatch",
            "no pure export passes the saved examples for at least one flag value",
        )
    } else {
        (
            "ambiguous_dispatch",
            "more than one pure export passes for at least one flag value",
        )
    };
    let [when_false, when_true] = passing;
    let distinguishing_example = [(false, &when_false), (true, &when_true)]
        .into_iter()
        .filter(|(_, ids)| ids.len() > 1)
        .find_map(|(flag, ids)| {
            cases
                .iter()
                .filter(|(_, case)| case.flag != flag)
                .find_map(|(&id, _)| {
                    let returns: Vec<_> = ids
                        .iter()
                        .filter_map(|&function| {
                            observed
                                .get(&(id, function))
                                .map(|&actual| SynthesisReturn { function, actual })
                        })
                        .collect();
                    let first = returns.first()?.actual;
                    returns
                        .iter()
                        .any(|item| item.actual != first)
                        .then_some(DispatchExample {
                            from_requirement: id,
                            flag_position,
                            flag_value: flag,
                            returns,
                        })
                })
        });
    let mut diagnostic = Diagnostic::new(code, target, message);
    diagnostic.dispatch_synthesis = Some(Box::new(DispatchSynthesisEvidence {
        candidate_functions: candidates.len(),
        when_false,
        when_true,
        inconclusive,
        distinguishing_example,
    }));
    Err(vec![diagnostic])
}

fn expected_stub(id: Id) -> crate::kernel::Failure {
    failure(
        "expected_dispatch_stub",
        id,
        "select an empty scalar function with a result Hole",
    )
}
