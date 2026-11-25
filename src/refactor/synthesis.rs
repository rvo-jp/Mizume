//! Complete a pure forwarding call by testing a bounded set of library implementations.
use super::delegation::forwarding_reads;
use crate::{
    check::{signature_matches, validate},
    diagnostic::{CallSynthesisEvidence, Diagnostic, SeparatingExample, SynthesisReturn},
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Literal, Node, Type},
    native::{self, FunctionEvidence},
};
use serde::Serialize;
use std::{collections::BTreeMap, sync::Arc};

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
            if !signature_matches(graph, id, returns, types.iter().copied()) {
                return false;
            }
            let report = effects.report(id);
            report.read.is_none()
                && report.write.is_none()
                && report.pending.is_none()
                && report.external_call.is_none()
                && !effects.writes_output(id)
        })
        .collect()
}

#[derive(Serialize)]
pub(crate) struct Completion {
    function: Id,
    hole: Id,
    callee: Id,
    native_trials: usize,
}

pub(crate) fn complete(
    graph: &mut Graph,
    target: Id,
    library: Id,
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
        || !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        || !matches!(&graph.nodes[result], Node::Hole { .. })
    {
        return Err(expected_stub(target));
    }
    let hole = *result;
    let Some(Node::Module { exports, .. }) = graph.nodes.get(&library) else {
        return Err(failure(
            "expected_library",
            library,
            "select a module of reusable functions",
        ));
    };
    if !graph.nodes.values().any(|node| {
        matches!(node, Node::Requirement {
            retained: true, targets, expected_result: Some(_), substitute: None, ..
        } if targets.as_slice() == [target])
    }) {
        return Err(failure(
            "missing_synthesis_examples",
            target,
            "save at least one retained return example of this public function first",
        ));
    }
    let types: Vec<_> = params
        .iter()
        .map(|id| {
            let Node::Parameter { ty, .. } = graph.nodes[id] else {
                unreachable!("parameter containment was validated");
            };
            ty
        })
        .collect();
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
    let args = forwarding_reads(&mut trial, params)?;
    let mut previous = None;
    let mut inconclusive = Vec::new();
    let mut native_trials = 0;
    let mut passing = Vec::new();
    let mut verified = Vec::new();
    for callee in candidates {
        trial.nodes.insert(
            hole,
            Node::Call {
                function: callee,
                args: args.clone(),
            },
        );
        if validate(&trial).is_err() {
            continue;
        }
        native_trials += 1;
        let Some(report) = native::verify_candidate(&trial, previous.as_ref())? else {
            inconclusive.push(callee);
            continue;
        };
        if let Ok(requirements) = report.passed_requirements() {
            if passing.is_empty() {
                verified = requirements;
            }
            passing.push(callee);
        }
        previous = FunctionEvidence::new(Arc::new(trial.clone()), report.function_observations());
    }
    if !inconclusive.is_empty() {
        return Err(diagnose(
            "synthesis_inconclusive",
            target,
            "at least one candidate did not finish a native check",
            candidate_count,
            passing,
            inconclusive,
            None,
        ));
    }
    if passing.len() != 1 {
        let (code, message) = if passing.is_empty() {
            ("no_satisfying_call", "no candidate passed all saved checks")
        } else {
            (
                "ambiguous_synthesis",
                "multiple exports passed all saved checks",
            )
        };
        let witness = separating_example(graph, &passing);
        return Err(diagnose(
            code,
            target,
            message,
            candidate_count,
            passing,
            Vec::new(),
            witness,
        ));
    }
    let callee = passing[0];
    trial.nodes.insert(
        hole,
        Node::Call {
            function: callee,
            args,
        },
    );
    *graph = trial;
    Ok((
        Completion {
            function: target,
            hole,
            callee,
            native_trials,
        },
        verified,
    ))
}

fn separating_example(graph: &Graph, passing: &[Id]) -> Option<SeparatingExample> {
    if passing.len() < 2 {
        return None;
    }
    // All surviving trials already checked these unsubstituted library observations.
    let mut inputs_seen = BTreeMap::<&[Input], BTreeMap<Id, (Id, Literal)>>::new();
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
        if passing.contains(function)
            && let Some(expected) = expected.scalar()
        {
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
                    .map(|(function, (_, actual))| SynthesisReturn { function, actual })
                    .collect(),
            })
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
    }));
    vec![diagnostic]
}

fn expected_stub(id: Id) -> crate::kernel::Failure {
    failure(
        "expected_synthesis_stub",
        id,
        "select an empty scalar function with a result Hole",
    )
}
