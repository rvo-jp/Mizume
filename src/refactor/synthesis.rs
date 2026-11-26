//! Complete a pure forwarding call from a bounded set of library implementations.
use super::delegation::forwarding_reads;
use crate::{
    check::{signature_matches, validate},
    diagnostic::{
        CallSynthesisEvidence, ComputedSynthesisExample, Diagnostic, SeparatingExample,
        SynthesisReturn,
    },
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Node, ReturnValue, Type},
    native::{
        self, FunctionEvidence,
        equivalence::{self, Equivalence, Postcondition},
    },
    review::{proofs, result_equivalence},
};
use serde::Serialize;
use serde_json::json;
use std::{collections::BTreeMap, path::Path, sync::Arc};

pub(super) const MAX_TRIALS: usize = 8;

pub(super) fn pure_exports(
    graph: &Graph,
    exports: &[Id],
    returns: Type,
    types: &[Type],
) -> Vec<Id> {
    let effects = EffectIndex::build(graph, false);
    exports
        .iter()
        .copied()
        .filter(|&id| {
            signature_matches(graph, id, returns, types.iter().copied()) && effects.is_pure(id)
        })
        .collect()
}

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    hole: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    call: Option<Id>,
    callee: Id,
    native_trials: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    equivalence_trials: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_equivalence: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    postcondition_trials: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_postcondition: Option<usize>,
}

pub(crate) fn complete(
    graph: &mut Graph,
    target: Id,
    library: Id,
    snapshot: &Path,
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
    let stub = (returns.is_native_scalar() || matches!(returns, Type::Record(_)))
        && matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        && matches!(&graph.nodes[result], Node::Hole { .. });
    let update = equivalence::byte_update(graph, target);
    if !stub && update.is_none() {
        return Err(expected_stub(target));
    }
    let call = update.as_ref().map_or(*result, |update| update.call);
    let Some(Node::Module { exports, .. }) = graph.nodes.get(&library) else {
        return Err(failure(
            "expected_library",
            library,
            "select a module of reusable functions",
        ));
    };
    let examples = graph.nodes.values().any(|node| {
        matches!(node, Node::Requirement {
            retained: true, targets, expected_result: Some(_), substitute: None, ..
        } if targets.as_slice() == [target])
    });
    let equivalence = graph.nodes.values().any(|node| {
        matches!(node, Node::Requirement { targets, preserve_result_from: Some(_), .. }
            if targets.as_slice() == [target])
    });
    if update.is_some() && !equivalence {
        return Err(failure(
            "missing_synthesis_equivalence",
            target,
            "retain the approved result of the public byte traversal before replacing its update",
        ));
    }
    let postconditions = graph.nodes.values().any(|node| {
        matches!(node, Node::Requirement { targets, postcondition: Some(_), .. }
            if targets.as_slice() == [target])
    });
    if !examples && !equivalence && !postconditions {
        return Err(failure(
            "missing_synthesis_examples",
            target,
            "save a retained example or approved proof for this public function first",
        ));
    }
    let native_checks = examples
        || graph.nodes.values().any(|node| {
            matches!(
                node,
                Node::Requirement {
                    expected_result: Some(_),
                    ..
                } | Node::Requirement {
                    exit_code: Some(_),
                    ..
                }
            )
        });
    let types: Vec<_> = if update.is_some() {
        vec![Type::I32, Type::I32]
    } else {
        params
            .iter()
            .map(|id| {
                let Node::Parameter { ty, .. } = graph.nodes[id] else {
                    unreachable!("parameter containment was validated");
                };
                ty
            })
            .collect()
    };
    let candidates = pure_exports(graph, exports, *returns, &types);
    let candidate_count = candidates.len();
    if candidate_count == 0 || candidate_count > MAX_TRIALS {
        let (code, message) = if candidate_count == 0 {
            (
                "no_synthesis_candidates",
                "the module has no complete pure export with this signature",
            )
        } else {
            (
                "too_many_synthesis_candidates",
                "select a module with at most eight matching exports",
            )
        };
        return Err(diagnose(
            code,
            target,
            message,
            candidate_count,
            Vec::new(),
            Vec::new(),
            None,
        ));
    }

    let mut trial = graph.clone();
    let args = match update {
        Some(update) => update.args.to_vec(),
        None => forwarding_reads(&mut trial, params)?,
    };
    let mut previous = None;
    let mut inconclusive = Vec::new();
    let mut native_trials = 0;
    let mut equivalence_trials = 0;
    let mut eliminated_by_equivalence = 0;
    let mut result_conflict = None;
    let mut unresolved_proof = None;
    let mut postcondition_trials = 0;
    let mut eliminated_by_postcondition = 0;
    let mut postcondition_conflict = None;
    let mut unresolved_postcondition = None;
    let mut passing = Vec::new();
    let mut verified = Vec::new();
    for callee in candidates {
        trial.nodes.insert(
            call,
            Node::Call {
                function: callee,
                args: args.clone(),
            },
        );
        if validate(&trial).is_err() {
            continue;
        }
        let mut unresolved_equality_check = None;
        let mut unresolved_postcondition_check = None;
        if equivalence {
            equivalence_trials += 1;
            let checks = result_equivalence::check(
                snapshot,
                &trial,
                result_equivalence::Selection::DirectFunction(target),
                None,
            );
            if let Some(conflict) = checks
                .iter()
                .find(|proof| matches!(proof.result, Equivalence::Different { .. }))
            {
                eliminated_by_equivalence += 1;
                result_conflict.get_or_insert_with(|| json!({"candidate":callee,"check":conflict}));
                continue;
            }
            if let Some(issue) = checks
                .iter()
                .find(|proof| !matches!(proof.result, Equivalence::Equivalent))
            {
                unresolved_equality_check = Some(json!({"candidate":callee,"check":issue}));
            }
        }
        if postconditions {
            postcondition_trials += 1;
            let checks = proofs::check_postconditions(
                snapshot,
                &trial,
                proofs::Selection::Function(target),
                None,
            );
            if let Some(conflict) = checks
                .iter()
                .find(|check| matches!(check.result, Postcondition::Violated { .. }))
            {
                eliminated_by_postcondition += 1;
                postcondition_conflict
                    .get_or_insert_with(|| json!({"candidate":callee,"check":conflict}));
                continue;
            }
            if let Some(issue) = checks
                .iter()
                .find(|check| !matches!(check.result, Postcondition::Satisfied))
            {
                unresolved_postcondition_check = Some(json!({"candidate":callee,"check":issue}));
            }
        }
        let native_verified = if native_checks {
            native_trials += 1;
            if let Some(report) = native::verify_candidate(&trial, previous.as_ref())? {
                let requirements = report.passed_requirements();
                previous =
                    FunctionEvidence::new(Arc::new(trial.clone()), report.function_observations());
                let Ok(requirements) = requirements else {
                    continue;
                };
                Some(requirements)
            } else {
                None
            }
        } else {
            Some(Vec::new())
        };
        if let Some(requirements) = native_verified
            && unresolved_equality_check.is_none()
            && unresolved_postcondition_check.is_none()
        {
            if passing.is_empty() {
                verified = requirements;
            }
            passing.push(callee);
        } else {
            // A definite failure in any condition rejects a candidate. When
            // the completed conditions passed, an unproven one still blocks
            // selection and retains its diagnostic.
            inconclusive.push(callee);
            unresolved_proof = unresolved_proof.or(unresolved_equality_check);
            unresolved_postcondition = unresolved_postcondition.or(unresolved_postcondition_check);
        }
    }
    if !inconclusive.is_empty() {
        let mut diagnostics = diagnose(
            "synthesis_inconclusive",
            target,
            "at least one candidate could not be verified",
            candidate_count,
            passing,
            inconclusive,
            None,
        );
        diagnostics[0].result_equivalence = unresolved_proof.map(Box::new);
        diagnostics[0].postcondition = unresolved_postcondition.map(Box::new);
        return Err(diagnostics);
    }
    if passing.len() != 1 {
        let no_match = passing.is_empty();
        let (code, message) = if no_match {
            (
                "no_satisfying_call",
                "no candidate satisfied the saved conditions",
            )
        } else {
            (
                "ambiguous_synthesis",
                "multiple exports passed all saved checks",
            )
        };
        let witness = stub.then(|| separating_example(graph, &passing)).flatten();
        let computed = if stub && witness.is_none() && !equivalence {
            computed_example(&mut trial, target, call, &args, &passing)
        } else {
            None
        };
        let mut diagnostics = diagnose(
            code,
            target,
            message,
            candidate_count,
            passing,
            Vec::new(),
            witness,
        );
        diagnostics[0]
            .call_synthesis
            .as_mut()
            .unwrap()
            .computed_example = computed;
        if no_match {
            diagnostics[0].result_equivalence = result_conflict.map(Box::new);
            diagnostics[0].postcondition = postcondition_conflict.map(Box::new);
        }
        return Err(diagnostics);
    }
    let callee = passing[0];
    trial.nodes.insert(
        call,
        Node::Call {
            function: callee,
            args,
        },
    );
    *graph = trial;
    Ok((
        Completion {
            function: target,
            hole: stub.then_some(call),
            call: (!stub).then_some(call),
            callee,
            native_trials,
            equivalence_trials: equivalence.then_some(equivalence_trials),
            eliminated_by_equivalence: equivalence.then_some(eliminated_by_equivalence),
            postcondition_trials: postconditions.then_some(postcondition_trials),
            eliminated_by_postcondition: postconditions.then_some(eliminated_by_postcondition),
        },
        verified,
    ))
}

fn separating_example(graph: &Graph, passing: &[Id]) -> Option<SeparatingExample> {
    if passing.len() < 2 {
        return None;
    }
    // All surviving trials already checked these unsubstituted library observations.
    let mut inputs_seen = BTreeMap::<&[Input], BTreeMap<Id, (Id, &ReturnValue)>>::new();
    for (&requirement, node) in &graph.nodes {
        let Node::Requirement {
            inputs,
            targets,
            expected_result: Some(expected),
            substitute: None,
            ..
        } = node
        else {
            continue;
        };
        let [function] = targets.as_slice() else {
            unreachable!("function examples have one target");
        };
        if passing.contains(function) {
            inputs_seen
                .entry(inputs)
                .or_default()
                .insert(*function, (requirement, expected));
        }
    }
    inputs_seen.into_iter().find_map(|(inputs, by_function)| {
        let &(from_requirement, first) = by_function.values().next()?;
        by_function
            .values()
            .any(|&(_, value)| value != first)
            .then(|| SeparatingExample {
                from_requirement,
                input_count: inputs.len(),
                returns: by_function
                    .into_iter()
                    .map(|(function, (_, actual))| SynthesisReturn {
                        function,
                        actual: actual.clone(),
                    })
                    .collect(),
            })
    })
}

fn computed_example(
    trial: &mut Graph,
    target: Id,
    hole: Id,
    args: &[Id],
    choices: &[Id],
) -> Option<ComputedSynthesisExample> {
    // A bounded extra proof turns a two-way ambiguity into a decision about
    // specific inputs. Both observations must also replay in native code.
    let &[first, second] = choices else {
        return None;
    };
    let call = |function| Node::Call {
        function,
        args: args.to_vec(),
    };
    trial.nodes.insert(hole, call(first));
    let baseline = trial.clone();
    trial.nodes.insert(hole, call(second));
    let Equivalence::Different {
        inputs,
        baseline_result,
        candidate_result,
    } = equivalence::compare(&baseline, trial, target).ok()?
    else {
        return None;
    };
    Some(ComputedSynthesisExample {
        inputs,
        returns: [
            SynthesisReturn {
                function: first,
                actual: baseline_result,
            },
            SynthesisReturn {
                function: second,
                actual: candidate_result,
            },
        ],
    })
}

fn diagnose(
    code: &'static str,
    target: Id,
    message: &'static str,
    candidate_count: usize,
    passing: Vec<Id>,
    inconclusive: Vec<Id>,
    separating_example: Option<SeparatingExample>,
) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new(code, target, message);
    diagnostic.call_synthesis = Some(Box::new(CallSynthesisEvidence {
        candidate_count,
        passing,
        inconclusive,
        separating_example,
        computed_example: None,
    }));
    vec![diagnostic]
}

fn expected_stub(id: Id) -> crate::kernel::Failure {
    failure(
        "expected_synthesis_stub",
        id,
        "select an empty function with a scalar or record result Hole, or a supported public byte traversal",
    )
}
