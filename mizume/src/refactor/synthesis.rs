//! Select a pure library implementation for a forwarding function or byte traversal.
mod oracle;
pub(crate) use oracle::Oracle;

use super::{
    byte_fold,
    delegation::{file_update_dependents, forwarding_reads},
};
use crate::{
    check::{
        CheckedGraph, byte_fold_state, byte_report::ByteUpdate, forwarding::transparent_target,
        signature_matches, validate,
    },
    diagnostic::{
        CallSynthesisEvidence, ComputedSynthesisExample, Diagnostic, Execution,
        NativeSynthesisFailure, SeparatingExample, SynthesisPhase, SynthesisReturn,
    },
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{
        CallArguments, FileEffectPolicy, FilePermission, Graph, Id, Input, Node, ReturnValue, Type,
    },
    native::{
        self, FunctionEvidence,
        equivalence::{self, CandidateDistinction, Equivalence, Postcondition},
    },
    review::{affected, proofs, result_equivalence},
};
use serde::Serialize;
use serde_json::json;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::Arc,
};

pub(super) const MAX_TRIALS: usize = 8;

pub(super) fn pure_exports(
    graph: &Graph,
    exports: &[Id],
    returns: Type,
    types: &[Type],
) -> Vec<Id> {
    matching_exports(graph, exports, returns, types, false)
}

fn matching_exports(
    graph: &Graph,
    exports: &[Id],
    returns: Type,
    types: &[Type],
    allow_files: bool,
) -> Vec<Id> {
    let effects = EffectIndex::of(graph, false);
    exports
        .iter()
        .copied()
        .filter(|&id| {
            signature_matches(graph, id, returns, types.iter().copied())
                && if allow_files {
                    let found = effects.report(id);
                    found.pending.is_none()
                        && found.external_call.is_none()
                        && found.stream_write.is_none()
                        && !effects.writes_output(id)
                } else {
                    effects.is_pure(id)
                }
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
    #[serde(skip_serializing_if = "Option::is_none")]
    refreshed_file_reports: Option<usize>,
    native_trials: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    equivalence_trials: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_equivalence: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_shared_counterexample: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    postcondition_trials: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_postcondition: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eliminated_by_file_effects: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    native_oracle: Option<oracle::Used>,
}

/// The verified file wrappers have the same logical update as the source
/// traversal. Keep their call nodes and argument evaluation schedules.
struct ByteCallPlan {
    callee: Id,
    original_params: Vec<Id>,
    calls: BTreeMap<Id, CallArguments>,
    reports: BTreeSet<Id>,
}

impl ByteCallPlan {
    fn new(committed: &Graph, graph: &Graph, update: &ByteUpdate, impacted: &BTreeSet<Id>) -> Self {
        let reports = file_update_dependents(committed, graph, update.call, impacted);
        let callee = update.step.function;
        let Node::Function { params, .. } = &graph.nodes[&callee] else {
            unreachable!("the recognized update has a callee");
        };
        let calls = std::iter::once(update.call)
            .chain(reports.values().copied())
            .map(|id| match &graph.nodes[&id] {
                Node::Call { args, .. } => (id, args.clone()),
                _ => unreachable!("a projection identifies an update call"),
            })
            .collect();
        Self {
            callee,
            original_params: params.clone(),
            calls,
            reports: reports.into_keys().collect(),
        }
    }

    fn retarget(&self, graph: &mut Graph, callee: Id) {
        let Node::Function { params, .. } = &graph.nodes[&callee] else {
            unreachable!("candidates are functions with a matching signature");
        };
        let bindings = self
            .original_params
            .iter()
            .copied()
            .zip(params.iter().copied())
            .collect();
        for (&id, args) in &self.calls {
            let mut args = args.clone();
            args.remap_formals(&bindings);
            graph.nodes.insert(
                id,
                Node::Call {
                    function: callee,
                    args,
                },
            );
        }
    }
}

pub(crate) fn complete(
    graph: &mut Graph,
    committed: &Graph,
    target: Id,
    library: Id,
    byte_fold: bool,
    oracle: Option<Oracle>,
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
    let retarget = !byte_fold
        && !stub
        && update.is_none()
        && (returns.is_native_scalar() || matches!(returns, Type::Record(_)))
        && transparent_target(graph, target).is_some()
        && EffectIndex::of(graph, false).is_pure(target);
    if !stub && update.is_none() && !retarget {
        return Err(expected_stub(target));
    }
    let fold = byte_fold || update.is_some();
    if (fold || retarget) && oracle.is_some() {
        return Err(failure(
            "invalid_native_oracle",
            target,
            "a native oracle selects among implementations of an empty scalar function",
        ));
    }
    let construct_fold = byte_fold && update.is_none();
    if construct_fold && byte_fold_state(graph, target).is_none() {
        return Err(failure(
            "invalid_byte_fold_signature",
            target,
            "give the traversal a state and a byte_view, and return the same state type",
        ));
    }
    let Some(Node::Module { exports, .. }) = graph.nodes.get(&library) else {
        return Err(failure(
            "expected_library",
            library,
            "select a module of reusable functions",
        ));
    };
    let mut impacted = affected(graph, &BTreeSet::from([target]));
    let byte_plan = update
        .as_ref()
        .map(|update| ByteCallPlan::new(committed, graph, update, &impacted));
    if let Some(plan) = &byte_plan {
        impacted.extend(affected(graph, &plan.reports));
    }
    let file_examples =
        stub && !fold && oracle.is_none() && executable_file_examples(graph, &impacted);
    let examples = file_examples
        || graph.nodes.values().any(|node| {
            matches!(node, Node::Requirement {
            retained: true, targets, expected_result: Some(_), substitute: None, ..
        } if targets.as_slice() == [target])
        });
    let whole_result = impacted.iter().any(|id| {
        let node = &graph.nodes[id];
        matches!(node, Node::Requirement { targets, preserve_result_from: Some(approval), .. }
            if targets.as_slice() == [target] && matches!(approval.as_ref(), crate::model::ApprovedResult::Whole(_)))
    });
    if fold && !whole_result {
        return Err(failure(
            "missing_synthesis_equivalence",
            target,
            "retain the approved result of the public byte traversal before selecting its update",
        ));
    }
    let equivalence = impacted.iter().any(|id| {
        matches!(
            &graph.nodes[id],
            Node::Requirement {
                preserve_result_from: Some(_),
                ..
            }
        )
    });
    let postconditions = proofs::has_affected_postconditions(graph, &impacted);
    if retarget && !equivalence && !postconditions {
        return Err(failure(
            "missing_synthesis_equivalence",
            target,
            "retain a result proof or postcondition for the forwarding function or an affected caller",
        ));
    }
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
    let types: Vec<_> = if let Some(update) = &update {
        update.step.in_signature_order([*returns, Type::I32]).into()
    } else if construct_fold {
        vec![*returns, Type::I32]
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
    let mut candidates = matching_exports(graph, exports, *returns, &types, file_examples);
    candidates.retain(|&callee| callee != target);
    let candidate_count = candidates.len();
    if candidate_count == 0 || candidate_count > MAX_TRIALS {
        let (code, message) = if candidate_count == 0 {
            (
                "no_synthesis_candidates",
                if file_examples {
                    "the module has no complete local export with this signature and supported file effects"
                } else {
                    "the module has no complete pure export with this signature"
                },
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
    let (call, args) = match update {
        // The byte plan already stores the authored arguments for every call.
        Some(update) => (update.call, Vec::new()),
        None if construct_fold => {
            let parameters = params
                .as_slice()
                .try_into()
                .expect("the traversal signature has two parameters");
            byte_fold::prepare(&mut trial, *body, *result, parameters, *returns)?
        }
        None if retarget => {
            let args = graph
                .call_arguments(*result)
                .expect("resolved forwarding call");
            (*result, args.to_vec())
        }
        None => (*result, forwarding_reads(&mut trial, params)?),
    };
    let place = |trial: &mut Graph, callee| {
        if let Some(plan) = &byte_plan {
            plan.retarget(trial, callee);
        } else {
            trial.nodes.insert(call, Node::call(callee, args.clone()));
        }
    };
    let mut previous = None;
    let mut inconclusive = Vec::new();
    let mut native_failure = None;
    let mut native_trials = 0;
    let mut equivalence_trials = 0;
    let mut eliminated_by_equivalence = 0;
    let mut result_conflict = None;
    let mut unresolved_proof = None;
    let mut postcondition_trials = 0;
    let mut eliminated_by_postcondition = 0;
    let mut postcondition_conflict = None;
    let mut unresolved_postcondition = None;
    let mut eliminated_by_file_effects = 0;
    let mut file_conflict = None;
    let mut passing = Vec::new();
    let mut verified = Vec::new();
    let mut proof_batch = proofs::ProofBatch::new(snapshot);
    let mut can_share_witness = whole_result
        && !fold
        && candidate_count >= 4
        && returns.is_native_scalar()
        && types.iter().all(|ty| ty.is_native_scalar());
    let mut refuted = BTreeSet::new();
    for (position, &callee) in candidates.iter().enumerate() {
        if refuted.contains(&callee) {
            continue;
        }
        place(&mut trial, callee);
        let checked = match CheckedGraph::new(&trial) {
            Ok(checked) => checked,
            Err(issues) => {
                if file_examples
                    && let Some(issue) = issues.into_iter().find_map(|issue| issue.file_effect)
                {
                    eliminated_by_file_effects += 1;
                    file_conflict.get_or_insert(issue);
                }
                continue;
            }
        };
        if file_examples
            && checked
                .analysis()
                .pending_file_effects
                .iter()
                .any(|row| impacted.contains(&row.target))
        {
            inconclusive.push(callee);
            continue;
        }
        let mut unresolved_equality_check = None;
        let mut unresolved_postcondition_check = None;
        let mut covered_results = false;
        let mut proof_context = proof_batch.context(&trial, None);
        if equivalence {
            equivalence_trials += 1;
            let checks = result_equivalence::check(
                &mut proof_context,
                result_equivalence::Selection::Requirements(&impacted),
            );
            covered_results = !checks.is_empty();
            if let Some(conflict) = checks
                .iter()
                .find(|proof| matches!(proof.result, Equivalence::Different { .. }))
            {
                eliminated_by_equivalence += 1;
                result_conflict.get_or_insert_with(|| json!({"candidate":callee,"check":conflict}));
                let remaining = &candidates[position + 1..];
                if can_share_witness
                    && remaining.len() >= 2
                    && conflict
                        .direct_regression()
                        .is_some_and(|(_, function, _)| function == target)
                    && let Equivalence::Different {
                        inputs,
                        baseline_result,
                        ..
                    } = &conflict.result
                {
                    can_share_witness = false;
                    refuted = refute_with_counterexample(graph, remaining, inputs, baseline_result);
                }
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
                &mut proof_context,
                proofs::Selection::Affected(&impacted),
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
        if !covered_results && !postconditions && (retarget || !examples) {
            return Err(failure(
                "missing_synthesis_examples",
                target,
                "save a retained example or proof that actually covers this call",
            ));
        }
        let native_verified = if native_checks {
            native_trials += 1;
            match native::verify_candidate(checked, previous.as_ref())? {
                Ok(report) => {
                    let requirements = report.passed_requirements();
                    previous = FunctionEvidence::new(
                        Arc::new(trial.clone()),
                        report.function_observations(),
                    );
                    let Ok(requirements) = requirements else {
                        continue;
                    };
                    Some(requirements)
                }
                Err(observation) => {
                    native_failure.get_or_insert(NativeSynthesisFailure {
                        candidate: callee,
                        phase: SynthesisPhase::CandidateCheck,
                        observation,
                    });
                    None
                }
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
        diagnostics[0]
            .call_synthesis
            .as_mut()
            .unwrap()
            .native_failure = native_failure;
        return Err(diagnostics);
    }
    let native_oracle = oracle
        .filter(|_| passing.len() > 1)
        .map(|oracle| oracle.choose(&mut trial, target, call, &args, &mut passing, snapshot))
        .transpose()?;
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
        let witness = (!fold)
            .then(|| separating_example(graph, &passing))
            .flatten();
        let need_witness = witness
            .as_ref()
            .is_none_or(|example| example.returns.len() < passing.len());
        let (computed, equivalent_results) =
            if !fold && !file_examples && need_witness && !whole_result {
                computed_example(&mut trial, target, call, &args, &passing)
            } else {
                (None, false)
            };
        let witness = if computed.is_some() { None } else { witness };
        let mut diagnostics = diagnose(
            code,
            target,
            message,
            candidate_count,
            passing,
            Vec::new(),
            witness,
        );
        let evidence = diagnostics[0].call_synthesis.as_mut().unwrap();
        evidence.computed_example = computed;
        evidence.equivalent_results = equivalent_results;
        if no_match {
            diagnostics[0].result_equivalence = result_conflict.map(Box::new);
            diagnostics[0].postcondition = postcondition_conflict.map(Box::new);
            diagnostics[0].file_effect = file_conflict;
        }
        return Err(diagnostics);
    }
    let callee = passing[0];
    place(&mut trial, callee);
    if native_oracle.is_some() {
        verified = match native::verify_candidate(CheckedGraph::new(&trial)?, previous.as_ref())? {
            Ok(report) => report.passed_requirements()?,
            Err(observation) => {
                let mut diagnostics = diagnose(
                    "synthesis_inconclusive",
                    target,
                    "the selected candidate could not replay the approved oracle observations",
                    candidate_count,
                    Vec::new(),
                    vec![callee],
                    None,
                );
                diagnostics[0]
                    .call_synthesis
                    .as_mut()
                    .unwrap()
                    .native_failure = Some(NativeSynthesisFailure {
                    candidate: callee,
                    phase: SynthesisPhase::OracleReplay,
                    observation,
                });
                return Err(diagnostics);
            }
        };
    }
    let hole = stub.then_some(*result);
    *graph = trial;
    Ok((
        Completion {
            function: target,
            hole,
            call: (fold || retarget).then_some(call),
            callee,
            refreshed_file_reports: byte_plan
                .as_ref()
                .filter(|plan| plan.callee != callee && !plan.reports.is_empty())
                .map(|plan| plan.reports.len()),
            native_trials,
            equivalence_trials: equivalence.then_some(equivalence_trials),
            eliminated_by_equivalence: equivalence.then_some(eliminated_by_equivalence),
            eliminated_by_shared_counterexample: (!refuted.is_empty()).then_some(refuted.len()),
            postcondition_trials: postconditions.then_some(postcondition_trials),
            eliminated_by_postcondition: postconditions.then_some(eliminated_by_postcondition),
            eliminated_by_file_effects: file_examples.then_some(eliminated_by_file_effects),
            native_oracle,
        },
        verified,
    ))
}

fn executable_file_examples(graph: &Graph, impacted: &BTreeSet<Id>) -> bool {
    let Some(entry) = graph.entry.filter(|entry| impacted.contains(entry)) else {
        return false;
    };
    let mut example = false;
    let mut policy = false;
    for node in graph.nodes.values() {
        let Node::Requirement {
            targets,
            retained: true,
            allowed_file_effects,
            exit_code,
            files,
            ..
        } = node
        else {
            continue;
        };
        if targets.as_slice() == [entry] {
            example |= exit_code.is_some() && files.is_some();
            policy |= matches!(allowed_file_effects, Some(FileEffectPolicy::Always(permissions))
                if !permissions.is_empty()
                && permissions.iter().all(|permission| !matches!(permission, FilePermission::Any(_))));
        }
    }
    example && policy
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

fn refute_with_counterexample(
    graph: &Graph,
    candidates: &[Id],
    inputs: &[Input],
    approved: &ReturnValue,
) -> BTreeSet<Id> {
    // An empty scalar wrapper forwards each parameter verbatim. Compile one
    // runner for the remaining pure exports and keep only definite mismatches.
    let cases: Vec<_> = candidates
        .iter()
        .filter(|&&id| equivalence::supports_scalar_comparison(graph, id))
        .map(|id| (*id, std::slice::from_ref(id), inputs, approved))
        .collect();
    if cases.len() < 2 {
        return BTreeSet::new();
    }
    let Ok(Some(observed)) = native::probe_return_examples(graph, &cases) else {
        return BTreeSet::new();
    };
    observed
        .into_iter()
        .filter(|check| {
            matches!(check.result.execution, Execution::Exited { code: 0 })
                && check
                    .result
                    .actual
                    .as_ref()
                    .is_some_and(|actual| actual != approved)
        })
        .map(|check| check.requirement)
        .collect()
}

fn computed_example(
    trial: &mut Graph,
    target: Id,
    hole: Id,
    args: &[Id],
    choices: &[Id],
) -> (Option<ComputedSynthesisExample>, bool) {
    let &[first, second] = choices else {
        return match equivalence::separate_candidates(trial, choices) {
            Some(CandidateDistinction::Witness(witness)) => (
                Some(ComputedSynthesisExample {
                    inputs: witness.inputs,
                    returns: choices
                        .iter()
                        .copied()
                        .zip(witness.outputs)
                        .map(|(function, actual)| SynthesisReturn { function, actual })
                        .collect(),
                    max_remaining: Some(witness.max_remaining),
                }),
                false,
            ),
            Some(CandidateDistinction::Equivalent) => (None, true),
            None => (None, false),
        };
    };
    // Confirm both sides of the solver witness in native code.
    let call = |function| Node::call(function, args.to_vec());
    trial.nodes.insert(hole, call(first));
    let baseline = trial.clone();
    trial.nodes.insert(hole, call(second));
    match equivalence::compare(&baseline, trial, target) {
        Ok(Equivalence::Different {
            inputs,
            baseline_result,
            candidate_result,
        }) => (
            Some(ComputedSynthesisExample {
                inputs,
                returns: vec![
                    SynthesisReturn {
                        function: first,
                        actual: baseline_result,
                    },
                    SynthesisReturn {
                        function: second,
                        actual: candidate_result,
                    },
                ],
                max_remaining: None,
            }),
            false,
        ),
        Ok(Equivalence::Equivalent) => (None, true),
        _ => (None, false),
    }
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
        native_failure: None,
        separating_example,
        computed_example: None,
        oracle_result: None,
        equivalent_results: false,
    }));
    vec![diagnostic]
}

fn expected_stub(id: Id) -> crate::kernel::Failure {
    failure(
        "expected_synthesis_stub",
        id,
        "select an empty scalar or record result, a pure forwarding function, or a supported public byte traversal",
    )
}
