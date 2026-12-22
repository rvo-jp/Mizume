use crate::{
    effects::EffectWitness,
    model::{Delegation, FileEffect, Id, Input, Literal, ReturnValue, Substitution, Type},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Serialize)]
pub struct Diagnostic {
    pub code: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub node: Option<Id>,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub revision: Option<RevisionConflict>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub literal_conflict: Option<LiteralConflict>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mismatch: Option<TypeMismatch>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub edit: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) draft: Option<DraftReceipt>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub acceptance: Option<AcceptanceFailure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fixture: Option<FixtureName>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub call_policy: Option<PolicyEvidence>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) parameter_flow_requirement: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub delegation: Option<DelegationEvidence>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub file_effect: Option<FileEffectEvidence>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) file_routing: Option<Box<FileRoutingEvidence>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) file_selection: Option<Box<FileSelectionEvidence>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) pending_condition: Option<PendingCondition>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) resource_invalidation: Option<ResourceInvalidation>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub function_result: Option<FunctionResult>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) history_pair: Option<[Id; 2]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub distinguishing_example: Option<Box<DistinguishingExample>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) recovery_reference: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) repair_group: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) repair_pair: Option<[Id; 2]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) call_synthesis: Option<Box<CallSynthesisEvidence>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) affine_synthesis: Option<Box<AffineSynthesisEvidence>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) dispatch_synthesis: Option<Box<DispatchSynthesisEvidence>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_preservation: Option<Box<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_probe_execution: Option<Execution>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_probe_metrics: Option<crate::native::release_probe::Metrics>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_probe_events: Option<Box<crate::native::release_probe::EventMismatch>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_probe_partitions:
        Option<Box<crate::native::release_probe::PartitionMismatch>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) release_selection: Option<Box<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) planned_requirements: Option<Box<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) result_equivalence: Option<Box<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) postcondition: Option<Box<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) native_failure_summary: Option<Box<NativeFailureSummary>>,
    #[serde(skip)]
    pub(crate) candidate_execution: Option<CandidateExecution>,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct FileSelectionEvidence {
    pub function: Id,
    pub effects: Vec<FileEffect>,
    pub when: Vec<BooleanInput>,
    pub paths: Option<[Id; 2]>,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct BooleanInput {
    pub parameter: Id,
    pub equals: bool,
}

#[derive(Debug, Serialize)]
pub(crate) struct ResourceInvalidation {
    pub resource: Id,
    pub scope: Id,
    pub operation: Id,
}

impl Diagnostic {
    pub(crate) fn failed_release_observation(&self) -> bool {
        self.release_probe_events.is_some() || self.release_probe_partitions.is_some()
    }

    pub(crate) fn failed_candidate_check(&self) -> bool {
        match self.code {
            "result_equivalence_failed" => self.result_equivalence.is_some(),
            "postcondition_failed" => self.postcondition.is_some(),
            "function_example_failed" => self.function_result.as_ref().is_some_and(|result| {
                matches!(result.execution, Execution::Exited { code: 0 }) && result.actual.is_some()
            }),
            "acceptance_failed" => self
                .acceptance
                .as_ref()
                .is_some_and(|result| matches!(result.actual, Execution::Exited { .. })),
            _ => false,
        }
    }

    pub fn new(
        code: &'static str,
        node: impl Into<Option<Id>>,
        message: impl Into<String>,
    ) -> Self {
        Self {
            code,
            node: node.into(),
            message: message.into(),
            revision: None,
            literal_conflict: None,
            mismatch: None,
            edit: None,
            draft: None,
            acceptance: None,
            fixture: None,
            call_policy: None,
            parameter_flow_requirement: None,
            delegation: None,
            file_effect: None,
            file_routing: None,
            file_selection: None,
            pending_condition: None,
            resource_invalidation: None,
            function_result: None,
            history_pair: None,
            distinguishing_example: None,
            recovery_reference: None,
            repair_group: None,
            repair_pair: None,
            call_synthesis: None,
            affine_synthesis: None,
            dispatch_synthesis: None,
            release_preservation: None,
            release_probe_execution: None,
            release_probe_metrics: None,
            release_probe_events: None,
            release_probe_partitions: None,
            release_selection: None,
            planned_requirements: None,
            result_equivalence: None,
            postcondition: None,
            native_failure_summary: None,
            candidate_execution: None,
        }
    }
}

const NATIVE_FAILURE_SAMPLES: usize = 4;
const NATIVE_FAILURE_GROUPS: usize = 8;

#[derive(Debug, Serialize)]
pub(crate) struct NativeFailureSummary {
    total_examples: usize,
    shown_examples: usize,
    omitted_groups: usize,
    groups: Vec<NativeFailureGroup>,
}

#[derive(Debug, Serialize)]
struct NativeFailureGroup {
    #[serde(flatten)]
    kind: NativeExample,
    first_requirement: Option<Id>,
    count: usize,
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum NativeExample {
    Function {
        function: Id,
        #[serde(skip_serializing_if = "Option::is_none")]
        c_export: Option<Id>,
        execution: Execution,
    },
    Executable {
        execution: Execution,
    },
}

impl NativeExample {
    fn for_diagnostic(diagnostic: &Diagnostic) -> Option<Self> {
        match diagnostic.code {
            "function_example_failed" => {
                let result = diagnostic.function_result.as_ref()?;
                Some(Self::Function {
                    function: result.function,
                    c_export: result.c_export,
                    execution: result.execution,
                })
            }
            "acceptance_failed" => Some(Self::Executable {
                execution: diagnostic.acceptance.as_ref()?.actual,
            }),
            _ => None,
        }
    }
}

pub(crate) fn summarize_native_failures(diagnostics: &mut Vec<Diagnostic>) {
    let mut groups = BTreeMap::new();
    let mut total = 0;
    let mut earliest = Vec::new();
    for (index, diagnostic) in diagnostics.iter().enumerate() {
        let Some(kind) = NativeExample::for_diagnostic(diagnostic) else {
            continue;
        };
        total += 1;
        if earliest.len() < NATIVE_FAILURE_SAMPLES {
            earliest.push(index);
        }
        let (_, count) = groups.entry(kind).or_insert((index, 0));
        *count += 1;
    }
    if total <= NATIVE_FAILURE_SAMPLES {
        return;
    }
    let mut groups: Vec<_> = groups.into_iter().collect();
    groups.sort_unstable_by_key(|(_, (first, _))| *first);
    let mut samples: BTreeSet<_> = groups
        .iter()
        .take(NATIVE_FAILURE_SAMPLES)
        .map(|(_, (first, _))| *first)
        .collect();
    for index in earliest {
        if samples.len() == NATIVE_FAILURE_SAMPLES {
            break;
        }
        samples.insert(index);
    }
    let summary = NativeFailureSummary {
        total_examples: total,
        shown_examples: samples.len(),
        omitted_groups: groups.len().saturating_sub(NATIVE_FAILURE_GROUPS),
        groups: groups
            .into_iter()
            .take(NATIVE_FAILURE_GROUPS)
            .map(|(kind, (first, count))| NativeFailureGroup {
                kind,
                first_requirement: diagnostics[first].node,
                count,
            })
            .collect(),
    };
    let mut index = 0;
    diagnostics.retain(|diagnostic| {
        let keep = samples.contains(&index) || NativeExample::for_diagnostic(diagnostic).is_none();
        index += 1;
        keep
    });
    diagnostics[0].native_failure_summary = Some(Box::new(summary));
}

#[derive(Debug, Serialize)]
pub struct LiteralConflict {
    pub base: Literal,
    pub current: Literal,
    pub incoming: Literal,
}

#[derive(Debug, Serialize)]
pub struct RevisionConflict {
    pub requested: u32,
    pub current: u32,
}

#[derive(Debug, Serialize)]
pub(crate) struct DraftReceipt {
    pub revision: u32,
    pub next_id: u32,
    pub applied_edits: usize,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum PolicyEvidence {
    Counts {
        checked_calls: usize,
        failed_calls: usize,
    },
    Site {
        call: Id,
        caller: Id,
    },
}

#[derive(Debug, Serialize)]
pub struct DelegationEvidence {
    pub wrapper: Id,
    #[serde(flatten)]
    pub expected: Delegation,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub prior_requirement: Option<Id>,
}

#[derive(Debug, Serialize)]
pub(crate) struct FileEffectEvidence {
    pub target: Id,
    pub effect: FileEffect,
    pub witness: EffectWitness,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parameter: Option<Id>,
}

#[derive(Debug, Serialize)]
pub(crate) struct FileRoutingEvidence {
    pub function: Id,
    pub path: Id,
    pub effects: Vec<FileEffect>,
    pub candidate_count: usize,
    pub candidates: Vec<FileRoutingCandidate>,
}

#[derive(Debug, Serialize)]
pub(crate) struct FileRoutingCandidate {
    pub parameter: Id,
    pub name: String,
}

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub(crate) enum PendingCondition {
    FileEffect {
        target: Id,
        witness: EffectWitness,
        #[serde(skip_serializing_if = "Option::is_none")]
        effect: Option<FileEffect>,
    },
    Delegation {
        wrapper: Id,
        hole: Id,
    },
}

#[derive(Debug, Serialize)]
pub struct FixtureName {
    pub field: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub index: Option<usize>,
    pub name_prefix: String,
    pub byte_length: usize,
}

#[derive(Debug, Serialize)]
pub struct TypeMismatch {
    pub expected: Type,
    pub actual: Type,
}

#[derive(Clone, Debug, Serialize)]
pub struct FunctionResult {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub substitute: Option<Substitution>,
    pub function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub c_export: Option<Id>,
    pub expected: ReturnValue,
    pub actual: Option<ReturnValue>,
    pub execution: Execution,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub outputs: Vec<OutputCheck>,
}

#[derive(Clone, Debug, Serialize)]
pub struct OutputCheck {
    pub argument: usize,
    pub bytes: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub first_difference: Option<ByteDifference>,
}

#[derive(Clone, Debug, Serialize)]
pub struct ByteDifference {
    pub index: usize,
    pub expected: u8,
    pub actual: u8,
}

#[derive(Debug, Serialize)]
pub struct DistinguishingExample {
    pub function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub substitute: Option<Substitution>,
    #[serde(flatten)]
    pub(crate) input_source: DistinguishingInputs,
    pub observed: ReturnValue,
}

#[derive(Debug, Eq, PartialEq, Serialize)]
#[serde(untagged)]
pub(crate) enum DistinguishingInputs {
    Inline {
        inputs: Vec<Input>,
    },
    Reference {
        reference_requirement: Id,
        reference_expected: ReturnValue,
        input_count: usize,
    },
    Derived {
        revision: u32,
        from_requirement: Id,
        #[serde(flatten)]
        changes: ArgumentChanges,
    },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(untagged)]
pub(crate) enum ArgumentChanges {
    Single {
        with_argument: ArgumentOverride,
    },
    Pair {
        with_arguments: [ArgumentOverride; 2],
    },
}

impl ArgumentChanges {
    pub(crate) fn as_slice(&self) -> &[ArgumentOverride] {
        match self {
            Self::Single { with_argument } => std::slice::from_ref(with_argument),
            Self::Pair { with_arguments } => with_arguments,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ArgumentOverride {
    pub position: usize,
    pub value: Literal,
}

#[derive(Debug, Serialize)]
pub(crate) struct AffineSynthesisEvidence {
    pub examples: usize,
    pub independent_inputs_needed: usize,
    pub witness: AffineWitness,
}

#[derive(Debug, Serialize)]
pub(crate) struct AffineWitness {
    pub inputs: Vec<i32>,
    pub results: [i32; 2],
}

#[derive(Debug, Serialize)]
pub(crate) struct CallSynthesisEvidence {
    pub candidate_count: usize,
    pub passing: Vec<Id>,
    pub inconclusive: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub native_failure: Option<NativeSynthesisFailure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub separating_example: Option<SeparatingExample>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub computed_example: Option<ComputedSynthesisExample>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub oracle_result: Option<ReturnValue>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub equivalent_results: bool,
}

#[derive(Debug, Serialize)]
pub(crate) struct NativeSynthesisFailure {
    pub candidate: Id,
    pub phase: SynthesisPhase,
    #[serde(flatten)]
    pub observation: CandidateExecution,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum SynthesisPhase {
    CandidateCheck,
    OracleReplay,
}

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ReturnBoundary {
    Direct,
    CExport,
    Mixed,
}

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(tag = "stage", rename_all = "snake_case")]
pub(crate) enum CandidateExecution {
    UnsupportedTrace,
    ExternalEffects,
    ReturnBatch {
        boundary: ReturnBoundary,
        execution: Execution,
    },
    ReturnCase {
        boundary: ReturnBoundary,
        requirement: Id,
        execution: Execution,
    },
    Executable {
        requirement: Id,
        execution: Execution,
    },
}

#[derive(Debug, Serialize)]
pub(crate) struct ComputedSynthesisExample {
    pub inputs: Vec<Input>,
    pub returns: Vec<SynthesisReturn>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_remaining: Option<usize>,
}

#[derive(Debug, Serialize)]
pub(crate) struct SeparatingExample {
    pub from_requirement: Id,
    pub input_count: usize,
    pub returns: Vec<SynthesisReturn>,
}

#[derive(Debug, Serialize)]
pub(crate) struct SynthesisReturn {
    pub function: Id,
    pub actual: ReturnValue,
}

#[derive(Debug, Serialize)]
pub(crate) struct DispatchSynthesisEvidence {
    pub candidate_functions: usize,
    pub when_false: Vec<Id>,
    pub when_true: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub inconclusive: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub distinguishing_example: Option<DispatchExample>,
}

#[derive(Debug, Serialize)]
pub(crate) struct DispatchExample {
    pub from_requirement: Id,
    pub flag_position: usize,
    pub flag_value: bool,
    pub returns: Vec<SynthesisReturn>,
}

#[derive(Debug, Serialize)]
pub struct AcceptanceFailure {
    pub expected_exit_code: u8,
    pub actual: Execution,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub failed_files: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) failed_streams: Vec<crate::model::StandardStream>,
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum Execution {
    Exited { code: i32 },
    Terminated,
    TimedOut,
}
