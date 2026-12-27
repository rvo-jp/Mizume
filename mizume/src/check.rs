pub(crate) mod byte_chain;
pub(crate) mod byte_report;
mod cli;
pub(crate) mod dispatch;
pub(crate) mod file_report;
mod fold;
pub(crate) mod forwarding;
pub(crate) mod parameter_flow;
mod publication;
mod sum;
mod value_layout;

use crate::call_policy::ScopeIndex;
use crate::diagnostic::{
    DelegationEvidence, Diagnostic, FixtureName, PendingCondition, TypeMismatch,
};
use crate::digest::is_sha256;
use crate::effects::{
    self, Effect, EffectIndex, PendingFileEffects,
    check_requirements as check_file_effect_requirements,
};
use crate::model::{
    ApprovedPostcondition, ArchivePin, ArrayRepeat, ArtifactOutcome, BYTE_LIMIT, BinaryLayouts,
    BlockInput, BlockShape, CAbiType, CArgument, CBufferResult, CLengthEncoding, CResourceBorrow,
    CSignature, CSignatureRef, Delegation, FORMAT, FileEffect, FileEffectPolicy, FileInputRange,
    FilePermission, FileReadLimit, FoldDestination, Graph, Id, Input, LineIndexKind, Literal,
    MAX_PROTECTED_INPUTS, Membership, Node, PairedLineOrder, PairedLineOutcome, PredicatePin,
    PublicationSource, RecordFrame, RecordFrameSource, RecordProjection, ReturnValue, Role, Type,
    USAGE_EXIT, predicate_arguments, valid_fixture_argument,
};
use publication::CheckedPublication;
pub(crate) use publication::CheckedVerifier;
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

pub(crate) const MAX_DEPTH: usize = 128;
const MAX_INLINE_ARRAY_ELEMENTS: usize = 1024;
const MAX_INLINE_ARRAY_BYTES: usize = 64 * 1024;

fn c_byte_parameter(signature: &CSignature, index: usize) -> bool {
    signature
        .params
        .get(index)
        .is_some_and(|parameter| parameter.graph_type().is_borrowed_bytes())
}

fn c_buffer_result_matches(graph: &Graph, signature: &CSignature, result: &CBufferResult) -> bool {
    let Some(fields) = graph.record_fields(result.record) else {
        return false;
    };
    if graph.opaque_record_owner(result.record).is_some() {
        return false;
    }
    if result.lengths.is_empty() {
        return false;
    }
    let mut parameters = BTreeSet::new();
    let mut mapped = BTreeMap::from([(result.returned, signature.returns.graph_type())]);
    for length in &result.lengths {
        if !parameters.insert(length.parameter)
            || !c_byte_parameter(signature, length.parameter)
            || mapped.insert(length.field, Type::Size).is_some()
        {
            return false;
        }
    }
    fields.len() == mapped.len()
        && fields.iter().all(|field| {
            matches!(graph.nodes.get(field), Some(Node::RecordField { ty, .. })
                if mapped.get(field) == Some(ty))
        })
}

fn c_argument_layout_matches(
    signature: CSignatureRef<'_>,
    borrow: Option<CResourceBorrow>,
    arguments: &[CArgument],
    range_error: Option<Literal>,
) -> bool {
    let mut needed: BTreeSet<_> = signature
        .c_arguments(borrow, None)
        .iter()
        .copied()
        .collect();
    let mut narrows_length = false;
    for &argument in arguments {
        let role = match argument {
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::I32,
            } => {
                if signature.passes_length_by_reference(parameter) {
                    return false;
                }
                narrows_length = true;
                CArgument::Length {
                    parameter,
                    encoding: CLengthEncoding::Size,
                }
            }
            argument => argument,
        };
        if !needed.remove(&role) {
            return false;
        }
    }
    needed.is_empty()
        && match range_error {
            Some(value) => narrows_length && value.ty() == signature.returns().graph_type(),
            None => !narrows_length,
        }
}

fn check_archive_digest(sha: &str, id: Id, analysis: &mut Analysis) {
    if !is_sha256(sha) {
        analysis.error(
            "invalid_archive_digest",
            id,
            "use a lowercase SHA-256 digest for a static archive",
        );
    }
}

fn check_archive(graph: &Graph, archive: Option<&ArchivePin>, id: Id, analysis: &mut Analysis) {
    match archive {
        Some(ArchivePin::Digest(digest)) => check_archive_digest(digest, id, analysis),
        Some(ArchivePin::Shared { dependency })
            if !matches!(
                graph.nodes.get(dependency),
                Some(Node::NativeArchive { .. })
            ) =>
        {
            analysis.error(
                "invalid_native_archive_reference",
                id,
                "select a native archive declaration",
            );
        }
        _ => {}
    }
}

pub(crate) fn bool_parameter_position(graph: &Graph, params: &[Id], flag: Id) -> Option<usize> {
    params
        .iter()
        .position(|&parameter| parameter == flag)
        .filter(|_| {
            matches!(
                graph.nodes.get(&flag),
                Some(Node::Parameter { ty: Type::Bool, .. })
            )
        })
}

fn delegation_stub(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    wrapper: Id,
    expected: &Delegation,
) -> Option<Id> {
    let Node::Function {
        params,
        returns,
        body,
        result,
        ..
    } = graph.nodes.get(&wrapper)?
    else {
        return None;
    };
    if expected.delegates().any(|delegate| delegate == wrapper)
        || !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty())
        || !matches!(graph.nodes.get(result), Some(Node::Hole { ty }) if ty == returns)
    {
        return None;
    }
    let mut types: Vec<_> = params
        .iter()
        .map(|param| match graph.nodes.get(param) {
            Some(Node::Parameter { ty, .. }) => Some(*ty),
            _ => None,
        })
        .collect::<Option<_>>()?;
    let compatible = match *expected {
        Delegation::Default { function, .. } | Delegation::Bound { function, .. } => {
            let (index, value) = expected.fixed_argument(types.len())?;
            types.insert(index, value.ty());
            signature_matches(graph, function, *returns, types.into_iter())
        }
        Delegation::Projection { function, project } => {
            let Some(Node::Function {
                returns: detailed @ Type::Record(_),
                ..
            }) = graph.nodes.get(&function)
            else {
                return None;
            };
            wrapper != project
                && function != project
                && can_call(
                    memberships,
                    memberships.get(&wrapper).map(|member| member.module),
                    project,
                )
                && signature_matches(graph, function, *detailed, types.into_iter())
                && signature_matches(graph, project, *returns, std::iter::once(*detailed))
        }
        Delegation::Field { function, field } => field_projection(graph, function, field)
            .is_some_and(|(record, member)| {
                member == *returns && signature_matches(graph, function, record, types.into_iter())
            }),
        Delegation::Packed { function, ref pack } => {
            let range = pack.range(types.len())?;
            if !pack.matches(graph, types[range.clone()].iter().copied()) {
                return None;
            }
            types.splice(range, [Type::Record(pack.record)]);
            signature_matches(graph, function, *returns, types.into_iter())
        }
        Delegation::BytePipeline {
            function,
            ref views,
        } => {
            byte_walk_state(graph, wrapper) == Some(*returns)
                && byte_fold_state(graph, function) == Some(*returns)
                && byte_chain::valid_views(views, params.len() - 1)
        }
        Delegation::FileProjection {
            function,
            max_buffer_bytes,
            ref output,
        } => {
            let Node::Function {
                returns: report, ..
            } = graph.nodes.get(&function)?
            else {
                return None;
            };
            let compatible = if let Some(output) = output {
                types == [Type::Path, Type::Path]
                    && *returns == Type::I32
                    && file_report::supports(graph, *report, output)
            } else {
                types == [Type::Path] && *report == *returns
            };
            compatible
                && (1..=BYTE_LIMIT).contains(&(max_buffer_bytes as usize))
                && signature_matches(graph, function, *report, [Type::ByteView].into_iter())
        }
        Delegation::Dispatch {
            flag,
            when_false,
            when_true,
        } => {
            let position = bool_parameter_position(graph, params, flag)?;
            types.remove(position);
            returns.is_native_scalar()
                && [when_false, when_true].into_iter().all(|delegate| {
                    signature_matches(graph, delegate, *returns, types.iter().copied())
                })
        }
    };
    compatible.then_some(*result)
}

pub(crate) fn field_projection(graph: &Graph, function: Id, field: Id) -> Option<(Type, Type)> {
    let Node::Function {
        returns: result @ Type::Record(record),
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let Node::RecordField { ty, .. } = graph.nodes.get(&field)? else {
        return None;
    };
    if graph.opaque_record_owner(*record).is_some() {
        return None;
    }
    graph
        .record_fields(*record)?
        .contains(&field)
        .then_some((*result, *ty))
}

pub(crate) fn record_frame_input(
    graph: &Graph,
    function: Id,
    frame: &RecordFrame,
) -> Option<(usize, Id)> {
    let Node::Function {
        params,
        returns: Type::Record(record),
        ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let ty = Type::Record(*record);
    let slot = match frame.from {
        RecordFrameSource::Parameter(source) => {
            params.iter().position(|&parameter| parameter == source)?
        }
        RecordFrameSource::Role { role } => graph.role_parameter(params, role, ty)?.0,
    };
    let fields = graph.record_fields(*record)?;
    (matches!(graph.nodes.get(&params[slot]), Some(Node::Parameter { ty: actual, .. }) if *actual == ty)
        && frame.except.windows(2).all(|pair| pair[0] != pair[1])
        && frame.except.iter().all(|field| fields.contains(field)))
        .then_some((slot, *record))
}

pub(crate) fn delegation_wrapper(graph: &Graph, target: Id) -> Id {
    match graph.nodes.get(&target) {
        Some(Node::CExport { function, .. }) => *function,
        _ => target,
    }
}

fn check_delegation_requirement<'a>(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    analysis: &mut Analysis,
    recorded: &mut BTreeMap<Id, (Id, &'a Delegation)>,
    requirement: Id,
    targets: &[Id],
    expected: &'a Delegation,
) {
    if expected
        .delegates()
        .any(|delegate| !memberships.get(&delegate).is_some_and(|m| m.exported))
    {
        analysis.error(
            "invalid_delegation",
            requirement,
            "the delegate must be a module export",
        );
        return;
    }
    if let Delegation::Default { default: value, .. } | Delegation::Bound { value, .. } = *expected
        && !literal_compatible(graph, value)
    {
        analysis.error(
            "invalid_delegation",
            requirement,
            "use a declared value for the fixed argument",
        );
        return;
    }
    if let Delegation::Projection { function, project } = *expected
        && (!matches!(
            graph.nodes.get(&function),
            Some(Node::Function {
                returns: Type::Record(_),
                ..
            })
        ) || !matches!(graph.nodes.get(&project), Some(Node::Function { .. })))
    {
        analysis.error(
            "invalid_delegation",
            requirement,
            "a result projection needs a record-returning delegate and a projection function",
        );
        return;
    }
    if let Delegation::Field { function, field } = *expected
        && field_projection(graph, function, field).is_none()
    {
        analysis.error(
            "invalid_delegation",
            requirement,
            "select a field of the delegate's return record",
        );
        return;
    }
    let mut wrappers = BTreeMap::<Id, Vec<Id>>::new();
    for &target in targets {
        wrappers
            .entry(delegation_wrapper(graph, target))
            .or_default()
            .push(target);
    }
    for (wrapper, targets) in wrappers {
        let public = memberships.get(&wrapper).is_some_and(|m| m.exported);
        let complete = public && forwarding::satisfies(graph, wrapper, expected);
        let stub = public
            .then(|| delegation_stub(graph, memberships, wrapper, expected))
            .flatten();
        let prior_requirement = recorded
            .get(&wrapper)
            .and_then(|&(id, spec)| (spec != expected).then_some(id));
        if let Some(prior) = prior_requirement {
            let mut diagnostic = Diagnostic::new(
                "conflicting_delegation_requirements",
                requirement,
                "a wrapper cannot satisfy two different forwarding contracts",
            );
            diagnostic.delegation = Some(DelegationEvidence {
                wrapper,
                expected: expected.clone(),
                prior_requirement: Some(prior),
            });
            analysis.diagnostics.push(diagnostic);
            return;
        }
        if !complete && stub.is_none() {
            let mut diagnostic = Diagnostic::new(
                "delegation_mismatch",
                requirement,
                "expected a public wrapper that applies the specified forwarding rule and passes its parameters in order",
            );
            diagnostic.delegation = Some(DelegationEvidence {
                wrapper,
                expected: expected.clone(),
                prior_requirement: None,
            });
            analysis.diagnostics.push(diagnostic);
            return;
        }
        recorded.entry(wrapper).or_insert((requirement, expected));
        if let Some(hole) = stub {
            analysis.pending_delegations.push(PendingDelegation {
                requirement,
                wrapper,
                hole,
                targets,
            });
        }
    }
}

pub(crate) fn can_call(
    memberships: &BTreeMap<Id, Membership>,
    caller_module: Option<Id>,
    function: Id,
) -> bool {
    memberships
        .get(&function)
        .is_none_or(|member| caller_module == Some(member.module) || member.exported)
}

pub(crate) fn signature_matches(
    graph: &Graph,
    function: Id,
    result: Type,
    inputs: impl ExactSizeIterator<Item = Type>,
) -> bool {
    let Some(Node::Function {
        params, returns, ..
    }) = graph.nodes.get(&function)
    else {
        return false;
    };
    *returns == result && params.len() == inputs.len() && params.iter().zip(inputs).all(|(id, expected)| {
        matches!(graph.nodes.get(id), Some(Node::Parameter { ty, .. }) if *ty == expected)
    })
}

/// A supported byte traversal receives and returns the same value state.
pub(crate) fn byte_fold_state(graph: &Graph, function: Id) -> Option<Type> {
    let Node::Function { returns, .. } = graph.nodes.get(&function)? else {
        return None;
    };
    let state = *returns;
    ((state.is_native_scalar() || matches!(state, Type::Record(_)))
        && signature_matches(graph, function, state, [state, Type::ByteView].into_iter()))
    .then_some(state)
}

/// Ordered walks start with a value state and receive one or more read-only views.
pub(crate) fn byte_walk_state(graph: &Graph, function: Id) -> Option<Type> {
    let Node::Function {
        params, returns, ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    let state = *returns;
    let types = (0..params.len()).map(|index| if index == 0 { state } else { Type::ByteView });
    ((2..=byte_chain::MAX_VIEWS + 1).contains(&params.len())
        && (state.is_native_scalar() || matches!(state, Type::Record(_)))
        && signature_matches(graph, function, state, types))
    .then_some(state)
}

fn exposes_value_layout(graph: &Graph, ty: Type) -> bool {
    !matches!(ty, Type::Record(record) if graph.opaque_record_owner(record).is_some())
}

fn supports_proof_record_layout(graph: &Graph, ty: Type) -> bool {
    let mut pending = vec![ty];
    let mut seen = BTreeSet::new();
    while let Some(ty) = pending.pop() {
        match ty {
            // The proof surface uses only scalar and record values.
            Type::Sum(_) => return false,
            Type::Record(record) if seen.insert(record) => {
                if graph.opaque_record_owner(record).is_some() {
                    return false;
                }
                for field in graph.record_fields(record).into_iter().flatten() {
                    if let Some(Node::RecordField {
                        ty: ty @ (Type::Record(_) | Type::Sum(_)),
                        ..
                    }) = graph.nodes.get(field)
                    {
                        pending.push(*ty);
                    }
                }
            }
            _ => {}
        }
    }
    true
}

pub(crate) fn example_target_matches(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    target: Id,
    returns: Type,
    inputs: &[Input],
) -> bool {
    if !exposes_value_layout(graph, returns)
        || inputs
            .iter()
            .any(|input| !exposes_value_layout(graph, input.ty()))
        || !input_values_compatible(graph, inputs)
    {
        return false;
    }
    if let Some((_, _, signature)) = graph
        .nodes
        .get(&target)
        .and_then(crate::model::c_abi::c_export)
    {
        return signature.graph_returns() == returns
            && signature
                .params()
                .map(|param| param.graph_type())
                .eq(inputs.iter().map(Input::ty));
    }
    memberships
        .get(&target)
        .is_some_and(|member| member.exported)
        && signature_matches(graph, target, returns, inputs.iter().map(Input::ty))
}

pub(crate) fn same_example_signature(graph: &Graph, original: Id, replacement: Id) -> bool {
    let Some(Node::Function {
        params, returns, ..
    }) = graph.nodes.get(&original)
    else {
        return false;
    };
    let types = params
        .iter()
        .map(|p| match graph.nodes.get(p) {
            Some(Node::Parameter { ty, .. }) if *ty != Type::Path => Some(*ty),
            _ => None,
        })
        .collect::<Option<Vec<_>>>();
    (returns.is_native_scalar() || matches!(returns, Type::Record(_) | Type::Sum(_)))
        && types.is_some_and(|t| signature_matches(graph, replacement, *returns, t.into_iter()))
}

pub(crate) fn return_value_compatible(graph: &Graph, expected: &ReturnValue) -> bool {
    example_value_matches(graph, expected, false, false)
}

pub(crate) fn value_seed_compatible(graph: &Graph, initial: &ReturnValue) -> bool {
    example_value_matches(graph, initial, true, true)
}

fn example_value_matches(
    graph: &Graph,
    value: &ReturnValue,
    complete: bool,
    private: bool,
) -> bool {
    match value {
        ReturnValue::Scalar(literal) => literal_compatible(graph, *literal),
        ReturnValue::Sum(value) => sum_fixture_matches(graph, value, complete, private),
        ReturnValue::Record { record, fields } => {
            (private || exposes_value_layout(graph, Type::Record(*record)))
                && record_value_matches(graph, *record, fields, complete, private)
        }
    }
}

pub(crate) fn input_values_compatible(graph: &Graph, inputs: &[Input]) -> bool {
    input_values_match(graph, inputs, false)
}

pub(crate) fn native_example_values_compatible(
    graph: &Graph,
    inputs: &[Input],
    expected: &ReturnValue,
) -> bool {
    // Internally generated witnesses may use private values that cannot be saved by a caller.
    input_values_match(graph, inputs, true) && example_value_matches(graph, expected, false, true)
}

fn input_values_match(graph: &Graph, inputs: &[Input], private: bool) -> bool {
    inputs.iter().all(|input| match input {
        Input::Record { record, fields } => {
            (private || exposes_value_layout(graph, input.ty()))
                && record_value_matches(graph, *record, fields, true, private)
        }
        Input::Choice(literal) => graph.code_for_choice(*literal).is_some(),
        Input::Sum(value) => sum_fixture_matches(graph, value, true, private),
        _ => true,
    })
}

fn sum_fixture_matches(
    graph: &Graph,
    value: &crate::model::SumLiteral,
    complete: bool,
    private: bool,
) -> bool {
    if graph.owned_variant(value.sum).is_some() {
        return false;
    }
    match (
        graph.sum_payload(value.sum, value.variant),
        value.payload.as_deref(),
    ) {
        (Some(None), None) => true,
        (Some(Some(ty)), Some(payload)) => {
            payload.ty() == ty && example_value_matches(graph, payload, complete, private)
        }
        _ => false,
    }
}

fn literal_compatible(graph: &Graph, value: Literal) -> bool {
    match value {
        Literal::Choice(literal) => graph.code_for_choice(literal).is_some(),
        _ => true,
    }
}

fn record_value_matches(
    graph: &Graph,
    record: Id,
    fields: &BTreeMap<Id, ReturnValue>,
    complete: bool,
    private: bool,
) -> bool {
    graph.record_fields(record).is_some_and(|declared| {
        let mut matched = 0;
        for field in declared {
            if let Some(value) = fields.get(field) {
                if !matches!(graph.nodes.get(field), Some(Node::RecordField { ty, .. }) if *ty == value.ty())
                    || !example_value_matches(graph, value, complete, private)
                {
                    return false;
                }
                matched += 1;
            } else if complete && graph.record_default(*field).is_none() {
                return false;
            }
        }
        matched == fields.len()
    })
}

fn fixture_name(name: &str) -> bool {
    let mut bytes = name.bytes();
    name.len() <= 128
        && bytes
            .next()
            .is_some_and(|byte| byte.is_ascii_alphanumeric())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

fn valid_file_read_limits(graph: &Graph, targets: &[Id], limits: &[FileReadLimit]) -> bool {
    let Some(entry) = graph
        .entry_interface()
        .filter(|entry| targets == [entry.entry])
    else {
        return false;
    };
    if limits.is_empty() {
        return false;
    }
    let mut seen = BTreeSet::new();
    limits.iter().all(|limit| {
        entry
            .bind_read_limit(*limit)
            .is_some_and(|bound| seen.insert((bound.parameter, bound.scope)))
    })
}

#[derive(Debug, Serialize)]
pub struct Hole {
    node: Id,
    ty: Type,
    bindings: Vec<Id>,
    functions: Vec<Id>,
}

#[derive(Debug, Default, Serialize)]
pub struct Analysis {
    pub diagnostics: Vec<Diagnostic>,
    pub holes: Vec<Hole>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_file_effects: Vec<PendingFileEffects>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_delegations: Vec<PendingDelegation>,
    #[serde(skip)]
    output_commit: Option<CheckedPublication>,
    #[serde(skip)]
    entry_types: Option<Vec<Type>>,
    #[serde(skip)]
    json_types: BTreeMap<Id, Type>,
    #[serde(skip)]
    artifact_outcomes: BTreeMap<Id, ArtifactOutcome>,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct PendingDelegation {
    pub requirement: Id,
    pub wrapper: Id,
    pub hole: Id,
    #[serde(skip)]
    targets: Vec<Id>,
}

#[derive(Clone, Copy)]
pub enum CheckMode {
    Validate,
    Query,
}

impl Analysis {
    pub(crate) fn json_type(&self, value: Id) -> Type {
        self.json_types[&value]
    }

    pub(crate) fn artifact_outcome(&self, scope: Id) -> ArtifactOutcome {
        self.artifact_outcomes[&scope]
    }

    fn invalid_fixture(&mut self, node: Id, field: &'static str, index: Option<usize>, name: &str) {
        let mut diagnostic = Diagnostic::new(
            "invalid_fixture_name",
            node,
            "use a 1–128 byte filename starting with an ASCII letter or digit. Use ASCII letters, digits, '.', '_' or '-' after the first character",
        );
        diagnostic.fixture = Some(FixtureName {
            field,
            index,
            name_prefix: name.chars().take(32).collect(),
            byte_length: name.len(),
        });
        self.diagnostics.push(diagnostic);
    }

    fn error(
        &mut self,
        code: &'static str,
        node: impl Into<Option<Id>>,
        message: impl Into<String>,
    ) {
        self.diagnostics.push(Diagnostic::new(code, node, message));
    }
}

pub(crate) fn validate(graph: &Graph) -> Result<(), Vec<Diagnostic>> {
    CheckedGraph::new(graph).map(drop)
}

/// Path routing requires sound types and references. It can resolve a path
/// mismatch or an unknown origin, so those failures are checked in the result.
/// The returned permissions cover only publication at the executable entry.
/// `None` means the draft has no publication requirement.
pub(crate) fn path_routing_permissions(
    graph: &Graph,
) -> Result<Option<(Id, BTreeSet<FilePermission>)>, Vec<Diagnostic>> {
    let publication = |analysis: &Analysis| {
        graph.entry.zip(
            analysis
                .output_commit
                .as_ref()
                .map(CheckedPublication::file_permissions),
        )
    };
    match validate_structure(graph) {
        Ok(analysis) => Ok(publication(&analysis)),
        Err(analysis)
            if analysis.diagnostics.iter().all(|issue| {
                issue
                    .file_effect
                    .as_ref()
                    .is_some_and(|effect| effect.parameter.is_some())
                    || matches!(
                        issue.pending_condition,
                        Some(PendingCondition::FileEffect {
                            effect: Some(_),
                            ..
                        })
                    )
            }) =>
        {
            Ok(publication(&analysis))
        }
        Err(analysis) => Err(analysis.diagnostics),
    }
}

/// Structural and type analysis of this particular immutable graph.
/// The analysis can still contain holes and pending requirements.
pub(crate) struct CheckedGraph<'a> {
    graph: &'a Graph,
    analysis: Arc<Analysis>,
}

impl<'a> CheckedGraph<'a> {
    pub(crate) fn new(graph: &'a Graph) -> Result<Self, Vec<Diagnostic>> {
        let analysis = validate_structure(graph).map_err(|result| result.diagnostics)?;
        Ok(Self { graph, analysis })
    }

    pub(crate) fn graph(&self) -> &'a Graph {
        self.graph
    }

    pub(crate) fn analysis(&self) -> &Analysis {
        &self.analysis
    }
}

fn validate_structure(graph: &Graph) -> Result<Arc<Analysis>, Box<Analysis>> {
    if let Some(analysis) = graph.cached_analysis() {
        return Ok(analysis);
    }
    let analysis = analyze(graph, CheckMode::Validate);
    if !analysis.diagnostics.is_empty() {
        return Err(Box::new(analysis));
    }
    let analysis = Arc::new(analysis);
    graph.cache_analysis(&analysis);
    Ok(analysis)
}

pub(crate) fn validate_transition<'a>(
    base: &Graph,
    draft: &'a Graph,
) -> Result<CheckedGraph<'a>, Vec<Diagnostic>> {
    let checked = CheckedGraph::new(draft)?;
    let mut diagnostics = Vec::new();
    for pending in &checked.analysis().pending_delegations {
        let Some(Node::Requirement {
            targets,
            delegation: Some(prior),
            ..
        }) = base.nodes.get(&pending.requirement)
        else {
            continue;
        };
        let Node::Requirement {
            delegation: Some(expected),
            ..
        } = &draft.nodes[&pending.requirement]
        else {
            unreachable!("pending delegation identifies a delegation requirement");
        };
        if prior == expected
            && pending.targets.iter().any(|&target| {
                targets.contains(&target)
                    && forwarding::satisfies(base, delegation_wrapper(base, target), prior)
            })
        {
            let mut diagnostic = Diagnostic::new(
                "delegation_reopened",
                pending.requirement,
                "a completed forwarding contract cannot become pending again",
            );
            diagnostic.delegation = Some(DelegationEvidence {
                wrapper: pending.wrapper,
                expected: expected.clone(),
                prior_requirement: None,
            });
            diagnostics.push(diagnostic);
        }
    }
    if diagnostics.is_empty() {
        Ok(checked)
    } else {
        Err(diagnostics)
    }
}

pub fn analyze(graph: &Graph, mode: CheckMode) -> Analysis {
    let mut analysis = Analysis::default();
    let memberships = graph.function_memberships();
    structure(graph, &memberships, &mut analysis);
    let layouts = if analysis.diagnostics.is_empty() {
        value_layout::check_owned_layouts(graph, &mut analysis)
    } else {
        value_layout::OwnedLayouts::default()
    };
    if analysis.diagnostics.is_empty() {
        let functions = match mode {
            CheckMode::Validate => None,
            CheckMode::Query => Some(FunctionCandidates::collect(graph)),
        };
        let mut checker = Checker {
            graph,
            analysis,
            functions,
            memberships,
            layouts,
            inline_array_elements: 0,
            inline_array_bytes: 0,
        };
        checker.program();
        analysis = checker.analysis;
        if analysis.diagnostics.is_empty() {
            ScopeIndex::check_current(graph, &checker.memberships, &mut analysis.diagnostics);
            parameter_flow::check_current(graph, &mut analysis.diagnostics);
            effects::check_policy_paths(graph, &mut analysis.diagnostics);
            if analysis.diagnostics.is_empty() {
                analysis.pending_file_effects =
                    check_file_effect_requirements(graph, &mut analysis.diagnostics);
                publication::check_effects(graph, &checker.memberships, &mut analysis);
            }
        }
    }
    analysis
}

pub(crate) fn analyze_retired_rule(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    effects: Option<&EffectIndex>,
    calls: Option<&ScopeIndex>,
    id: Id,
    old: &Node,
) -> Analysis {
    let Node::Requirement {
        targets,
        delegation,
        allowed_file_effects,
        forbid_calls,
        ..
    } = old
    else {
        unreachable!("an inherited rule is a requirement")
    };
    // Both snapshots were already checked. Only the old links and obligations
    // need checking in the candidate, independently of the current rules.
    let mut analysis = Analysis::default();
    if let Some(allowed) = allowed_file_effects {
        check_file_effect_policy(graph, id, targets, allowed, &mut analysis);
    }
    if let Some(delegation) = delegation {
        check_delegation_requirement(
            graph,
            memberships,
            &mut analysis,
            &mut BTreeMap::new(),
            id,
            targets,
            delegation,
        );
    }
    check_requirement_targets(graph, id, targets, &mut analysis);
    if let Some(scope) = forbid_calls {
        analysis.diagnostics.extend(
            calls
                .expect("historical call policies have an index")
                .check(graph, memberships, id, targets, scope, true),
        );
    }
    if analysis.diagnostics.is_empty()
        && let Some(allowed) = allowed_file_effects
        && let Some(pending) = effects::check_requirement(
            graph,
            effects.expect("historical file policies have an effect index"),
            id,
            targets,
            allowed,
            &mut analysis.diagnostics,
        )
    {
        analysis.pending_file_effects.push(pending);
    }
    analysis
}

fn check_file_effect_policy(
    graph: &Graph,
    id: Id,
    targets: &[Id],
    policy: &FileEffectPolicy,
    analysis: &mut Analysis,
) {
    if let Err(message) = effects::validate_policy(graph, targets, policy) {
        analysis.error("invalid_file_effect_requirement", id, message);
    }
}

fn check_requirement_targets(graph: &Graph, id: Id, targets: &[Id], analysis: &mut Analysis) {
    let mut unique = BTreeSet::new();
    for target in targets {
        if !unique.insert(target) {
            analysis.error("duplicate_target", id, format!("duplicate target {target}"));
        } else if !graph
            .nodes
            .get(target)
            .is_some_and(|node| node.role() != Role::Requirement)
        {
            analysis.error(
                "invalid_target",
                id,
                format!("target {target} must be a program node"),
            );
        }
    }
}

pub struct Buildable<'a> {
    graph: &'a Graph,
    analysis: Arc<Analysis>,
    entry: Id,
    reachable: BTreeSet<Id>,
    imports: BTreeSet<Id>,
    max_fold_buffer_bytes: Option<u32>,
}

impl<'a> Buildable<'a> {
    pub fn new(graph: &'a Graph) -> Result<Self, Vec<Diagnostic>> {
        match validate_structure(graph) {
            Ok(analysis) => Self::build(
                graph,
                &analysis.holes,
                Vec::new(),
                Some(Arc::clone(&analysis)),
            ),
            Err(analysis) => Self::build(graph, &analysis.holes, analysis.diagnostics, None),
        }
    }

    pub(crate) fn from_checked(checked: &CheckedGraph<'a>) -> Result<Self, Vec<Diagnostic>> {
        Self::build(
            checked.graph(),
            &checked.analysis.holes,
            Vec::new(),
            Some(Arc::clone(&checked.analysis)),
        )
    }

    fn build(
        graph: &'a Graph,
        holes: &[Hole],
        mut diagnostics: Vec<Diagnostic>,
        analysis: Option<Arc<Analysis>>,
    ) -> Result<Self, Vec<Diagnostic>> {
        let reachable = graph
            .entry
            .zip(analysis.as_deref())
            .map(|(entry, checked)| {
                let verifier = checked
                    .output_commit
                    .as_ref()
                    .and_then(|output| output.verification.as_ref())
                    .map(|verifier| verifier.function);
                executable_closure(graph, entry, verifier)
            });
        diagnostics.extend(
            holes
                .iter()
                .filter(|hole| {
                    reachable
                        .as_ref()
                        .is_none_or(|ids| ids.contains(&hole.node))
                })
                .map(|hole| {
                    Diagnostic::new(
                        "unfilled_hole",
                        hole.node,
                        "fill this hole before compiling",
                    )
                }),
        );
        let Some(entry) = graph.entry else {
            diagnostics.push(Diagnostic::new(
                "missing_entry",
                None,
                "select an entry function",
            ));
            return Err(diagnostics);
        };
        if !diagnostics.is_empty() {
            return Err(diagnostics);
        }
        let reachable = reachable.expect("reachable nodes of a validated executable entry");
        let mut imports = BTreeSet::new();
        for &id in &reachable {
            let import = match graph.nodes[&id] {
                Node::UnsafeCCall { import, .. } => import,
                Node::WithCResource { resource, .. } => resource,
                _ => continue,
            };
            if graph.native_archive(import).is_none() {
                return Err(vec![external_link_required(id)]);
            }
            imports.insert(import);
        }
        Ok(Self {
            graph,
            entry,
            reachable,
            imports,
            max_fold_buffer_bytes: None,
            analysis: analysis.expect("a buildable graph has checked analysis"),
        })
    }

    pub fn graph(&self) -> &'a Graph {
        self.graph
    }

    pub fn entry(&self) -> Id {
        self.entry
    }

    pub(crate) fn output_signals(&self, effects: &EffectIndex) -> (bool, bool) {
        let fold_stdout = effects.can_route_fold_to_stdout(self.entry);
        let report_broken_pipe = self.transactional_output().is_some()
            || fold_stdout
            || effects.checked_save(self.entry).is_some();
        let report_file_limit = fold_stdout
            || effects.effect(self.entry, FileEffect::Write).is_some()
            || effects.witness(self.entry, Effect::ArtifactWrite).is_some()
            || self
                .transactional_output()
                .is_some_and(|output| !matches!(output.source, PublicationSource::Path));
        (report_broken_pipe, report_file_limit)
    }

    pub(crate) fn transactional_output(&self) -> Option<&CheckedPublication> {
        self.analysis.output_commit.as_ref()
    }

    pub(crate) fn analysis(&self) -> &Analysis {
        &self.analysis
    }

    pub fn entry_types(&self) -> &[Type] {
        self.analysis
            .entry_types
            .as_deref()
            .expect("validated entry")
    }

    pub(crate) fn with_fold_buffer_cap(mut self, cap: Option<u32>) -> Self {
        self.max_fold_buffer_bytes = cap;
        self
    }

    pub(crate) fn fold_buffer_cap(&self) -> Option<u32> {
        self.max_fold_buffer_bytes
    }

    pub(crate) fn nodes(&self) -> impl Iterator<Item = (&Id, &Node)> {
        self.reachable.iter().map(|id| (id, &self.graph.nodes[id]))
    }

    pub(crate) fn imports(&self) -> &BTreeSet<Id> {
        &self.imports
    }
}

pub(crate) fn executable_nodes(graph: &Graph, entry: Id) -> BTreeSet<Id> {
    let verifier = graph
        .entry_publication()
        .and_then(|(_, output)| output.verify_candidate)
        .map(|verifier| verifier.function);
    executable_closure(graph, entry, verifier)
}

fn executable_closure(graph: &Graph, entry: Id, verifier: Option<Id>) -> BTreeSet<Id> {
    let mut seen = BTreeSet::new();
    let mut pending = vec![entry];
    if let Some(command) = graph.command_line() {
        pending.extend(command.parsers.iter().map(|parser| parser.function));
    }
    pending.extend(verifier);
    while let Some(id) = pending.pop() {
        if seen.insert(id)
            && let Some(node) = graph.nodes.get(&id)
        {
            node.executable_dependencies(|dependency| pending.push(dependency));
        }
    }
    seen
}

pub(crate) fn external_link_required(call: Id) -> Diagnostic {
    Diagnostic::new(
        "external_link_required",
        call,
        "build a library object and link an implementation for the declared C import",
    )
}

pub(crate) fn entry_types(graph: &Graph, entry: Id) -> Option<Vec<Type>> {
    let Node::Function {
        params, returns, ..
    } = graph.nodes.get(&entry)?
    else {
        return None;
    };
    if *returns != Type::I32 {
        let (_, output) = graph.entry_publication()?;
        let variant = output
            .verify_candidate
            .and_then(|verify| verify.success_variant);
        let returned = variant.is_none()
            && graph
                .entry_interface()
                .and_then(|entry| entry.publication_source(output.destination))
                .is_some_and(|source| matches!(source, PublicationSource::Returned(_)));
        let staged = matches!(returns, Type::Sum(_))
            && variant.is_some()
            && !graph.result_owns_storage(*returns);
        if !(returned || staged) {
            return None;
        }
    }
    i32::try_from(params.len()).ok()?.checked_add(1)?;
    let command_line = graph.command_line();
    params
        .iter()
        .map(|id| match graph.nodes.get(id) {
            Some(Node::Parameter { ty, .. })
                if matches!(ty, Type::I32 | Type::I64 | Type::Bool | Type::Path)
                    || command_line.is_some_and(|command| {
                        *ty == Type::ByteView
                            || command.parsers.iter().any(|parser| parser.parameter == *id)
                            || command
                                .choice
                                .is_some_and(|choice| choice.parameter() == *id)
                    }) =>
            {
                Some(*ty)
            }
            _ => None,
        })
        .collect()
}

pub(crate) fn executable_inputs_match(types: &[Type], inputs: &[Input], exit_code: u8) -> bool {
    (exit_code == USAGE_EXIT && !types.is_empty() && inputs.len() != types.len())
        || inputs.iter().map(Input::ty).eq(types.iter().copied())
}

fn structure(graph: &Graph, memberships: &BTreeMap<Id, Membership>, analysis: &mut Analysis) {
    if graph.format != FORMAT {
        analysis.error(
            "unsupported_format",
            None,
            format!("expected program graph format {FORMAT}"),
        );
    }
    if graph.next_id == 0
        || graph.nodes.contains_key(&Id(0))
        || graph
            .nodes
            .last_key_value()
            .is_some_and(|(id, _)| id.0 >= graph.next_id)
    {
        analysis.error(
            "invalid_id_sequence",
            None,
            "node IDs must be positive and below next_id",
        );
    }
    let entry_types = graph.entry.and_then(|entry| entry_types(graph, entry));
    if let Some(entry) = graph.entry
        && entry_types.is_none()
    {
        analysis.error(
            "invalid_entry",
            entry,
            "return i32, a sum with a declared publication success variant, or owned_bytes bound to a command-line output. Use supported argument types or declared parsers",
        );
    }

    let mut symbols = BTreeSet::<&str>::new();
    let mut record_owners = BTreeSet::new();
    let mut format_owners = BTreeSet::new();
    let mut predicate_pins = BTreeMap::new();
    let mut pending = Vec::new();
    let mut seen = BTreeSet::new();
    let mut delegations = BTreeMap::new();
    let mut reference_policies = BTreeMap::new();
    let mut command_line_seen = false;
    let entry_interface = graph.entry_interface();
    let command_line = entry_interface.is_some_and(|entry| entry.command.is_some());
    for (&id, node) in &graph.nodes {
        if let Some(ty) = node.declared_type()
            && let Some(record) = ty.record_id()
            && graph.record_value_type(record) != Some(ty)
        {
            analysis.error(
                "invalid_record_type",
                id,
                "use record for owned fields and borrowed_record for a declaration with a byte_view field",
            );
        }
        if let Some(Type::Choice(choice)) = node.declared_type()
            && graph.choice_variants(choice).is_none()
        {
            analysis.error(
                "invalid_choice_type",
                id,
                "type must reference a choice declaration",
            );
        }
        if let Some(Type::ArrayView(view)) = node.declared_type() {
            if graph.array_view_element(view).is_none() {
                analysis.error(
                    "invalid_array_view_type",
                    id,
                    "select a declared array view type",
                );
            }
            if !matches!(node, Node::Parameter { .. } | Node::Hole { .. }) {
                analysis.error(
                    "escaping_array_view",
                    id,
                    "use a read-only array view as a function parameter",
                );
            }
        }
        if node.declared_type() == Some(Type::ArtifactOutput)
            && !matches!(node, Node::Parameter { .. })
        {
            analysis.error(
                "escaping_artifact_output",
                id,
                "lend an artifact writer through a function parameter",
            );
        }
        if node.declared_type() == Some(Type::FileView)
            && !matches!(node, Node::Parameter { .. } | Node::Hole { .. })
        {
            analysis.error(
                "escaping_file_view",
                id,
                "lend an open file through a function parameter without storing it",
            );
        }
        if let Some(Type::Sum(sum)) = node.declared_type() {
            if graph.sum_variants(sum).is_none() {
                analysis.error(
                    "invalid_sum_type",
                    id,
                    "type must reference a sum declaration",
                );
            } else if graph.owned_variant(sum).is_some()
                && !matches!(
                    node,
                    Node::Function { .. } | Node::IfValue { .. } | Node::Hole { .. }
                )
            {
                analysis.error("owned_outcome_type", id, "return an outcome that owns storage without storing or passing it as a copyable value");
            }
        }
        match node {
            Node::Call {
                function,
                args: args @ crate::model::CallArguments::Bound(_),
            } if graph.invocation(*function, args).is_none() => {
                analysis.error(
                    "invalid_call_bindings",
                    id,
                    "bind an expression to each formal parameter exactly once",
                );
            }
            Node::NativeArchive {
                name,
                sha256,
                targets,
            } => {
                seen.insert(id);
                if name.trim().is_empty() {
                    analysis.error(
                        "empty_name",
                        id,
                        "provide a nonempty display name for the archive",
                    );
                }
                match (sha256, targets) {
                    (Some(digest), None) => check_archive_digest(digest, id, analysis),
                    (None, Some(targets)) if !targets.is_empty() => {
                        for digest in targets.values() {
                            check_archive_digest(digest, id, analysis);
                        }
                    }
                    _ => analysis.error(
                        "invalid_native_archive_targets",
                        id,
                        "provide one sha256 or nonempty targets for a shared native archive",
                    ),
                }
            }
            Node::CommandLine { .. } => {
                pending.push((id, 1));
                cli::check(graph, memberships, id, node, command_line_seen, analysis);
                command_line_seen = true;
            }
            Node::SumType { name, variants } => {
                pending.push((id, 1));
                sum::check_definition(graph, id, name, variants, analysis);
            }
            Node::ArrayViewType { name, element } => {
                pending.push((id, 1));
                check_display_name(analysis, id, name);
                let owned = match *element {
                    Type::Choice(choice) => graph.choice_variants(choice).is_some(),
                    Type::Record(record) => graph.record_value_type(record) == Some(*element),
                    Type::Sum(sum) => {
                        graph.sum_variants(sum).is_some() && graph.owned_variant(sum).is_none()
                    }
                    ty => ty.is_native_scalar(),
                };
                if !owned {
                    analysis.error(
                        "invalid_array_view_type",
                        id,
                        "use a copyable array element type",
                    );
                }
            }
            Node::RecordProjection { name, .. } => {
                pending.push((id, 1));
                check_display_name(analysis, id, name);
                if let Err(message) = RecordProjection::resolve(graph, id) {
                    analysis.error("invalid_record_projection", id, message);
                }
            }
            Node::BinaryRecordLayout { name, .. } | Node::BinaryLayoutFamily { name, .. } => {
                pending.push((id, 1));
                check_display_name(analysis, id, name);
                if let Err(message) = BinaryLayouts::resolve(graph, id) {
                    analysis.error("invalid_binary_record_layout", id, message);
                }
            }
            Node::ChoiceType { name, variants } => {
                pending.push((id, 1));
                if name.trim().is_empty() || variants.is_empty() {
                    analysis.error(
                        "invalid_choice_type",
                        id,
                        "name the choice and declare at least one variant",
                    );
                }
                let mut names = BTreeSet::new();
                let mut codes = BTreeSet::new();
                for variant in variants {
                    if let Some(Node::ChoiceVariant { name, code }) = graph.nodes.get(variant)
                        && (name.trim().is_empty() || !names.insert(name) || !codes.insert(code))
                    {
                        analysis.error(
                            "invalid_choice_variant",
                            *variant,
                            "choose a distinct nonempty name and code for each variant",
                        );
                    }
                }
            }
            Node::RecordType { name, fields } => {
                pending.push((id, 1));
                if name.trim().is_empty() {
                    analysis.error("invalid_record_name", id, "name the record type");
                }
                let mut names = BTreeSet::new();
                for &field in fields {
                    let Some(Node::RecordField { name, ty, default }) = graph.nodes.get(&field)
                    else {
                        continue;
                    };
                    if name.trim().is_empty()
                        || !names.insert(name)
                        || !(ty.is_native_scalar()
                            || matches!(ty, Type::Sum(_))
                            || ty.is_read_only_borrow()
                            || matches!(ty, Type::Record(_)))
                        || ty
                            .record_id()
                            .is_some_and(|child| graph.record_value_type(child) != Some(*ty))
                    {
                        analysis.error(
                            "invalid_record_field",
                            field,
                            "a record field needs a distinct name and its declared owned or read-only borrowed type",
                        );
                    }
                    if let Some(value) = default
                        && (value.ty() != *ty || !literal_compatible(graph, *value))
                    {
                        analysis.error(
                            "invalid_record_default",
                            field,
                            "give the field a scalar default of its declared type",
                        );
                    }
                }
            }
            Node::CExport {
                symbol,
                function,
                arity,
                signature,
                result,
                layout,
            } => {
                seen.insert(id);
                if !crate::model::c_abi::valid_symbol(symbol) || !symbols.insert(symbol) {
                    analysis.error("invalid_c_symbol", id, "use a distinct ASCII C symbol");
                }
                let compatible = CSignatureRef::declared(
                    *arity,
                    signature.as_ref(),
                    result.as_ref(),
                    layout.as_ref(),
                )
                .is_some_and(|sig| {
                    sig.returns().graph_type().is_native_scalar()
                        && signature_matches(
                            graph,
                            *function,
                            sig.graph_returns(),
                            sig.params().map(|p| p.graph_type()),
                        )
                });
                if !memberships.get(function).is_some_and(|m| m.exported) || !compatible {
                    analysis.error(
                        "invalid_c_export",
                        id,
                        "provide an arity or C signature matching a module export and its result",
                    );
                }
                if let (Some(signature), Some(result)) = (signature, result)
                    && !c_buffer_result_matches(graph, signature, result)
                {
                    analysis.error(
                        "invalid_c_export_result",
                        id,
                        "map the C return value and distinct byte-parameter lengths to all fields of a compatible record",
                    );
                }
                if let (Some(signature), Some(layout)) = (signature, layout)
                    && !c_argument_layout_matches(
                        CSignatureRef::typed(signature, result.as_ref()),
                        None,
                        &layout.arguments,
                        layout.on_negative_length,
                    )
                {
                    analysis.error(
                        "invalid_c_argument_layout",
                        id,
                        "place each C argument component once and set a typed result for negative signed lengths",
                    );
                }
            }
            Node::CImport {
                symbol,
                signature,
                archive,
                result,
                non_null_empty,
                borrow,
                invalidates,
                layout,
            } => {
                seen.insert(id);
                if !crate::model::c_abi::valid_symbol(symbol) || !symbols.insert(symbol) {
                    analysis.error("invalid_c_symbol", id, "use a distinct ASCII C symbol");
                }
                if !signature.returns.graph_type().is_native_scalar() {
                    analysis.error(
                        "invalid_c_import",
                        id,
                        "a C import needs an i32, u32, size or f64 return type",
                    );
                }
                if let Some(result) = result
                    && !c_buffer_result_matches(graph, signature, result)
                {
                    analysis.error(
                        "invalid_c_import_result",
                        id,
                        "map the C return value and distinct byte-parameter lengths to all fields of a compatible record",
                    );
                }
                let mut positions = BTreeSet::new();
                if !non_null_empty.iter().all(|&position| {
                    c_byte_parameter(signature, position) && positions.insert(position)
                }) {
                    analysis.error(
                        "invalid_c_empty_pointer_policy",
                        id,
                        "select distinct byte parameters for non-null addresses on empty input",
                    );
                }
                check_archive(graph, archive.as_ref(), id, analysis);
                let mut resources = BTreeSet::new();
                if !invalidates.iter().all(|id| {
                    resources.insert(id)
                        && matches!(graph.nodes.get(id), Some(Node::CResource { .. }))
                }) {
                    analysis.error(
                        "invalid_c_resource_invalidation",
                        id,
                        "select distinct declared resources that this C call can invalidate",
                    );
                }
                if let Some(borrow) = borrow
                    && (!matches!(
                        graph.nodes.get(&borrow.resource),
                        Some(Node::CResource { .. })
                    ) || match (borrow.argument, layout.is_some()) {
                        (Some(position), false) => position > signature.params.len(),
                        (None, true) => false,
                        _ => true,
                    } || archive.is_some())
                {
                    analysis.error(
                        "invalid_c_resource_borrow",
                        id,
                        "select a resource, place its argument in the natural or explicit order, and use the resource's archive",
                    );
                }
                if let Some(layout) = layout
                    && !c_argument_layout_matches(
                        CSignatureRef::typed(signature, result.as_ref()),
                        *borrow,
                        &layout.arguments,
                        layout.on_overflow,
                    )
                {
                    analysis.error(
                        "invalid_c_argument_layout",
                        id,
                        "place each C argument component once and set a typed overflow result for narrowed lengths passed by value",
                    );
                }
            }
            Node::CResource {
                c_tag,
                acquire_params,
                acquire_borrow,
                release_returns,
                require_release_result,
                release_retry,
                archive,
                ..
            } => {
                seen.insert(id);
                for symbol in node.native_symbols() {
                    if !crate::model::c_abi::valid_symbol(symbol) || !symbols.insert(symbol) {
                        analysis.error(
                            "invalid_c_symbol",
                            id,
                            "use distinct ASCII C symbols for acquisition, release and any fallback",
                        );
                    }
                }
                if !crate::model::c_abi::valid_symbol(c_tag)
                    || !acquire_params
                        .iter()
                        .all(|ty| ty.is_acquisition_parameter())
                    || release_returns.is_some_and(|ty| !ty.is_release_status())
                {
                    analysis.error(
                        "invalid_c_resource",
                        id,
                        "provide an opaque C struct tag or void, scalar or read-only byte acquisition parameters, and a void or integer release result",
                    );
                }
                if let Some(borrow) = acquire_borrow
                    && (borrow.resource == id
                        || !matches!(
                            graph.nodes.get(&borrow.resource),
                            Some(Node::CResource { .. })
                        )
                        || borrow
                            .argument
                            .is_some_and(|position| position > acquire_params.len()))
                {
                    analysis.error(
                        "invalid_c_acquire_borrow",
                        id,
                        "select a different declared parent resource and a valid logical argument position",
                    );
                }
                if *require_release_result && release_returns.is_none() {
                    analysis.error(
                        "invalid_c_resource",
                        id,
                        "declare a scalar result to require capture on release",
                    );
                }
                if let Some(retry) = release_retry
                    && (!release_returns
                        .is_some_and(|ty| ty.graph_type() == retry.retained_result.ty())
                        || retry
                            .fallback_returns
                            .is_some_and(|ty| !ty.is_release_status()))
                {
                    analysis.error(
                        "invalid_c_release_retry",
                        id,
                        "match a scalar release result and declare a void or scalar fallback",
                    );
                }
                check_archive(graph, archive.as_ref(), id, analysis);
            }
            Node::Module {
                name,
                functions,
                exports,
                records,
                opaque_records,
                contracts,
                formats,
            } => {
                pending.push((id, 1));
                module_exports(id, name, functions, exports, analysis);
                let mut format_names = BTreeSet::new();
                for &format in formats {
                    if !graph
                        .nodes
                        .get(&format)
                        .and_then(BinaryLayouts::name)
                        .is_some_and(|name| {
                            format_names.insert(name) && format_owners.insert(format)
                        })
                    {
                        analysis.error("invalid_module_format", id,
                            format!("select a binary layout or family with a distinct name and a single module for {format}"));
                    }
                }
                let mut declared = BTreeSet::new();
                for &contract in contracts {
                    let valid = matches!(graph.nodes.get(&contract), Some(Node::Requirement {
                        retained: true, targets, postcondition: Some(condition), ..
                    }) if condition.is_self_contained()
                        && matches!(targets.as_slice(), [target] if exports.contains(target)
                            || (*target == id && condition.applies_to_exports())));
                    if !valid || !declared.insert(contract) {
                        analysis.error(
                            "invalid_module_contract",
                            id,
                            format!("contract {contract} must be a distinct retained postcondition for an export or this module"),
                        );
                    }
                }
                let mut record_names = BTreeSet::new();
                for (declarations, published, code) in [
                    (records, true, "invalid_public_record"),
                    (opaque_records, false, "invalid_opaque_record"),
                ] {
                    for &record in declarations {
                        let Some(Node::RecordType { name, .. }) = graph.nodes.get(&record) else {
                            analysis.error(code, id, format!("select a record type for {record}"));
                            continue;
                        };
                        if !record_owners.insert(record) {
                            analysis.error(
                                code,
                                id,
                                format!("record {record} needs a single owning module"),
                            );
                        } else if published && !record_names.insert(name) {
                            analysis.error(
                                "duplicate_public_record",
                                record,
                                format!("public record name {name} is already used in this module"),
                            );
                        }
                    }
                }
            }
            Node::Function { params, .. } => {
                if !memberships.contains_key(&id) {
                    pending.push((id, 1));
                }
                let mut roles = BTreeSet::new();
                for parameter in params {
                    if let Some(Node::Parameter {
                        role: Some(role), ..
                    }) = graph.nodes.get(parameter)
                        && !roles.insert(*role)
                    {
                        analysis.error("duplicate_parameter_role", id,
                            format!("role {role} must identify a single formal parameter in this function"));
                    }
                }
            }
            Node::ParameterRole { key, name, ty } => {
                seen.insert(id);
                let allowed_type = match *ty {
                    Type::Bool | Type::I32 | Type::I64 | Type::F64 | Type::Size | Type::Path => {
                        true
                    }
                    Type::Record(record) => graph.record_value_type(record) == Some(*ty),
                    _ => false,
                };
                if key.trim().is_empty() || name.trim().is_empty() || !allowed_type {
                    analysis.error(
                        "invalid_parameter_role",
                        id,
                        "give the parameter role a qualified key, a name, and a built-in scalar, path, or owned record type",
                    );
                }
                let declared = graph.nodes.role_declarations(key);
                if declared.first() != Some(&id) {
                    analysis.error(
                        "duplicate_parameter_role_key",
                        id,
                        "parameter role keys must be unique",
                    );
                }
            }
            Node::Parameter {
                ty,
                role: Some(role),
                ..
            } => {
                if graph.parameter_role_type(*role) != Some(*ty)
                    || !graph
                        .incoming()
                        .parent(id)
                        .and_then(|parent| graph.nodes.get(&parent))
                        .is_some_and(|owner| matches!(owner, Node::Function { .. }))
                {
                    analysis.error(
                        "invalid_parameter_role",
                        id,
                        format!("role {role} must match the type of a formal function parameter"),
                    );
                }
            }
            Node::PolicyPathDefinition { requirements } => {
                seen.insert(id);
                if let Err(diagnostic) =
                    effects::check_policy_path_definition(graph, id, requirements)
                {
                    analysis.diagnostics.push(diagnostic);
                }
            }
            Node::Requirement {
                retained,
                preserve_reference,
                preserve_result_from,
                postcondition,
                statement,
                targets,
                delegation,
                allowed_file_effects,
                file_read_limits,
                substitute,
                expected_result,
                exit_code,
                inputs,
                files,
                streams,
                argv,
                arguments,
                ..
            } => {
                seen.insert(id);
                if preserve_result_from.is_some() || postcondition.is_some() {
                    let result_type = |ty: Type| {
                        (ty.is_native_scalar() || matches!(ty, Type::Record(_)))
                            && supports_proof_record_layout(graph, ty)
                    };
                    let supported_public_value_signature = |target| {
                        memberships
                            .get(target)
                            .is_some_and(|member| member.exported)
                            && matches!(graph.nodes.get(target), Some(Node::Function { returns, params, .. })
                                if result_type(*returns) && params.iter().all(|param| matches!(
                                    graph.nodes.get(param), Some(Node::Parameter { ty, .. }) if result_type(*ty))))
                    };
                    let public_function =
                        targets.len() == 1 && supported_public_value_signature(&targets[0]);
                    if let Some(reference) = preserve_result_from {
                        let module = matches!(targets.as_slice(), [target]
                            if matches!(graph.nodes.get(target), Some(Node::Module { .. })));
                        let byte_view_report = matches!(targets.as_slice(), [target]
                            if memberships.get(target).is_some_and(|member| member.exported)
                            && matches!(graph.nodes.get(target), Some(Node::Function { returns, .. })
                                if (matches!(returns, Type::I32 | Type::I64 | Type::Bool | Type::Size) || matches!(returns,
                                    Type::Record(_) if supports_proof_record_layout(graph, *returns)))
                                    && signature_matches(graph, *target, *returns, [Type::ByteView].into_iter())));
                        let seeded_byte_walk = matches!(targets.as_slice(), [target]
                            if memberships.get(target).is_some_and(|member| member.exported)
                                && byte_walk_state(graph, *target).is_some_and(result_type));
                        let public_byte_function = byte_view_report || seeded_byte_walk;
                        let supported = if let Some(domain) = reference.domain() {
                            (public_function || byte_view_report)
                                && matches!(targets.as_slice(), [target]
                                if field_projection(graph, *target, domain.accept)
                                    .is_some_and(|(_, ty)| ty == Type::Bool)
                                && domain.fields.iter().flatten().all(|&field|
                                    field_projection(graph, *target, field)
                                        .is_some_and(|(_, ty)| if public_function {
                                            ty.is_native_scalar()
                                        } else {
                                            matches!(ty, Type::Bool | Type::I32)
                                        })))
                        } else if let Some(field) = reference.field() {
                            matches!(targets.as_slice(), [target]
                                if field_projection(graph, *target, field).is_some_and(|(_, ty)|
                                    (public_function && ty.is_native_scalar())
                                    || (byte_view_report && ty == Type::Size)
                                    || (public_byte_function && matches!(ty, Type::I32 | Type::Bool))))
                        } else {
                            module || public_function || public_byte_function
                        };
                        if !*retained
                            || !crate::history::valid_oid(reference.commit())
                            || !supported
                        {
                            analysis.error("invalid_result_equivalence", id,
                                "retain an exact approved Git commit and one module or supported public function: scalar or record values, an ordered byte walk, or a scalar or record projection from one read-only byte view. For a field, select a member of one public function’s return record");
                        }
                    }
                    if let Some(condition) = postcondition {
                        match condition.as_ref() {
                            ApprovedPostcondition::Predicate { commit, predicate } => {
                                let public_module = matches!(targets.as_slice(), [target]
                                    if matches!(graph.nodes.get(target), Some(Node::Module { exports, .. })
                                        if !exports.is_empty() && exports.iter().all(supported_public_value_signature)));
                                if !*retained
                                    || !crate::history::valid_oid(commit)
                                    || predicate.0 == 0
                                    || !(public_function || public_module)
                                {
                                    analysis.error("invalid_postcondition", id,
                                        "retain one exact approval with a predicate and a supported public function or a nonempty module of supported public functions");
                                }
                            }
                            ApprovedPostcondition::Pinned {
                                pinned_predicate,
                                observes,
                            } => {
                                let rule = pinned_predicate.function;
                                let functions =
                                    node.requirement_targets(graph).expect("requirement node");
                                if !*retained || targets.len() != 1 || functions.is_empty() || !is_sha256(&pinned_predicate.sha256) {
                                    analysis.error("invalid_postcondition", id,
                                        "retain a pinned predicate on one public function or a module with public functions");
                                } else if let Some(message) = functions.iter().find_map(|target| {
                                    if !supported_public_value_signature(target) {
                                        return Some(format!("function {target} must have a supported public value signature"));
                                    }
                                    let Some(args) = predicate_arguments(graph, *target, observes) else {
                                        return Some(format!("select existing parameters, roles, and record fields of function {target}"));
                                    };
                                    (!signature_matches(graph, rule, Type::Bool, args.into_iter().map(|arg| arg.ty)))
                                        .then(|| format!("the pinned Boolean predicate must accept the observations of function {target} in order"))
                                }) {
                                    analysis.error("invalid_postcondition", id, message);
                                } else if predicate_pins
                                    .entry(rule)
                                    .or_insert_with(|| PredicatePin::capture(graph, rule))
                                    .as_ref()
                                    != Some(pinned_predicate)
                                {
                                    analysis.error("pinned_predicate_changed", id,
                                        "the public predicate or a referenced declaration differs from the saved fingerprint");
                                }
                            }
                            ApprovedPostcondition::Determined(result) => {
                                let unique = result.determined_by.iter().collect::<BTreeSet<_>>();
                                let valid = public_function
                                    && matches!(targets.as_slice(), [target]
                                    if matches!(graph.nodes.get(target), Some(Node::Function { params, .. })
                                        if unique.iter().all(|parameter| params.contains(parameter)))
                                        && result.field.is_none_or(|field| {
                                            field_projection(graph, *target, field)
                                                .is_some_and(|(_, ty)| ty.is_native_scalar())
                                        }));
                                if !*retained
                                    || !valid
                                    || unique.len() != result.determined_by.len()
                                {
                                    analysis.error("invalid_postcondition", id,
                                        "retain a determination over distinct parameters and an optional scalar result field of one supported public function");
                                }
                            }
                            ApprovedPostcondition::KeepsFields { keeps_fields } => {
                                let functions =
                                    node.requirement_targets(graph).expect("requirement node");
                                let single_scope = matches!(targets.as_slice(), [target]
                                    if !matches!(graph.nodes.get(target), Some(Node::Module { .. }))
                                    || matches!(keeps_fields.from, RecordFrameSource::Role { .. }));
                                if !*retained || !single_scope || functions.is_empty() {
                                    analysis.error("invalid_postcondition", id,
                                        "retain a record frame on one public function or select the input record by role for a public module");
                                } else if let Some(function) = functions.iter().find(|target| {
                                    !supported_public_value_signature(target)
                                        || record_frame_input(graph, **target, keeps_fields)
                                            .is_none()
                                }) {
                                    analysis.error("invalid_postcondition", id,
                                        format!("function {function} must receive the selected input record and return the same record with the declared exceptions"));
                                }
                            }
                        }
                    }
                }
                if *preserve_reference {
                    let valid = *retained && !targets.is_empty() && targets.iter().all(|target| {
                        memberships.get(target).is_some_and(|m| m.exported)
                            && matches!(graph.nodes.get(target), Some(Node::Function {
                                returns, params, ..
                            }) if returns.is_native_scalar() && params.iter().all(|param| matches!(graph.nodes.get(param),
                                Some(Node::Parameter { ty: Type::I32 | Type::Bool | Type::Size | Type::ByteView, .. }))))
                    });
                    if !valid {
                        analysis.error("invalid_reference_policy", id,
                            "keep a retained reference policy on public functions that support native return examples");
                    } else {
                        for target in targets {
                            if let Some(prior) = reference_policies.insert(*target, id) {
                                analysis.error("duplicate_reference_policy", id,
                                    format!("public function {target} already has reference policy {prior}"));
                            }
                        }
                    }
                }
                if let Some(allowed) = allowed_file_effects {
                    check_file_effect_policy(graph, id, targets, allowed, analysis);
                }
                if let Some(limits) = file_read_limits
                    && !valid_file_read_limits(graph, targets, limits)
                {
                    analysis.error(
                        "invalid_file_read_limit",
                        id,
                        "give one valid size per scope for the executable entry or one of its path parameters",
                    );
                }
                publication::check_requirement(graph, id, targets, node, analysis);
                if let Some(spec) = delegation {
                    check_delegation_requirement(
                        graph,
                        memberships,
                        analysis,
                        &mut delegations,
                        id,
                        targets,
                        spec,
                    );
                }
                if let Some(expected) = expected_result {
                    let compatible = matches!(targets.as_slice(), [target]
                        if inputs.iter().all(|input| input.ty() != Type::Path)
                            && example_target_matches(graph, memberships, *target, expected.ty(), inputs));
                    if !compatible
                        || !return_value_compatible(graph, expected)
                        || exit_code.is_some()
                        || files.is_some()
                    {
                        analysis.error("invalid_function_example", id,
                            "expected_result needs one public function or C export with matching inputs and a typed result, without exit_code or files");
                    }
                }
                if let Some(spec) = substitute
                    && (expected_result.is_none()
                        || targets.iter().any(|target| {
                            matches!(graph.nodes.get(target), Some(Node::CExport { .. }))
                        })
                        || spec.function == spec.replacement
                        || targets.contains(&spec.function)
                        || !memberships.get(&spec.function).is_some_and(|m| m.exported)
                        || !same_example_signature(graph, spec.function, spec.replacement))
                {
                    analysis.error("invalid_example_substitution", id,
                            "a return example may substitute one public dependency with a distinct function of the same library signature");
                }
                if *retained
                    && exit_code.is_some()
                    && !graph.entry.is_some_and(|entry| targets.contains(&entry))
                {
                    analysis.error(
                        "retained_entry_required",
                        id,
                        "a retained executable requirement must target the selected entry",
                    );
                }
                for (index, input) in inputs.iter().enumerate() {
                    if matches!(
                        input,
                        Input::Bytes(_)
                            | Input::Output { .. }
                            | Input::Size { .. }
                            | Input::F64 { .. }
                            | Input::Record { .. }
                            | Input::Sum(_)
                    ) && expected_result.is_none()
                    {
                        analysis.error(
                            "invalid_library_input",
                            id,
                            "byte, size, f64 and record inputs require a function return example",
                        );
                        break;
                    }
                    if matches!(input, Input::Bytes(bytes) if bytes.len() > BYTE_LIMIT) {
                        analysis.error(
                            "fixture_too_large",
                            id,
                            "an example byte view exceeds the fixture limit",
                        );
                        break;
                    }
                    if let Input::Output { output } = input {
                        if output
                            .expected
                            .as_ref()
                            .is_some_and(|bytes| bytes.len() != output.initial.len())
                        {
                            analysis.error(
                                "invalid_output_fixture", id,
                                format!("argument {index} needs initial and expected bytes of the same length"),
                            );
                            break;
                        }
                        if output.initial.len() > BYTE_LIMIT {
                            analysis.error(
                                "fixture_too_large",
                                id,
                                "an output fixture exceeds the byte limit",
                            );
                            break;
                        }
                    }
                    if let Input::Path(name) = input
                        && !fixture_name(name)
                    {
                        analysis.invalid_fixture(id, "inputs", Some(index), name);
                        break;
                    }
                }
                if let Some(files) = files {
                    if exit_code.is_none() {
                        analysis.error(
                            "unused_requirement_files",
                            id,
                            "file fixtures require an exit-code expectation",
                        );
                    }
                    for (field, invalid) in [
                        (
                            "files.setup",
                            files.setup.keys().find(|name| !fixture_name(name)),
                        ),
                        (
                            "files.expect",
                            files.expect.keys().find(|name| !fixture_name(name)),
                        ),
                    ] {
                        if let Some(name) = invalid {
                            analysis.invalid_fixture(id, field, None, name);
                        }
                    }
                    if files
                        .setup
                        .values()
                        .chain(files.expect.values().flatten())
                        .any(|contents| contents.len() > BYTE_LIMIT)
                    {
                        analysis.error(
                            "fixture_too_large",
                            id,
                            "file contents must fit in the byte buffer limit",
                        );
                    }
                }
                if let Some(streams) = streams {
                    if exit_code.is_none()
                        || (streams.stdin.is_none() && streams.channels().next().is_none())
                    {
                        analysis.error(
                            "invalid_stream_fixture",
                            id,
                            "specify stdin, stdout or stderr for an executable exit-code expectation",
                        );
                    }
                    if streams
                        .channels()
                        .map(|(_, expected)| expected.expected_bytes())
                        .chain(streams.stdin.as_ref().map(crate::model::FileContents::len))
                        .any(|length| length > BYTE_LIMIT)
                    {
                        analysis.error(
                            "fixture_too_large",
                            id,
                            "stream fixtures must fit in the byte buffer limit",
                        );
                    }
                }
                if statement.trim().is_empty() || targets.is_empty() {
                    analysis.error(
                        "invalid_requirement",
                        id,
                        "requirement needs text and targets",
                    );
                }
                if let Some(arguments) = arguments {
                    let error = if exit_code.is_none() || argv.is_some() || !inputs.is_empty() {
                        Some("use bound arguments with an exit code and without argv or inputs")
                    } else {
                        entry_interface
                            .ok_or("select an executable entry for bound arguments")
                            .and_then(|entry| entry.bound_argv(arguments))
                            .err()
                    };
                    if let Some(error) = error {
                        analysis.error("invalid_executable_arguments", id, error);
                    }
                } else if let Some(argv) = argv {
                    if exit_code.is_none()
                        || !inputs.is_empty()
                        || !argv.iter().all(|argument| valid_fixture_argument(argument))
                    {
                        analysis.error(
                            "invalid_executable_argv",
                            id,
                            "use argv without typed inputs and keep fixture path arguments in the working directory",
                        );
                    }
                } else if command_line && exit_code.is_some() {
                    analysis.error(
                        "executable_argv_required",
                        id,
                        "describe invocations of the declared command line with argv or bound arguments",
                    );
                } else if exit_code.is_none() && expected_result.is_none() && !inputs.is_empty() {
                    analysis.error(
                        "unused_requirement_inputs",
                        id,
                        "inputs require an expected exit code or function result",
                    );
                } else if let Some(expected) = exit_code
                    && let Some(types) = &entry_types
                    && !executable_inputs_match(types, inputs, *expected)
                {
                    analysis.error(
                        "requirement_input_mismatch",
                        id,
                        format!("expected entry inputs of types {types:?}; to test wrong argument count, expect exit code {USAGE_EXIT}"),
                    );
                }
                check_requirement_targets(graph, id, targets, analysis);
            }
            _ => {}
        }
    }
    if let Some(symbol) = crate::native::VIEW_COMPARISON_SYMBOLS
        .iter()
        .find(|symbol| symbols.contains(**symbol))
        && let Some((&comparison, _)) = graph
            .nodes
            .iter()
            .find(|(_, node)| matches!(node, Node::ViewEqual { .. } | Node::ViewCompare { .. }))
    {
        analysis.error(
            "native_runtime_symbol_conflict",
            comparison,
            format!("byte view comparisons can use the native {symbol} symbol"),
        );
    }
    if let Some((operation, symbol)) = graph.nodes.iter().find_map(|(&id, node)| {
        crate::native::byte_memory_symbols(node)
            .iter()
            .find(|&&symbol| symbols.contains(symbol))
            .map(|symbol| (id, symbol))
    }) {
        analysis.error(
            "native_runtime_symbol_conflict",
            operation,
            format!("this byte operation can use the native {symbol} symbol"),
        );
    }
    let before_traversal = analysis.diagnostics.len();
    while let Some((id, depth)) = pending.pop() {
        if !seen.insert(id) {
            analysis.error(
                "shared_or_cyclic_child",
                id,
                "containment must have one parent and be acyclic",
            );
            continue;
        }
        if depth > MAX_DEPTH {
            analysis.error(
                "containment_too_deep",
                id,
                format!("maximum containment depth is {MAX_DEPTH}"),
            );
            continue;
        }
        let parent = &graph.nodes[&id];
        parent.children(|child, role| match graph.nodes.get(&child) {
            Some(Node::BufferView { .. }) if role == Role::Expression && !immediate_view(parent, child) => {
                analysis.error("escaping_buffer_view", child,
                    "use a local buffer view directly as a call argument or the input of a checked view operation");
            }
            Some(Node::Parameter { ty: Type::ArrayView(_), .. })
                if role == Role::Parameter && !matches!(parent, Node::Function { .. }) =>
            {
                analysis.error("escaping_array_view", child, "use a read-only array view as a function parameter");
            }
            Some(Node::ArrayBorrow { .. })
                if role == Role::Expression && !matches!(parent, Node::Call { .. }) =>
            {
                analysis.error("escaping_array_view", child, "borrow a local array directly as a call argument");
            }
            Some(Node::Parameter { ty: Type::ArtifactOutput, .. })
                if role == Role::Parameter && !matches!(parent, Node::Function { .. }) =>
            {
                analysis.error("escaping_artifact_output", child, "use an artifact output only as a function parameter");
            }
            Some(Node::ArtifactBorrow { writable: true, .. })
                if role == Role::Expression && !matches!(parent, Node::Call { .. }) =>
            {
                analysis.error("escaping_artifact_output", child, "lend an artifact writer directly to a call");
            }
            Some(Node::ArtifactBorrow { writable: false, .. }) if role == Role::Expression && !(
                matches!(parent, Node::Call { .. })
                || matches!(parent, Node::WithFileInput { artifact: Some(source), .. }
                    | Node::AppendArtifactRange { source, .. } if *source == child)
            ) => {
                analysis.error("escaping_artifact_view", child, "lend a sealed artifact to a call or a checked file operation");
            }
            Some(Node::FileBorrow { .. }) if role == Role::Expression && !(
                matches!(parent, Node::Call { .. })
                || matches!(parent, Node::WithFileInput { view: Some(source), .. } if *source == child)
            ) => {
                analysis.error("escaping_file_view", child, "lend an open file directly to a call or a read scope");
            }
            Some(node) if node.role() == role => pending.push((child, depth + 1)),
            Some(_) => analysis.error(
                "wrong_child_kind",
                id,
                format!("child {child} must be {role:?}"),
            ),
            None => analysis.error("missing_child", id, format!("child {child} does not exist")),
        });
    }
    // Reachability is meaningful only after containment edges pass validation.
    if analysis.diagnostics.len() == before_traversal {
        for &id in graph.nodes.keys().filter(|id| !seen.contains(id)) {
            analysis.error("detached_node", id, "node is not contained by a function");
        }
    }
    analysis.entry_types = entry_types;
}

fn immediate_view(parent: &Node, child: Id) -> bool {
    match *parent {
        Node::Call { .. } | Node::UnsafeCCall { .. } => true,
        Node::WithCResource { ref args, .. } => args.contains(&child),
        Node::ByteBuffer {
            expected_contents,
            ref relative,
            ..
        } => {
            expected_contents == Some(child)
                || relative
                    .as_ref()
                    .is_some_and(|relative| relative.name == child)
        }
        Node::WithFileInput {
            relative: Some(ref relative),
            ..
        } => relative.name == child,
        Node::AppendView { view, .. }
        | Node::AppendArtifact { view, .. }
        | Node::ViewLen { view }
        | Node::ViewSlice { view, .. }
        | Node::ViewByte { view, .. }
        | Node::ViewU32Le { view, .. }
        | Node::ViewWord { view, .. }
        | Node::ViewFind { view, .. }
        | Node::ViewFindWhere { view, .. }
        | Node::ViewTrimWhere { view, .. }
        | Node::FoldView { view, .. }
        | Node::ViewWriteByte { view, .. } => view == child,
        Node::ViewEqual { left, right, .. } | Node::ViewCompare { left, right } => {
            left == child || right == child
        }
        Node::ViewCopy { source, output, .. } => source == child || output == child,
        Node::ReadBinaryRecord { source, .. } => source == child,
        Node::PatchBinaryRecord { output, .. } | Node::EncodeBinaryRecord { output, .. } => {
            output == child
        }
        _ => false,
    }
}

fn check_display_name(analysis: &mut Analysis, id: Id, name: &str) {
    if name.trim().is_empty() {
        analysis.error("empty_name", id, "provide a nonempty display name");
    }
}

fn module_exports(id: Id, name: &str, functions: &[Id], exports: &[Id], analysis: &mut Analysis) {
    check_display_name(analysis, id, name);
    let members: BTreeSet<_> = functions.iter().collect();
    let mut unique = BTreeSet::new();
    for function in exports {
        if !unique.insert(function) {
            analysis.error(
                "duplicate_module_export",
                id,
                format!("duplicate export {function}"),
            );
        } else if !members.contains(function) {
            analysis.error(
                "invalid_module_export",
                id,
                format!("export {function} is not a member of module {id}"),
            );
        }
    }
}

#[derive(Clone, Copy)]
enum Binding {
    Scalar { ty: Type, mutable: bool },
    Array { ty: Type },
    Bytes,
    SealedBytes,
    FileInput,
    ArtifactWriter,
    ArtifactReader,
    DirectoryInput,
    LineIndex(LineIndexKind),
}

#[derive(PartialEq, Eq)]
enum OwnedValueUse {
    Return,
    Scope,
}

#[derive(Clone)]
struct Scope {
    module: Option<Id>,
    bindings: BTreeMap<Id, Binding>,
    locals: Vec<Id>,
    resources: BTreeMap<Id, Id>,
    index_build: Option<Id>,
}

impl Scope {
    fn new(module: Option<Id>) -> Self {
        Self {
            module,
            bindings: BTreeMap::new(),
            locals: Vec::new(),
            resources: BTreeMap::new(),
            index_build: None,
        }
    }
}

fn valid_rejection_binding(scope: &Scope, status: Option<Id>, observed: Id, state: Type) -> bool {
    status != Some(observed)
        && matches!(scope.bindings.get(&observed), Some(Binding::Scalar { ty, mutable: true }) if *ty == state)
}

fn json_scalar(ty: Type) -> bool {
    matches!(
        ty,
        Type::I32 | Type::I64 | Type::Size | Type::Bool | Type::Choice(_)
    )
}

struct Checker<'a> {
    graph: &'a Graph,
    analysis: Analysis,
    functions: Option<FunctionCandidates>,
    memberships: Arc<BTreeMap<Id, Membership>>,
    layouts: value_layout::OwnedLayouts,
    inline_array_elements: usize,
    inline_array_bytes: usize,
}

#[derive(Default)]
struct FunctionCandidates {
    by_type: BTreeMap<Type, Vec<Id>>,
}

impl FunctionCandidates {
    fn collect(graph: &Graph) -> Self {
        let mut candidates = Self::default();
        for (&id, node) in &graph.nodes {
            if let Node::Function { returns, .. } = node {
                candidates.by_type.entry(*returns).or_default().push(id);
            }
        }
        candidates
    }

    fn returning(&self, ty: Type) -> &[Id] {
        self.by_type.get(&ty).map_or(&[], Vec::as_slice)
    }
}

impl Checker<'_> {
    fn program(&mut self) {
        for (&id, node) in &self.graph.nodes {
            if let Node::Function {
                name,
                params,
                body,
                returns,
                result,
                borrows_from,
            } = node
            {
                self.inline_array_elements = 0;
                self.inline_array_bytes = 0;
                self.name(id, name);
                self.check_result_borrow(id, params, *returns, *result, *borrows_from);
                let mut scope = Scope::new(self.memberships.get(&id).map(|member| member.module));
                for &param in params {
                    let Node::Parameter { name, ty, .. } = &self.graph.nodes[&param] else {
                        unreachable!("containment was validated")
                    };
                    self.name(param, name);
                    if *ty == Type::OwnedBytes {
                        self.analysis.error("owned_bytes_parameter", param,
                            "pass a read-only byte view to a function or acquire an owned result in with_bytes");
                    }
                    if *ty == Type::OwnedArtifact {
                        self.analysis.error("owned_artifact_parameter", param,
                            "pass a read-only artifact view or receive ownership from a function result");
                    }
                    let binding = match *ty {
                        Type::LineIndexView(kind) => Binding::LineIndex(kind),
                        Type::ArtifactOutput => Binding::ArtifactWriter,
                        _ => Binding::Scalar {
                            ty: *ty,
                            mutable: false,
                        },
                    };
                    scope.bindings.insert(param, binding);
                }
                self.block(*body, &mut scope);
                self.expect(*result, *returns, &scope);
            }
        }
    }

    fn name(&mut self, id: Id, name: &str) {
        check_display_name(&mut self.analysis, id, name);
    }

    fn check_result_borrow(
        &mut self,
        function: Id,
        params: &[Id],
        ty: Type,
        result: Id,
        source: Option<Id>,
    ) {
        match (ty, source) {
            (Type::ArtifactView, _) => self.analysis.error(
                "escaping_artifact_view", function, "use an artifact view without returning it",
            ),
            (Type::LineIndexView(_), _) => self.analysis.error(
                "escaping_line_index",
                function,
                "pass a read-only line index to a function without returning it",
            ),
            (Type::ByteView | Type::BorrowedRecord(_), Some(source))
                if params.contains(&source)
                    && matches!(self.graph.nodes.get(&source),
                        Some(Node::Parameter { ty, .. }) if ty.is_read_only_borrow()) =>
            {
                if let (Type::BorrowedRecord(_), Node::RecordValue { fields, .. }) =
                    (ty, &self.graph.nodes[&result])
                {
                    for field in fields {
                        if matches!(self.graph.nodes.get(&field.field),
                            Some(Node::RecordField { ty, .. }) if ty.is_read_only_borrow())
                        {
                            self.check_view_source(field.value, source);
                        }
                    }
                } else {
                    self.check_view_source(result, source);
                }
            }
            (Type::ByteView | Type::ByteOutput | Type::BorrowedRecord(_), None) => {
                self.analysis.error("escaping_byte_view", function,
                    "return a read-only borrowed value only with a declared input lifetime");
            }
            (_, Some(_)) => self.analysis.error("invalid_borrowed_return", function,
                "borrows_from needs a read-only borrowed return and a borrowed parameter of this function"),
            _ => {}
        }
    }

    fn check_view_source(&mut self, value: Id, source: Id) {
        if !self.view_derives_from(value, source) {
            self.analysis.error(
                "borrowed_return_origin",
                value,
                "return a read-only view derived from the declared input parameter",
            );
        }
    }

    fn view_derives_from(&self, view: Id, source: Id) -> bool {
        let mut values = vec![view];
        let mut visited = BTreeSet::new();
        while let Some(value) = values.pop() {
            for origin in self.view_origins(value) {
                let Some(origin) = origin else {
                    return false;
                };
                let binding = match self.graph.nodes[&origin] {
                    Node::Read { binding } if binding == source => continue,
                    Node::Read { binding } => binding,
                    Node::Hole { .. } => continue,
                    _ => return false,
                };
                if !visited.insert(binding) {
                    continue;
                }
                let value = match self.graph.nodes.get(&binding) {
                    Some(Node::Let {
                        ty: Type::ByteView | Type::BorrowedRecord(_),
                        value,
                        ..
                    }) => Some(*value),
                    Some(Node::Parameter {
                        ty: Type::BorrowedRecord(_),
                        ..
                    }) => self.graph.incoming().to(binding).iter().find_map(|edge| {
                        let Node::FoldFile {
                            line: Some(line), ..
                        } = self.graph.nodes.get(&edge.source)?
                        else {
                            return None;
                        };
                        let projection = line.projection.as_ref()?;
                        (projection.binding == binding).then_some(projection.value)
                    }),
                    _ => None,
                };
                let Some(value) = value else {
                    return false;
                };
                // Scope checking proves that every reachable read follows initialization.
                // All values that could reach a read of this local must use the same origin.
                values.push(value);
                for use_edge in self.graph.incoming().to(binding) {
                    if let Node::Set {
                        binding: written,
                        value,
                    } = &self.graph.nodes[&use_edge.source]
                        && *written == binding
                    {
                        values.push(*value);
                    }
                }
            }
        }
        true
    }

    fn view_origins(&self, view: Id) -> impl Iterator<Item = Option<Id>> + '_ {
        let mut pending = vec![view];
        std::iter::from_fn(move || {
            while let Some(view) = pending.pop() {
                match self.graph.nodes.get(&view) {
                    Some(
                        Node::ViewSlice { view: source, .. }
                        | Node::ViewTrimWhere { view: source, .. },
                    ) => {
                        pending.push(*source);
                    }
                    Some(Node::RecordGet { value, field })
                        if matches!(self.graph.nodes.get(field),
                            Some(Node::RecordField { ty, .. }) if ty.is_read_only_borrow()) =>
                    {
                        pending.push(*value);
                    }
                    Some(Node::Call { function, args }) => {
                        let source =
                            self.graph
                                .result_borrow_parameter(*function)
                                .and_then(|parameter| {
                                    self.graph
                                        .invocation(*function, args)?
                                        .arguments
                                        .get(parameter)
                                        .copied()
                                });
                        let Some(source) = source else {
                            return Some(None);
                        };
                        pending.push(source);
                    }
                    Some(Node::IfValue {
                        when_true,
                        when_false,
                        returns,
                        ..
                    }) if returns.is_read_only_borrow() => {
                        pending.extend([*when_false, *when_true]);
                    }
                    Some(Node::Read { .. } | Node::BufferView { .. } | Node::Hole { .. }) => {
                        return Some(Some(view));
                    }
                    _ => return Some(None),
                }
            }
            None
        })
    }

    fn stored_value(&mut self, id: Id, ty: Type, scope: &Scope) {
        self.expect(id, ty, scope);
        if !ty.is_borrowed_bytes() && !matches!(ty, Type::BorrowedRecord(_)) {
            return;
        }
        let escaping = self
            .view_origins(id)
            .flatten()
            .find(|origin| matches!(self.graph.nodes[origin], Node::BufferView { .. }));
        if let Some(origin) = escaping {
            self.analysis.error(
                "escaping_buffer_view",
                origin,
                "a local buffer view, including its subviews, must be consumed before storing a value",
            );
        }
    }

    fn block(&mut self, id: Id, scope: &mut Scope) {
        let Node::Block { statements } = &self.graph.nodes[&id] else {
            unreachable!("containment was validated")
        };
        for &statement in statements {
            match &self.graph.nodes[&statement] {
                Node::Let { name, ty, value } => {
                    self.name(statement, name);
                    if matches!(ty, Type::LineIndexView(_)) {
                        self.analysis.error(
                            "stored_line_index",
                            statement,
                            "pass a line index directly as a read-only function argument",
                        );
                    }
                    if *ty == Type::OwnedArtifact {
                        self.analysis.error("stored_owned_artifact", statement,
                            "use the owned artifact directly as a returned result or in with_artifact_value");
                    }
                    self.stored_value(*value, *ty, scope);
                    scope.bindings.insert(
                        statement,
                        Binding::Scalar {
                            ty: *ty,
                            mutable: !matches!(ty, Type::BorrowedRecord(_)),
                        },
                    );
                    scope.locals.push(statement);
                }
                Node::Discard { value } => {
                    self.expression(*value, scope);
                }
                Node::Set { binding, value } => match scope.bindings.get(binding) {
                    Some(Binding::Scalar { ty, mutable }) => {
                        if !mutable {
                            self.analysis.error(
                                "immutable_binding",
                                statement,
                                format!("binding {binding} is read-only"),
                            );
                        }
                        self.stored_value(*value, *ty, scope);
                    }
                    Some(_) => {
                        self.analysis.error(
                            "expected_scalar_binding",
                            statement,
                            format!("binding {binding} is not a scalar"),
                        );
                        self.expression(*value, scope);
                    }
                    None => {
                        self.out_of_scope(statement, *binding);
                        self.expression(*value, scope);
                    }
                },
                Node::Array {
                    name,
                    ty,
                    elements,
                    repeat,
                    inline,
                } => {
                    self.name(statement, name);
                    let element_size = self.layouts.array_element_bytes(*ty);
                    if element_size.is_none() {
                        self.analysis.error(
                            "invalid_array_type",
                            statement,
                            "use a copyable owned scalar, record or sum",
                        );
                    }
                    if let Some(ArrayRepeat::Bounded { length, .. }) = repeat {
                        self.expect(*length, Type::I32, scope);
                    }
                    if repeat.is_some() && elements.len() != 1 {
                        self.analysis.error(
                            "invalid_repeat_initializer",
                            statement,
                            "a repeated array needs exactly one initializer expression",
                        );
                    }
                    let capacity =
                        repeat.map_or(elements.len(), |repeat| repeat.capacity() as usize);
                    if i32::try_from(capacity).is_err() {
                        self.analysis.error(
                            "array_too_long",
                            statement,
                            "array length must fit in i32",
                        );
                    }
                    if *inline {
                        self.inline_array_elements =
                            self.inline_array_elements.saturating_add(capacity.max(1));
                        if self.inline_array_elements > MAX_INLINE_ARRAY_ELEMENTS {
                            self.analysis.error(
                                "inline_array_limit",
                                statement,
                                "keep the total inline array capacity within 1024 elements per function",
                            );
                        }
                    }
                    if let Some(bytes) = element_size.filter(|_| *inline) {
                        let capacity = capacity.max(1).saturating_mul(bytes);
                        self.inline_array_bytes = self.inline_array_bytes.saturating_add(capacity);
                        if self.inline_array_bytes > MAX_INLINE_ARRAY_BYTES {
                            self.analysis.error(
                                "inline_array_bytes_limit",
                                statement,
                                "keep the total inline array capacity within 64 KiB per function",
                            );
                        }
                    }
                    for &element in elements {
                        self.expect(element, *ty, scope);
                    }
                    scope.bindings.insert(statement, Binding::Array { ty: *ty });
                    scope.locals.push(statement);
                }
                Node::StoreElement {
                    array,
                    index,
                    value,
                    status,
                } => {
                    if let Some(binding) = status
                        && !matches!(
                            scope.bindings.get(binding),
                            Some(Binding::Scalar {
                                ty: Type::Bool,
                                mutable: true
                            })
                        )
                    {
                        self.analysis.error(
                            "invalid_element_status",
                            statement,
                            "an array write status needs a mutable bool binding",
                        );
                    }
                    self.expect(*index, Type::I32, scope);
                    if let Some(ty) = self.array_element_type(statement, *array, scope, false) {
                        self.expect(*value, ty, scope);
                    } else {
                        self.expression(*value, scope);
                    }
                }
                Node::ByteBuffer {
                    name,
                    source,
                    expected_contents,
                    range,
                    relative,
                } => {
                    self.name(statement, name);
                    let input_count = [source.is_some(), range.is_some(), relative.is_some()]
                        .into_iter()
                        .filter(|&present| present)
                        .count();
                    if input_count > 1 {
                        self.analysis.error(
                            "conflicting_file_inputs",
                            statement,
                            "choose a whole file, a range, or a file relative to an opened directory",
                        );
                    }
                    if let Some(source) = source {
                        self.expect(*source, Type::Path, scope);
                    }
                    if let Some(expected) = expected_contents {
                        if source.is_none() {
                            self.analysis.error(
                                "invalid_expected_file_contents",
                                statement,
                                "expected_contents needs a whole-file source",
                            );
                        }
                        self.expect(*expected, Type::ByteView, scope);
                    }
                    if let Some(range) = range {
                        self.check_file_range(statement, range, scope);
                    }
                    if let Some(relative) = relative {
                        self.check_relative_source(statement, relative, scope);
                    }
                    scope.bindings.insert(statement, Binding::Bytes);
                    scope.locals.push(statement);
                }
                Node::AppendByte { buffer, value } | Node::AppendI32 { buffer, value } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    self.expect(*value, Type::I32, scope);
                }
                Node::AppendChoiceJson {
                    buffer,
                    value,
                    choice,
                } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    if self.graph.choice_variants(*choice).is_none() {
                        self.analysis.error(
                            "invalid_choice_type",
                            statement,
                            "select a choice declaration",
                        );
                    }
                    self.expect(*value, Type::Choice(*choice), scope);
                }
                Node::AppendJsonLine {
                    buffer,
                    fields,
                    record,
                } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    if fields.is_some() == record.is_some() {
                        self.analysis.error(
                            "invalid_json_object",
                            statement,
                            "choose an explicit field list or one public record",
                        );
                    }
                    if let Some(record) = record {
                        self.check_json_record(*record, scope);
                    }
                    let mut names = BTreeSet::new();
                    for field in fields.iter().flatten() {
                        if field.name.len() > BYTE_LIMIT || !names.insert(&field.name) {
                            self.analysis.error(
                                "invalid_json_field",
                                statement,
                                "use distinct JSON names within the byte limit",
                            );
                        }
                        if let Some(condition) = field.when {
                            if field.value.is_none() {
                                self.analysis.error(
                                    "invalid_json_field",
                                    statement,
                                    "specify a value for a conditional JSON field",
                                );
                            }
                            self.expect(condition, Type::Bool, scope);
                        }
                        if let Some(value) = field.value
                            && let Some(ty) = self.expression(value, scope)
                        {
                            if json_scalar(ty) {
                                self.analysis.json_types.insert(value, ty);
                            } else {
                                self.analysis.error(
                                    "unsupported_json_value",
                                    value,
                                    "serialize an i32, size, boolean or declared choice value",
                                );
                            }
                        }
                    }
                }
                Node::AppendText { buffer, text } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    if text.len() > BYTE_LIMIT {
                        self.analysis.error(
                            "text_too_long",
                            statement,
                            format!("use a text literal of at most {BYTE_LIMIT} UTF-8 bytes"),
                        );
                    }
                }
                Node::AppendView { buffer, view } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    self.expect(*view, Type::ByteView, scope);
                }
                Node::AppendArtifact { artifact, view } => {
                    self.expect_artifact_writer(statement, *artifact, scope);
                    self.expect(*view, Type::ByteView, scope);
                }
                Node::AppendArtifactRange {
                    artifact,
                    source,
                    offset,
                    length,
                } => {
                    self.expect_artifact_writer(statement, *artifact, scope);
                    self.expect(*source, Type::ArtifactView, scope);
                    self.expect(*offset, Type::Size, scope);
                    self.expect(*length, Type::Size, scope);
                }
                Node::SubmitArtifact { artifact } => {
                    if !matches!(scope.bindings.get(artifact), Some(Binding::ArtifactReader)) {
                        self.analysis.error(
                            "invalid_artifact_submission",
                            statement,
                            "submit a private artifact from its successful read block",
                        );
                    }
                }
                Node::AppendSize { buffer, value } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    self.expect(*value, Type::Size, scope);
                }
                Node::AppendRepeatedByte {
                    buffer,
                    value,
                    count,
                } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    self.expect(*value, Type::I32, scope);
                    self.expect(*count, Type::I32, scope);
                }
                Node::TruncateBytes { buffer, length } => {
                    self.expect_mutable_buffer(statement, *buffer, scope);
                    self.expect(*length, Type::Size, scope);
                }
                Node::WriteStream { buffer, .. } => {
                    self.expect_buffer(statement, *buffer, scope);
                }
                Node::SaveBytes {
                    buffer,
                    path,
                    protect_inputs,
                    ..
                } => {
                    self.expect_buffer(statement, *buffer, scope);
                    self.expect(*path, Type::Path, scope);
                    if protect_inputs.len() > MAX_PROTECTED_INPUTS {
                        self.analysis.error(
                            "protected_input_limit",
                            statement,
                            format!(
                                "one save can protect at most {MAX_PROTECTED_INPUTS} input paths"
                            ),
                        );
                    }
                    for input in protect_inputs {
                        self.expect(*input, Type::Path, scope);
                    }
                }
                Node::If {
                    condition,
                    then_block,
                    else_block,
                } => {
                    self.expect(*condition, Type::Bool, scope);
                    self.nested_block(*then_block, scope);
                    self.nested_block(*else_block, scope);
                }
                Node::While { condition, body } => {
                    self.expect(*condition, Type::Bool, scope);
                    self.nested_block(*body, scope);
                }
                Node::ForRange {
                    index,
                    start,
                    end,
                    body,
                    next,
                } => {
                    self.expect(*start, Type::Size, scope);
                    self.expect(*end, Type::Size, scope);
                    let Node::Parameter { name, ty, .. } = &self.graph.nodes[index] else {
                        unreachable!("the range index has the parameter role");
                    };
                    self.name(*index, name);
                    if *ty != Type::Size {
                        self.analysis.error(
                            "invalid_range_index",
                            *index,
                            "the range index needs type size",
                        );
                    }
                    scope.bindings.insert(
                        *index,
                        Binding::Scalar {
                            ty: Type::Size,
                            mutable: false,
                        },
                    );
                    self.nested_block(*body, scope);
                    if let Some(next) = next {
                        self.expect(*next, Type::Size, scope);
                    }
                    scope.bindings.remove(index);
                }
                Node::WithBytes { value, body } => {
                    self.expect(*value, Type::OwnedBytes, scope);
                    scope.bindings.insert(statement, Binding::SealedBytes);
                    self.nested_block(*body, scope);
                    scope.bindings.remove(&statement);
                }
                Node::WithFileBytes {
                    path,
                    body,
                    on_missing,
                    on_unavailable,
                    on_limit,
                } => {
                    self.expect(*path, Type::Path, scope);
                    scope.bindings.insert(statement, Binding::SealedBytes);
                    self.nested_block(*body, scope);
                    scope.bindings.remove(&statement);
                    self.nested_block(*on_missing, scope);
                    self.nested_block(*on_unavailable, scope);
                    if let Some(on_limit) = on_limit {
                        self.nested_block(*on_limit, scope);
                    }
                }
                Node::WithFileInput {
                    path,
                    artifact,
                    view,
                    section,
                    relative,
                    extent,
                    body,
                } => {
                    match (path, artifact, view, section, relative) {
                        (Some(path), None, None, None, None) => {
                            self.expect(*path, Type::Path, scope)
                        }
                        (None, None, None, None, Some(relative)) => {
                            self.check_relative_source(statement, relative, scope);
                        }
                        (None, Some(artifact), None, None, None) => {
                            self.expect(*artifact, Type::ArtifactView, scope)
                        }
                        (None, None, Some(view), None, None) => {
                            self.expect(*view, Type::FileView, scope)
                        }
                        (None, None, None, Some(section), None) => {
                            self.check_file_range(statement, &section.range, scope);
                            if !matches!(
                                scope.bindings.get(&section.status),
                                Some(Binding::Scalar {
                                    ty: Type::I32,
                                    mutable: true
                                })
                            ) {
                                self.analysis.error(
                                    "invalid_file_section_status",
                                    statement,
                                    "store the section status in an in-scope mutable i32",
                                );
                            }
                        }
                        _ => self.analysis.error(
                            "conflicting_file_inputs",
                            statement,
                            "choose one named input, borrowed view, or file section",
                        ),
                    }
                    let Node::Parameter { name, ty, .. } = &self.graph.nodes[extent] else {
                        unreachable!("the input extent has the parameter role");
                    };
                    self.name(*extent, name);
                    if *ty != Type::Size {
                        self.analysis.error(
                            "invalid_file_extent",
                            *extent,
                            "the file extent needs type size",
                        );
                    }
                    scope.bindings.insert(statement, Binding::FileInput);
                    scope.bindings.insert(
                        *extent,
                        Binding::Scalar {
                            ty: Type::Size,
                            mutable: false,
                        },
                    );
                    self.nested_block(*body, scope);
                    scope.bindings.remove(extent);
                    scope.bindings.remove(&statement);
                }
                Node::WithArtifact {
                    max_bytes,
                    build,
                    extent,
                    body,
                    status,
                    on_failure,
                } => {
                    self.check_artifact_limit(statement, *max_bytes);
                    scope.bindings.insert(statement, Binding::ArtifactWriter);
                    self.nested_block(*build, scope);
                    self.check_artifact_read(statement, *extent, *body, scope);
                    self.check_artifact_failure(*status, *on_failure, scope);
                }
                Node::WithArtifactValue {
                    value,
                    extent,
                    body,
                    failure,
                } => {
                    if failure.is_some() {
                        let outcome = match self.expression(*value, scope) {
                            Some(Type::Sum(sum)) => self.graph.artifact_outcome(sum),
                            _ => None,
                        };
                        if let Some(outcome) = outcome {
                            self.analysis.artifact_outcomes.insert(statement, outcome);
                        } else {
                            self.analysis.error(
                                "invalid_artifact_outcome",
                                statement,
                                "receive a sum with an owned artifact and i32 failure code",
                            );
                        }
                    } else {
                        self.expect(*value, Type::OwnedArtifact, scope);
                    }
                    self.check_artifact_read(statement, *extent, *body, scope);
                    if let Some(failure) = failure {
                        self.check_artifact_failure(failure.status, failure.body, scope);
                    }
                }
                Node::WithDirectoryInput {
                    path,
                    max_read_bytes,
                    body,
                    on_unavailable,
                    close_status,
                } => {
                    self.expect(*path, Type::Path, scope);
                    if let Some(limit) = max_read_bytes {
                        self.expect(*limit, Type::Size, scope);
                    }
                    if let Some(status) = close_status
                        && !matches!(
                            scope.bindings.get(status),
                            Some(Binding::Scalar {
                                ty: Type::I32,
                                mutable: true
                            })
                        )
                    {
                        self.analysis.error(
                            "invalid_directory_close_status",
                            statement,
                            "the directory close result needs an in-scope mutable i32 status",
                        );
                    }
                    scope.bindings.insert(statement, Binding::DirectoryInput);
                    self.nested_block(*body, scope);
                    scope.bindings.remove(&statement);
                    self.nested_block(*on_unavailable, scope);
                }
                Node::WithLineIndex {
                    binding,
                    build,
                    body,
                    on_failure,
                } => {
                    let builder = match &self.graph.nodes[build] {
                        Node::FoldFile {
                            line: Some(line),
                            status: Some(_),
                            output: None,
                            until: None,
                            ..
                        } => line.collect_index.as_ref(),
                        _ => None,
                    };
                    if builder.is_none() {
                        self.analysis.error(
                            "invalid_line_index_build",
                            *build,
                            "build a scoped index with a line fold and a mutable status, without file output or early success",
                        );
                    }
                    let kind = if builder.is_some_and(|collection| collection.payload.is_some()) {
                        LineIndexKind::Bytes
                    } else {
                        LineIndexKind::Flag
                    };
                    let previous_build = scope.index_build.replace(*build);
                    self.expression(*build, scope);
                    scope.index_build = previous_build;
                    self.bind_line_index(*binding, kind, scope);
                    self.nested_block(*body, scope);
                    scope.bindings.remove(binding);
                    self.nested_block(*on_failure, scope);
                }
                Node::WithCResource {
                    resource,
                    acquire_scope,
                    args,
                    body,
                    on_unavailable,
                    release_result,
                    on_release_retained,
                } => {
                    match self.graph.nodes.get(resource) {
                        Some(Node::CResource {
                            acquire_params,
                            acquire_borrow,
                            release_returns,
                            require_release_result,
                            release_retry,
                            ..
                        }) => {
                            self.c_arguments(statement, args, acquire_params, scope);
                            self.c_resource_scope(
                                statement,
                                *acquire_borrow,
                                *acquire_scope,
                                scope,
                            );
                            self.c_release_result(
                                statement,
                                *release_result,
                                *release_returns,
                                *require_release_result,
                                scope,
                            );
                            if on_release_retained.is_some() && release_retry.is_none() {
                                self.analysis.error("invalid_c_release_retry", statement,
                                    "declare the resource's retained release result and fallback before providing a recovery block");
                            }
                        }
                        _ => self.analysis.error(
                            "invalid_c_resource",
                            statement,
                            "select a C resource declaration",
                        ),
                    }
                    scope.resources.insert(statement, *resource);
                    self.nested_block(*body, scope);
                    if let Some(block) = on_release_retained {
                        self.nested_block(*block, scope);
                    }
                    scope.resources.remove(&statement);
                    self.nested_block(*on_unavailable, scope);
                }
                _ => unreachable!("containment was validated"),
            }
        }
    }

    fn c_release_result(
        &mut self,
        at: Id,
        binding: Option<Id>,
        result: Option<CAbiType>,
        required: bool,
        scope: &Scope,
    ) {
        if let Some(binding) = binding {
            if !matches!(scope.bindings.get(&binding), Some(Binding::Scalar { ty, mutable: true })
                if result.is_some_and(|result| result.graph_type() == *ty))
            {
                self.analysis.error(
                    "invalid_c_release_result", at,
                    format!("binding {binding} must be an in-scope mutable local matching the scalar release result"),
                );
            }
        } else if required {
            self.analysis.error(
                "missing_c_release_result",
                at,
                "capture the required release result in a mutable local",
            );
        }
    }

    fn nested_block(&mut self, id: Id, scope: &mut Scope) {
        let outer = scope.locals.len();
        self.block(id, scope);
        for local in scope.locals.drain(outer..) {
            scope.bindings.remove(&local);
        }
    }

    fn out_of_scope(&mut self, at: Id, binding: Id) {
        self.analysis.error(
            "binding_out_of_scope",
            at,
            format!("binding {binding} is not in scope"),
        );
    }

    fn array_element_type(
        &mut self,
        at: Id,
        array: Id,
        scope: &Scope,
        allow_view: bool,
    ) -> Option<Type> {
        match scope.bindings.get(&array) {
            Some(Binding::Array { ty }) => Some(*ty),
            Some(Binding::Scalar {
                ty: Type::ArrayView(view),
                ..
            }) if allow_view => self.graph.array_view_element(*view),
            Some(Binding::Scalar {
                ty: Type::ArrayView(_),
                ..
            }) => {
                self.analysis.error(
                    "read_only_array_view",
                    at,
                    "use a local array for mutation or borrowing",
                );
                None
            }
            Some(_) => {
                self.analysis.error(
                    "expected_array_binding",
                    at,
                    format!("binding {array} is not an array"),
                );
                None
            }
            None => {
                self.out_of_scope(at, array);
                None
            }
        }
    }

    fn check_relative_source(
        &mut self,
        statement: Id,
        source: &crate::model::RelativeFileRead,
        scope: &Scope,
    ) {
        if !matches!(
            scope.bindings.get(&source.directory),
            Some(Binding::DirectoryInput)
        ) {
            self.out_of_scope(statement, source.directory);
        }
        self.expect(source.name, Type::ByteView, scope);
        self.expect(source.length, Type::Size, scope);
        if !matches!(
            scope.bindings.get(&source.status),
            Some(Binding::Scalar {
                ty: Type::I32,
                mutable: true
            })
        ) {
            self.analysis.error(
                "invalid_relative_read_status",
                statement,
                "a relative file read needs an in-scope mutable i32 status",
            );
        }
    }

    fn expect_buffer(&mut self, at: Id, buffer: Id, scope: &Scope) -> Option<Type> {
        match scope.bindings.get(&buffer) {
            Some(Binding::Bytes | Binding::SealedBytes) => Some(Type::I32),
            Some(_) => {
                self.analysis.error(
                    "expected_byte_buffer",
                    at,
                    format!("binding {buffer} is not a byte buffer"),
                );
                None
            }
            None => {
                self.out_of_scope(at, buffer);
                None
            }
        }
    }

    fn check_artifact_limit(&mut self, id: Id, max_bytes: u64) {
        if max_bytes > i64::MAX as u64 {
            self.analysis.error(
                "invalid_artifact_limit",
                id,
                "use a maximum size that fits in a signed file offset",
            );
        }
    }

    fn check_artifact_read(&mut self, id: Id, extent: Id, body: Id, scope: &mut Scope) {
        scope.bindings.insert(id, Binding::ArtifactReader);
        self.check_read_parameter(extent, Type::Size, "invalid_artifact_extent", scope);
        self.nested_block(body, scope);
        scope.bindings.remove(&extent);
        scope.bindings.remove(&id);
    }

    fn check_artifact_failure(&mut self, status: Id, body: Id, scope: &mut Scope) {
        self.check_read_parameter(status, Type::I32, "invalid_artifact_status", scope);
        self.nested_block(body, scope);
        scope.bindings.remove(&status);
    }

    fn expect_artifact_writer(&mut self, at: Id, artifact: Id, scope: &Scope) -> bool {
        if matches!(scope.bindings.get(&artifact), Some(Binding::ArtifactWriter)) {
            return true;
        }
        self.analysis.error(
            "invalid_artifact_writer",
            at,
            "use an artifact in its build block or a borrowed artifact output",
        );
        false
    }

    fn check_file_range(&mut self, at: Id, range: &FileInputRange, scope: &Scope) {
        self.expect_file_reader(at, range.input, scope);
        self.expect(range.offset, Type::Size, scope);
        self.expect(range.length, Type::Size, scope);
    }

    fn expect_file_reader(&mut self, at: Id, input: Id, scope: &Scope) -> bool {
        if matches!(
            scope.bindings.get(&input),
            Some(Binding::FileInput | Binding::ArtifactReader)
        ) {
            return true;
        }
        self.out_of_scope(at, input);
        false
    }

    fn expect_mutable_buffer(&mut self, at: Id, buffer: Id, scope: &Scope) -> Option<Type> {
        if matches!(scope.bindings.get(&buffer), Some(Binding::SealedBytes)) {
            self.analysis.error(
                "immutable_bytes",
                at,
                "use the completed byte value for reading or output",
            );
            None
        } else {
            self.expect_buffer(at, buffer, scope)
        }
    }

    fn owned_value_use(&self, mut expression: Id, mut ty: Type) -> Option<OwnedValueUse> {
        for _ in 0..MAX_DEPTH {
            let parent = self.graph.incoming().parent(expression)?;
            match self.graph.nodes[&parent] {
                Node::Function {
                    result, returns, ..
                } if result == expression && returns == ty => {
                    return Some(OwnedValueUse::Return);
                }
                Node::WithBytes { value, .. } if value == expression && ty == Type::OwnedBytes => {
                    return Some(OwnedValueUse::Scope);
                }
                Node::WithArtifactValue {
                    value, ref failure, ..
                } if value == expression
                    && match (failure.is_some(), ty) {
                        (false, Type::OwnedArtifact) => true,
                        (true, Type::Sum(sum)) => self.graph.artifact_outcome(sum).is_some(),
                        _ => false,
                    } =>
                {
                    return Some(OwnedValueUse::Scope);
                }
                Node::MatchSum { sum, value, .. }
                    if value == expression
                        && ty == Type::Sum(sum)
                        && self.graph.owned_variant(sum).is_some() =>
                {
                    return Some(OwnedValueUse::Scope);
                }
                Node::SumValue {
                    sum,
                    variant,
                    payload: Some(payload),
                } if payload == expression
                    && self.graph.owned_variant(sum) == Some((variant, ty)) =>
                {
                    ty = Type::Sum(sum);
                }
                Node::IfValue {
                    when_true,
                    when_false,
                    returns,
                    ..
                } if matches!(ty, Type::OwnedBytes | Type::OwnedArtifact | Type::Sum(_))
                    && returns == ty
                    && [when_true, when_false].contains(&expression) => {}
                _ => return None,
            }
            expression = parent;
        }
        None
    }

    fn expect(&mut self, id: Id, expected: Type, scope: &Scope) {
        if let Node::ArrayBorrow { array, view } = self.graph.nodes[&id] {
            let element = self.array_element_type(id, array, scope, false);
            if let (Some(ty), Type::ArrayView(parameter)) = (element, expected)
                && self.graph.array_view_element(parameter) == Some(ty)
            {
                if let Some(explicit) = view {
                    self.require_type(id, Type::ArrayView(parameter), Type::ArrayView(explicit));
                }
                return;
            }
            self.analysis.error(
                "invalid_array_view",
                id,
                "pass the local array to a view parameter with the same element type",
            );
            return;
        }
        if let Some(actual) = self.expression(id, scope) {
            self.require_type(id, expected, actual);
        }
    }

    fn require_type(&mut self, id: Id, expected: Type, actual: Type) {
        if actual != expected {
            let mut diagnostic = Diagnostic::new(
                "type_mismatch",
                id,
                "expression has a different type than required",
            );
            diagnostic.mismatch = Some(TypeMismatch { expected, actual });
            self.analysis.diagnostics.push(diagnostic);
        }
    }

    fn variant_type(&mut self, id: Id, choice: Id, variant: Id) -> Option<Type> {
        if self
            .graph
            .choice_variant(variant)
            .is_some_and(|(owner, _, _)| owner == choice)
        {
            Some(Type::Choice(choice))
        } else {
            self.analysis.error(
                "invalid_choice_variant",
                id,
                "select a declared choice variant",
            );
            None
        }
    }

    fn can_access_record(&mut self, id: Id, record: Id, scope: &Scope) -> bool {
        if let Some(owner) = self.graph.opaque_record_owner(record)
            && scope.module != Some(owner)
        {
            self.analysis.error(
                "opaque_record_access",
                id,
                format!("the representation of record {record} is private to module {owner}"),
            );
            return false;
        }
        true
    }

    fn record_projection(
        &mut self,
        id: Id,
        projection: Id,
        source: Id,
        scope: &Scope,
    ) -> Option<RecordProjection> {
        match RecordProjection::resolve(self.graph, projection) {
            Ok(projection) => {
                self.can_access_record(id, projection.source, scope);
                self.can_access_record(id, projection.view, scope);
                self.expect(source, Type::Record(projection.source), scope);
                Some(projection)
            }
            Err(message) => {
                self.analysis
                    .error("invalid_record_projection", id, message);
                None
            }
        }
    }

    fn binary_layout(
        &mut self,
        id: Id,
        layout: Id,
        scope: &Scope,
        write: bool,
    ) -> Option<BinaryLayouts> {
        match BinaryLayouts::resolve(self.graph, layout) {
            Ok(layout) => {
                self.can_access_record(id, layout.record, scope);
                let views: BTreeSet<_> = layout
                    .selected(write)
                    .flat_map(|layout| layout.observations.iter().map(|field| field.view))
                    .collect();
                for view in views {
                    self.can_access_record(id, view, scope);
                }
                Some(layout)
            }
            Err(message) => {
                self.analysis
                    .error("invalid_binary_record_layout", id, message);
                None
            }
        }
    }

    fn binary_frame_width(&mut self, id: Id, layout: Id) -> Option<u32> {
        let width = crate::model::BinaryLayout::declared_width(self.graph, layout);
        if width.is_none() {
            self.analysis.error(
                "binary_physical_layout_required",
                id,
                "select one concrete binary record layout",
            );
        }
        width
    }

    fn block_input_type(&mut self, id: Id, block: &BlockInput, scope: &Scope) -> Option<Type> {
        let (width, prefix, ty) = match block.shape() {
            Some(BlockShape::Fixed { width, prefix }) => (width, prefix, Type::ByteView),
            Some(BlockShape::Requested(request)) => (request.fragment_bytes, None, Type::ByteView),
            Some(BlockShape::Framed {
                layout,
                decode: true,
            }) => {
                let layouts = self.binary_layout(id, layout, scope, false)?;
                (
                    layouts.max_frame_width(),
                    None,
                    Type::Record(layouts.record),
                )
            }
            Some(BlockShape::Framed {
                layout,
                decode: false,
            }) => {
                let layouts = match BinaryLayouts::resolve(self.graph, layout) {
                    Ok(layouts) => layouts,
                    Err(message) => {
                        self.analysis
                            .error("invalid_binary_record_layout", id, message);
                        return None;
                    }
                };
                (layouts.max_frame_width(), None, Type::ByteView)
            }
            None => {
                self.analysis.error("invalid_block_input", id,
                    "select a fixed width, a state-based request, or a binary layout; only a binary layout can decode records");
                return None;
            }
        };
        if [Some(width), prefix]
            .into_iter()
            .flatten()
            .any(|size| !(1..=BYTE_LIMIT).contains(&(size as usize)))
        {
            self.analysis.error(
                "invalid_block_width",
                id,
                format!("give each block width a capacity from 1 to {BYTE_LIMIT} bytes"),
            );
        }
        Some(ty)
    }

    fn record_value(
        &mut self,
        id: Id,
        record: Id,
        fields: &[crate::model::FieldValue],
        base: Option<Id>,
        scope: &Scope,
    ) -> Option<Type> {
        if !self.can_access_record(id, record, scope) {
            return None;
        }
        let Some(declared) = self.graph.record_fields(record) else {
            self.analysis.error(
                "invalid_record_type",
                id,
                "construct a declared record type",
            );
            return None;
        };
        let declared: BTreeSet<_> = declared.iter().copied().collect();
        let provided: BTreeSet<_> = fields.iter().map(|entry| entry.field).collect();
        let valid = provided.len() == fields.len()
            && provided.is_subset(&declared)
            && if base.is_some() {
                !provided.is_empty()
            } else {
                declared
                    .difference(&provided)
                    .all(|&field| self.graph.record_default(field).is_some())
            };
        if !valid {
            let (code, message) = if base.is_some() {
                (
                    "invalid_record_update",
                    "update one or more distinct fields of the declared type",
                )
            } else {
                (
                    "invalid_record_value",
                    "initialize every required field once and omit fields with a declared default",
                )
            };
            self.analysis.error(code, id, message);
            return None;
        }
        let ty = self
            .graph
            .record_value_type(record)
            .expect("checked record declaration");
        if matches!(ty, Type::BorrowedRecord(_)) {
            let direct_return = self.graph.incoming().to(id).iter().any(|edge| {
                matches!(self.graph.nodes.get(&edge.source),
                    Some(Node::Function { result, returns, .. }) if *result == id && *returns == ty)
            });
            if base.is_some() || !direct_return {
                self.analysis.error("invalid_borrowed_record_construction", id,
                    "construct borrowed fields together in a function return with one declared input lifetime");
            }
        }
        if let Some(base) = base {
            self.expect(base, ty, scope);
        }
        for entry in fields {
            let Node::RecordField { ty, .. } = self.graph.nodes[&entry.field] else {
                unreachable!("record field containment was validated");
            };
            self.expect(entry.value, ty, scope);
        }
        Some(ty)
    }

    fn file_validation(
        &mut self,
        fold_byte: Id,
        validation: &crate::model::FileValidation,
        outer: &Scope,
    ) {
        if let Some(enabled) = validation.enabled {
            self.expect(enabled, Type::Bool, outer);
        }
        let Node::Parameter { ref name, ty, .. } = self.graph.nodes[&validation.state] else {
            unreachable!("the validation binding has the parameter role");
        };
        self.name(validation.state, name);
        if !ty.is_native_scalar() && !matches!(ty, Type::Record(_)) {
            self.analysis.error(
                "invalid_validation_state",
                validation.state,
                "file validation uses a scalar or a record",
            );
        }
        let mut scope = Scope::new(outer.module);
        self.expect(validation.initial, ty, &scope);
        scope
            .bindings
            .insert(validation.state, Binding::Scalar { ty, mutable: false });
        scope.bindings.insert(
            fold_byte,
            Binding::Scalar {
                ty: Type::I32,
                mutable: false,
            },
        );
        self.expect(validation.update, ty, &scope);
        scope.bindings.remove(&fold_byte);
        self.expect(validation.accept, Type::Bool, &scope);
        if let Some(reject) = validation.reject_when {
            self.expect(reject, Type::Bool, &scope);
        }
        for expression in [
            Some(validation.initial),
            Some(validation.update),
            Some(validation.accept),
            validation.reject_when,
        ]
        .into_iter()
        .flatten()
        {
            if let Some(witness) = fold::unsupported(self.graph, expression) {
                self.analysis.error(
                    "invalid_file_validation",
                    witness,
                    "file validation requires total expressions without external effects",
                );
            }
        }
    }

    fn fold_scope(
        &mut self,
        state: Id,
        state_ty: Type,
        input: Id,
        input_ty: Type,
        scope: &Scope,
    ) -> Scope {
        let mut update_scope = Scope::new(scope.module);
        if !state_ty.is_native_scalar() && !matches!(state_ty, Type::Record(_)) {
            self.analysis.error(
                "invalid_fold_binding",
                state,
                "the state of a fold is a scalar or a record",
            );
        }
        self.check_read_parameter(state, state_ty, "invalid_fold_binding", &mut update_scope);
        self.check_read_parameter(input, input_ty, "invalid_fold_binding", &mut update_scope);
        update_scope
    }

    fn check_fold_limits(&mut self, fold: Id, status: Option<Id>, capacity: u32, scope: &Scope) {
        if let Some(binding) = status
            && !matches!(
                scope.bindings.get(&binding),
                Some(Binding::Scalar {
                    ty: Type::I32,
                    mutable: true
                })
            )
        {
            self.analysis.error(
                "invalid_fold_status",
                fold,
                "a file fold status needs an in-scope mutable i32 binding",
            );
        }
        if capacity == 0 || capacity as usize > BYTE_LIMIT {
            self.analysis.error(
                "invalid_fold_buffer_limit",
                fold,
                format!("give an input buffer capacity from 1 to {BYTE_LIMIT} bytes"),
            );
        }
    }

    fn check_fold_destination(
        &mut self,
        id: Id,
        target: Option<FoldDestination>,
        code: &'static str,
        scope: &Scope,
    ) {
        match target {
            Some(FoldDestination::Path { expression, .. }) => {
                self.expect(expression, Type::Path, scope)
            }
            Some(FoldDestination::Artifact(artifact)) => {
                self.expect_artifact_writer(id, artifact, scope);
            }
            Some(FoldDestination::Candidate | FoldDestination::Stdout) => {}
            None => {
                self.analysis
                    .error(code, id, "choose exactly one supported output destination")
            }
        }
    }

    fn check_stdout_used(
        &mut self,
        id: Id,
        stdout_on_dash: bool,
        stdout_used: Option<Id>,
        rejected_state: Option<Id>,
        scope: &Scope,
    ) {
        if let Some(binding) = stdout_used
            && (!stdout_on_dash
                || rejected_state == Some(binding)
                || !matches!(
                    scope.bindings.get(&binding),
                    Some(Binding::Scalar {
                        ty: Type::Bool,
                        mutable: true
                    })
                ))
        {
            self.analysis.error(
                "invalid_stdout_used",
                id,
                "use a separate mutable bool binding when stdout_on_dash is enabled",
            );
        }
    }

    fn check_byte_predicate(&mut self, byte: Id, predicate: Id, module: Option<Id>) {
        let mut local = Scope::new(module);
        self.check_read_parameter(byte, Type::I32, "invalid_byte_binding", &mut local);
        self.expect(predicate, Type::Bool, &local);
        if let Some(witness) = fold::unsupported(self.graph, predicate) {
            self.analysis.error(
                "invalid_byte_predicate",
                witness,
                "a byte predicate must be total and without external effects",
            );
        }
    }

    fn bind_line_index(&mut self, id: Id, kind: LineIndexKind, scope: &mut Scope) {
        let Node::LineIndexBinding { name } = &self.graph.nodes[&id] else {
            unreachable!("an index binding has a validated containment role");
        };
        self.name(id, name);
        scope.bindings.insert(id, Binding::LineIndex(kind));
    }

    fn check_line_captures(
        &mut self,
        captures: &[crate::model::LineCapture],
        scope: &Scope,
        update_scope: &mut Scope,
    ) {
        for capture in captures {
            let Node::Parameter { name, ty, .. } = &self.graph.nodes[&capture.binding] else {
                unreachable!("a capture has the parameter role");
            };
            self.name(capture.binding, name);
            let allowed = ty.is_native_scalar() || matches!(ty, Type::Record(_) | Type::ByteView);
            let borrowed = match (*ty, scope.bindings.get(&capture.from)) {
                (Type::LineIndexView(expected), Some(Binding::LineIndex(actual)))
                    if expected == *actual =>
                {
                    Binding::LineIndex(expected)
                }
                (expected, Some(Binding::Scalar { ty: actual, .. }))
                    if allowed && expected == *actual =>
                {
                    Binding::Scalar {
                        ty: expected,
                        mutable: false,
                    }
                }
                _ => {
                    self.analysis.error(
                        "invalid_line_capture",
                        capture.binding,
                        "capture an in-scope scalar, record, byte view, or line index of the same type",
                    );
                    continue;
                }
            };
            update_scope.bindings.insert(capture.binding, borrowed);
        }
    }

    fn check_read_parameter(&mut self, id: Id, ty: Type, code: &'static str, scope: &mut Scope) {
        let Node::Parameter {
            name, ty: actual, ..
        } = &self.graph.nodes[&id]
        else {
            unreachable!("a read binding has the parameter role");
        };
        self.name(id, name);
        if *actual != ty {
            self.analysis
                .error(code, id, format!("this binding needs type {ty:?}"));
        }
        scope.bindings.insert(
            id,
            Binding::Scalar {
                ty: *actual,
                mutable: false,
            },
        );
    }

    fn check_line_history(&mut self, previous: &crate::model::LinePrevious, scope: &mut Scope) {
        self.check_read_parameter(
            previous.binding,
            Type::ByteView,
            "invalid_line_binding",
            scope,
        );
        self.check_read_parameter(previous.present, Type::Bool, "invalid_line_binding", scope);
    }

    fn check_line_projection(
        &mut self,
        line: Id,
        projection: &crate::model::LineProjection,
        row: &mut Scope,
    ) {
        let Node::Parameter {
            ty: ty @ Type::BorrowedRecord(_),
            ..
        } = self.graph.nodes[&projection.binding]
        else {
            self.analysis.error(
                "invalid_line_projection",
                projection.binding,
                "a row projection binds a borrowed record",
            );
            return;
        };
        self.check_output_value(projection.value, ty, row);
        if !self.view_derives_from(projection.value, line) {
            self.analysis.error(
                "invalid_line_projection_origin",
                projection.value,
                "a row projection must borrow from the current line",
            );
        }
        self.check_read_parameter(projection.binding, ty, "invalid_line_projection", row);
    }

    fn check_paired_order(&mut self, id: Id, order: &PairedLineOrder, scope: &mut Scope) {
        let key_type = order.key_type(self.graph);
        if key_type.is_none() || self.graph.owned_variant(order.sum).is_some() {
            self.analysis.error(
                "invalid_paired_line_key",
                id,
                "select a key sum variant with an i32, i64, or size payload and value-only alternatives",
            );
        }
        let mut key_scope = Scope::new(scope.module);
        self.check_read_parameter(
            order.row,
            Type::ByteView,
            "invalid_paired_line_key",
            &mut key_scope,
        );
        self.expect(order.key, Type::Sum(order.sum), &key_scope);
        if let Some(witness) = fold::unsupported(self.graph, order.key) {
            self.analysis.error(
                "invalid_paired_line_key",
                witness,
                "a key expression must terminate without external effects",
            );
        }
        for binding in [order.left_selected, order.right_selected] {
            self.check_read_parameter(binding, Type::Bool, "invalid_paired_line_selection", scope);
        }
        if let (Some(binding), Some(ty)) = (order.selected_key, key_type) {
            self.check_read_parameter(binding, ty, "invalid_paired_line_selection", scope);
        }
    }

    fn check_paired_outcome(
        &mut self,
        id: Id,
        outcome: &PairedLineOutcome,
        state: Type,
        ordered: bool,
        scope: &Scope,
    ) {
        let sum = outcome.sum;
        let mut used = BTreeSet::from([outcome.complete, outcome.failed]);
        if used.len() != 2
            || self.graph.sum_payload(sum, outcome.complete) != Some(Some(state))
            || self.graph.sum_payload(sum, outcome.failed) != Some(Some(Type::I32))
            || self.graph.owned_variant(sum).is_some()
        {
            self.analysis.error(
                "invalid_paired_line_outcome",
                id,
                "select distinct value-only result variants for the state and i32 failure status",
            );
        }
        if let Some(error) = &outcome.key_error {
            let distinct = error
                .variants()
                .into_iter()
                .all(|variant| used.insert(variant));
            if let Some(record) = error.record(self.graph, sum)
                && ordered
                && distinct
            {
                self.can_access_record(id, record, scope);
            } else {
                self.analysis.error(
                    "invalid_paired_key_outcome",
                    id,
                    "use an ordered fold and three distinct variants with the same bool-side and size-ordinal record payload",
                );
            }
        }
    }

    fn check_paired_projection(
        &mut self,
        input: &crate::model::PairedLineInput,
        state: Id,
        row: &mut Scope,
    ) {
        let Some(projection) = &input.projection else {
            return;
        };
        if input.previous.is_none() {
            self.analysis.error("invalid_paired_projection", projection.binding,
                "supply a previous row binding so its storage remains valid while using a projection");
        }
        let Node::Parameter {
            ty: ty @ Type::BorrowedRecord(_),
            ..
        } = self.graph.nodes[&projection.binding]
        else {
            self.analysis.error(
                "invalid_paired_projection",
                projection.binding,
                "a row projection binds a borrowed record",
            );
            return;
        };
        let mut available = Scope::new(row.module);
        for binding in [
            Some(input.binding),
            Some(state),
            Some(input.present),
            input.terminated,
        ]
        .into_iter()
        .flatten()
        {
            if let Some(value) = row.bindings.get(&binding) {
                available.bindings.insert(binding, *value);
            }
        }
        self.check_output_value(projection.value, ty, &available);
        available
            .bindings
            .retain(|binding, _| *binding == input.binding);
        self.check_output_value(projection.absent, ty, &available);
        for value in [projection.value, projection.absent] {
            if !self.view_derives_from(value, input.binding) {
                self.analysis.error(
                    "invalid_line_projection_origin",
                    value,
                    "a row projection must borrow from this side's current row",
                );
            }
        }
        self.check_read_parameter(projection.binding, ty, "invalid_paired_projection", row);
        if let Some(previous) = projection.previous {
            self.check_read_parameter(previous, ty, "invalid_paired_projection", row);
        }
    }

    fn check_line_boundary(
        &mut self,
        fold: Id,
        boundary: &crate::model::LineBoundary,
        fold_state: Type,
        outer: &Scope,
        row: &mut Scope,
    ) {
        let Node::Parameter { ty: state, .. } = self.graph.nodes[&boundary.state] else {
            unreachable!("the boundary binding has the parameter role");
        };
        let offset_is_size = matches!(
            self.graph.nodes.get(&boundary.offset),
            Some(Node::RecordField { ty: Type::Size, .. })
        );
        if let Type::Record(record) = state
            && offset_is_size
            && self
                .graph
                .record_fields(record)
                .is_some_and(|fields| fields.contains(&boundary.offset))
        {
            self.can_access_record(fold, record, outer);
        } else {
            self.analysis.error(
                "invalid_line_boundary",
                fold,
                "use a boundary record containing the selected size offset field",
            );
        }
        self.check_fold_update(fold, boundary.initial, state, outer);
        let mut local =
            self.fold_scope(boundary.state, state, boundary.chunk, Type::ByteView, outer);
        if let Some(binding) = boundary.fold_state {
            self.check_read_parameter(binding, fold_state, "invalid_line_binding", &mut local);
        }
        self.check_fold_update(fold, boundary.update, state, &local);
        if let Some(binding) = boundary.observed {
            self.check_read_parameter(binding, state, "invalid_line_binding", row);
        }
    }

    fn check_fold_update(&mut self, fold: Id, update: Id, state_ty: Type, scope: &Scope) {
        self.expect(update, state_ty, scope);
        if let Some(witness) = fold::unsupported(self.graph, update) {
            self.analysis.error(
                "invalid_fold_update",
                witness,
                format!("fold {fold} requires a total value update without external effects"),
            );
        }
    }

    fn check_fold_stop(&mut self, fold: Id, stop: Id, scope: &Scope) {
        self.expect(stop, Type::Bool, scope);
        if let Some(witness) = fold::unsupported(self.graph, stop) {
            self.analysis.error(
                "invalid_fold_stop",
                witness,
                format!(
                    "file fold {fold} requires a total stop condition without external effects"
                ),
            );
        }
    }

    fn check_json_record(&mut self, value: Id, scope: &Scope) {
        let Some(ty) = self.expression(value, scope) else {
            return;
        };
        let visible_scalars = match ty {
            Type::Record(record) if self.graph.opaque_record_owner(record).is_none() => {
                self.graph.record_fields(record).is_some_and(|fields| {
                    fields.iter().all(|field| matches!(
                        self.graph.nodes.get(field),
                        Some(Node::RecordField { name, ty, .. }) if name.len() <= BYTE_LIMIT && json_scalar(*ty)
                    ))
                })
            }
            _ => false,
        };
        if visible_scalars {
            self.analysis.json_types.insert(value, ty);
        } else {
            self.analysis.error(
                "unsupported_json_record",
                value,
                "serialize a public record with only i32, size, boolean or declared choice fields",
            );
        }
    }

    fn check_output_value(&mut self, expression: Id, ty: Type, scope: &Scope) {
        self.expect(expression, ty, scope);
        if let Some(witness) = fold::unsupported(self.graph, expression) {
            self.analysis.error(
                "invalid_output_condition",
                witness,
                "file output values require a total expression without external effects",
            );
        }
    }

    fn check_line_parts(
        &mut self,
        fold: Id,
        parts: &[crate::model::LinePart],
        overlaps_projection: bool,
        scope: &Scope,
    ) {
        use crate::model::{LINE_PART_LIMIT, LINE_REPLACEMENT_LIMIT, LinePart};

        let mut literal_bytes = 0usize;
        for part in parts {
            if let Some(condition) = part.condition() {
                self.check_output_value(condition, Type::Bool, scope);
            }
            match *part {
                LinePart::View { value, .. } => {
                    self.check_output_value(value, Type::ByteView, scope)
                }
                LinePart::Decimal { value, .. } => {
                    self.check_output_value(value, Type::Size, scope)
                }
                LinePart::SignedDecimal { value, .. } => {
                    self.check_output_value(value, Type::I64, scope)
                }
                LinePart::Literal { ref bytes, .. } => {
                    literal_bytes = literal_bytes.saturating_add(bytes.len())
                }
            }
        }
        if parts.len() > LINE_PART_LIMIT
            || literal_bytes > LINE_REPLACEMENT_LIMIT
            || overlaps_projection
        {
            self.analysis.error("invalid_line_parts", fold,
                format!("use up to {LINE_PART_LIMIT} parts and {LINE_REPLACEMENT_LIMIT} literal bytes, without another range or splice"));
        }
    }

    fn check_copy_patch(
        &mut self,
        fold: Id,
        edge: &str,
        patch: &[crate::model::FileWordPatch],
        scope: &Scope,
    ) {
        let diagnostic = if edge == "prefix" {
            "invalid_block_prefix_patch"
        } else {
            "invalid_block_suffix_patch"
        };
        let mut ranges: Vec<_> = patch
            .iter()
            .map(|field| (u64::from(field.offset), field.end()))
            .collect();
        ranges.sort_unstable();
        let mut previous_end = 0;
        for (start, end) in ranges {
            if start < previous_end || end > BYTE_LIMIT as u64 {
                self.analysis.error(
                    diagnostic,
                    fold,
                    format!(
                        "{edge} word ranges must be disjoint and fit inside the byte buffer limit"
                    ),
                );
                break;
            }
            previous_end = end;
        }
        for field in patch {
            self.check_output_value(field.value, Type::Size, scope);
            if let Some(when) = field.when {
                self.check_output_value(when, Type::Bool, scope);
            }
        }
    }

    fn check_emissions(
        &mut self,
        fold: Id,
        emissions: &[crate::model::FileEmission],
        scope: &Scope,
    ) {
        if emissions.len() > BYTE_LIMIT {
            self.analysis.error(
                "invalid_fold_output",
                fold,
                "a file fold emission list exceeds the byte buffer limit",
            );
        }
        for emission in emissions {
            self.expect(emission.value, Type::I32, scope);
            if let Some(condition) = emission.when {
                self.expect(condition, Type::Bool, scope);
            }
            for expression in [Some(emission.value), emission.when].into_iter().flatten() {
                if let Some(witness) = fold::unsupported(self.graph, expression) {
                    self.analysis.error(
                        "invalid_file_emission",
                        witness,
                        format!(
                            "file fold {fold} emits only total values without external effects"
                        ),
                    );
                }
            }
        }
    }

    fn expression(&mut self, id: Id, scope: &Scope) -> Option<Type> {
        match &self.graph.nodes[&id] {
            Node::SumValue {
                sum,
                variant,
                payload,
            } => self.sum_value(id, *sum, *variant, *payload, scope),
            Node::MatchSum {
                sum,
                value,
                returns,
                arms,
            } => self.match_sum(id, *sum, *value, *returns, arms, scope),
            Node::RecordValue { record, fields } => {
                self.record_value(id, *record, fields, None, scope)
            }
            Node::RecordUpdate {
                record,
                base,
                fields,
            } => self.record_value(id, *record, fields, Some(*base), scope),
            Node::RecordGet { value, field } => {
                let ty = self.expression(*value, scope)?;
                if let Some(record) = ty.record_id()
                    && !self.can_access_record(id, record, scope)
                {
                    return None;
                }
                if let Some(record) = ty.record_id()
                    && self
                        .graph
                        .record_fields(record)
                        .is_some_and(|fields| fields.contains(field))
                    && let Node::RecordField { ty, .. } = self.graph.nodes[field]
                {
                    Some(ty)
                } else {
                    self.analysis.error(
                        "invalid_record_access",
                        id,
                        "select a field of the value's record type",
                    );
                    None
                }
            }
            Node::ProjectRecord { projection, source } => {
                let projection = self.record_projection(id, *projection, *source, scope)?;
                Some(Type::Record(projection.view))
            }
            Node::AmendRecordProjection {
                projection,
                source,
                fields,
                outcome,
            } => {
                let projection = self.record_projection(id, *projection, *source, scope)?;
                let mut selected = [false; 2];
                for field in fields {
                    if let Some(position) = projection.row_index(field.field)
                        && !std::mem::replace(&mut selected[position], true)
                    {
                        self.expect(field.value, Type::I64, scope);
                    } else {
                        self.analysis.error(
                            "invalid_projection_update",
                            id,
                            "select each field from the declared view at most once",
                        );
                    }
                }
                if fields.is_empty() {
                    self.analysis.error(
                        "invalid_projection_update",
                        id,
                        "provide at least one requested observation",
                    );
                }
                if !outcome.has_variants(self.graph, projection.source) {
                    self.analysis.error("invalid_projection_outcome", id,
                        "use a sum of an updated source record and an empty unrepresentable variant");
                    return None;
                }
                Some(Type::Sum(outcome.sum))
            }
            Node::ReadBinaryRecord {
                layout,
                source,
                offset,
                outcome,
            } => {
                let layout = self.binary_layout(id, *layout, scope, false)?;
                self.expect(*source, Type::ByteView, scope);
                self.expect(*offset, Type::Size, scope);
                if !self.graph.has_value_or_empty_outcome(
                    outcome.sum,
                    outcome.decoded,
                    outcome.invalid,
                    Type::Record(layout.record),
                ) {
                    self.analysis.error(
                        "invalid_binary_read_outcome",
                        id,
                        "use a sum of the decoded record and an empty invalid alternative",
                    );
                    return None;
                }
                Some(Type::Sum(outcome.sum))
            }
            node @ (Node::PatchBinaryRecord {
                layout,
                output,
                offset,
                value,
            }
            | Node::EncodeBinaryRecord {
                layout,
                output,
                offset,
                value,
            }) => {
                if matches!(node, Node::EncodeBinaryRecord { .. }) {
                    self.binary_frame_width(id, *layout)?;
                }
                let layout = self.binary_layout(id, *layout, scope, true)?;
                self.expect(*output, Type::ByteOutput, scope);
                self.expect(*offset, Type::Size, scope);
                self.expect(*value, Type::Record(layout.record), scope);
                Some(Type::Bool)
            }
            Node::BinaryRecordWidth { layout } => {
                self.binary_frame_width(id, *layout).map(|_| Type::Size)
            }
            Node::PolicyPath(_) => Some(Type::Path),
            Node::Size { .. } => Some(Type::Size),
            Node::F64 { .. } => Some(Type::F64),
            Node::ByteViewLiteral { bytes } => {
                if bytes.len() > BYTE_LIMIT {
                    self.analysis.error(
                        "byte_literal_limit",
                        id,
                        format!("a byte literal can contain up to {BYTE_LIMIT} bytes"),
                    );
                }
                Some(Type::ByteView)
            }
            Node::SizeLowI32 { value } => {
                self.expect(*value, Type::Size, scope);
                Some(Type::I32)
            }
            Node::SizeFromU32 { value } => {
                self.expect(*value, Type::I32, scope);
                Some(Type::Size)
            }
            Node::I64FromSizeBits { value } => {
                self.expect(*value, Type::Size, scope);
                Some(Type::I64)
            }
            Node::SizeFromI64Bits { value } => {
                self.expect(*value, Type::I64, scope);
                Some(Type::Size)
            }
            Node::ViewLen { view } => {
                if let Some(actual) = self.expression(*view, scope)
                    && !actual.is_borrowed_bytes()
                {
                    let mut diagnostic = Diagnostic::new(
                        "type_mismatch",
                        *view,
                        "view_len needs byte_view or byte_output",
                    );
                    diagnostic.mismatch = Some(TypeMismatch {
                        expected: Type::ByteView,
                        actual,
                    });
                    self.analysis.diagnostics.push(diagnostic);
                }
                Some(Type::Size)
            }
            Node::BufferView { buffer, writable } => {
                if *writable {
                    self.expect_mutable_buffer(id, *buffer, scope)
                        .map(|_| Type::ByteOutput)
                } else {
                    self.expect_buffer(id, *buffer, scope)
                        .map(|_| Type::ByteView)
                }
            }
            Node::BuildArtifact {
                max_bytes,
                build,
                outcome,
                finish_status,
            } => {
                self.check_artifact_limit(id, *max_bytes);
                let ty = if let Some(sum) = outcome {
                    if self.graph.artifact_outcome(*sum).is_none() {
                        self.analysis.error("invalid_artifact_outcome", id,
                            "select a sum with two variants carrying an owned artifact and an i32 failure code");
                    }
                    Type::Sum(*sum)
                } else {
                    Type::OwnedArtifact
                };
                self.check_owned_use(id, ty);
                let mut scope = scope.clone();
                scope.bindings.insert(id, Binding::ArtifactWriter);
                self.block(*build, &mut scope);
                if let Some(status) = finish_status {
                    if outcome.is_none() {
                        self.analysis.error(
                            "invalid_artifact_completion",
                            id,
                            "choose an artifact outcome to preserve the application status",
                        );
                    }
                    self.expect(*status, Type::I32, &scope);
                }
                Some(ty)
            }
            Node::SealBytes { buffer } => {
                if self.owned_value_use(id, Type::OwnedBytes) != Some(OwnedValueUse::Return) {
                    self.analysis.error(
                        "unbound_owned_bytes",
                        id,
                        "seal a mutable byte buffer at the function's return boundary",
                    );
                }
                self.expect_mutable_buffer(id, *buffer, scope)
                    .map(|_| Type::OwnedBytes)
            }
            Node::ViewByte { view, index }
            | Node::ViewU32Le { view, index, .. }
            | Node::ViewWord { view, index, .. } => {
                self.expect(*view, Type::ByteView, scope);
                self.expect(*index, Type::Size, scope);
                Some(Type::I32)
            }
            Node::ViewSlice { view, start, end } => {
                self.expect(*view, Type::ByteView, scope);
                self.expect(*start, Type::Size, scope);
                self.expect(*end, Type::Size, scope);
                Some(Type::ByteView)
            }
            Node::ViewFind {
                view,
                start,
                ranges,
            } => {
                self.expect(*view, Type::ByteView, scope);
                self.expect(*start, Type::Size, scope);
                if !(1..=crate::model::MAX_BYTE_RANGES).contains(&ranges.len())
                    || ranges.iter().any(|[first, last]| first > last)
                {
                    self.analysis.error(
                        "invalid_byte_ranges",
                        id,
                        "use one to sixteen inclusive byte ranges with ascending endpoints",
                    );
                }
                Some(Type::Size)
            }
            Node::ViewTrimWhere {
                view,
                byte,
                predicate,
            } => {
                self.expect(*view, Type::ByteView, scope);
                self.check_byte_predicate(*byte, *predicate, scope.module);
                Some(Type::ByteView)
            }
            Node::ViewFindWhere {
                view,
                start,
                byte,
                predicate,
            } => {
                self.expect(*view, Type::ByteView, scope);
                self.expect(*start, Type::Size, scope);
                self.check_byte_predicate(*byte, *predicate, scope.module);
                Some(Type::Size)
            }
            Node::ViewCompare { left, right } => {
                self.expect(*left, Type::ByteView, scope);
                self.expect(*right, Type::ByteView, scope);
                Some(Type::I32)
            }
            Node::ViewEqual { left, right, range } => {
                self.expect(*left, Type::ByteView, scope);
                self.expect(*right, Type::ByteView, scope);
                if let Some(range) = range {
                    for bound in [range.left_offset, range.right_offset, range.length] {
                        self.expect(bound, Type::Size, scope);
                    }
                }
                Some(Type::Bool)
            }
            Node::ViewWriteByte { view, index, value } => {
                self.expect(*view, Type::ByteOutput, scope);
                self.expect(*index, Type::Size, scope);
                self.expect(*value, Type::I32, scope);
                Some(Type::Bool)
            }
            Node::ViewCopy {
                source,
                output,
                offset,
            } => {
                self.expect(*source, Type::ByteView, scope);
                self.expect(*output, Type::ByteOutput, scope);
                self.expect(*offset, Type::Size, scope);
                Some(Type::Bool)
            }
            Node::I32Table { index, .. } => {
                self.expect(*index, Type::I32, scope);
                Some(Type::I32)
            }
            Node::Choose { choice, variant } => self.variant_type(id, *choice, *variant),
            Node::ChoiceIs {
                value,
                choice,
                variant,
            } => {
                if let Some(ty) = self.variant_type(id, *choice, *variant) {
                    self.expect(*value, ty, scope);
                }
                Some(Type::Bool)
            }
            Node::ChoiceFromCode {
                value,
                choice,
                fallback,
            } => {
                self.expect(*value, Type::I32, scope);
                self.variant_type(id, *choice, *fallback)
            }
            Node::ChoiceCode { value } => {
                if let Some(ty) = self.expression(*value, scope)
                    && !matches!(ty, Type::Choice(_))
                {
                    self.analysis.error(
                        "expected_choice_value",
                        id,
                        "project the code of a choice value",
                    );
                }
                Some(Type::I32)
            }
            Node::I32 { .. } => Some(Type::I32),
            Node::I64 { .. } => Some(Type::I64),
            Node::Bool { .. } => Some(Type::Bool),
            Node::Read { binding } => match scope.bindings.get(binding) {
                Some(Binding::Scalar { ty, .. }) => Some(*ty),
                Some(Binding::LineIndex(kind)) => Some(Type::LineIndexView(*kind)),
                Some(_) => {
                    self.analysis.error(
                        "expected_scalar_binding",
                        id,
                        format!("binding {binding} is not a scalar"),
                    );
                    None
                }
                None => {
                    self.out_of_scope(id, *binding);
                    None
                }
            },
            Node::LoadElement {
                array,
                index,
                otherwise,
            } => {
                self.expect(*index, Type::I32, scope);
                let ty = self.array_element_type(id, *array, scope, true);
                if let Some(fallback) = otherwise {
                    if let Some(ty) = ty {
                        self.expect(*fallback, ty, scope);
                    } else {
                        self.expression(*fallback, scope);
                    }
                }
                ty
            }
            Node::ArrayLen { array } => self
                .array_element_type(id, *array, scope, true)
                .map(|_| Type::I32),
            Node::ArrayBorrow { .. } => {
                self.analysis.error(
                    "invalid_array_view",
                    id,
                    "borrow directly for a typed call parameter",
                );
                None
            }
            Node::ArtifactBorrow { artifact, writable } => {
                if *writable {
                    return self
                        .expect_artifact_writer(id, *artifact, scope)
                        .then_some(Type::ArtifactOutput);
                }
                if matches!(scope.bindings.get(artifact), Some(Binding::ArtifactReader)) {
                    Some(Type::ArtifactView)
                } else {
                    self.analysis.error(
                        "invalid_artifact_reader",
                        id,
                        "borrow a sealed artifact within its read block",
                    );
                    None
                }
            }
            Node::FileBorrow { input } => self
                .expect_file_reader(id, *input, scope)
                .then_some(Type::FileView),
            Node::ByteAt { buffer, index } => {
                self.expect(*index, Type::I32, scope);
                self.expect_buffer(id, *buffer, scope)
            }
            Node::ByteLen { buffer } => self.expect_buffer(id, *buffer, scope),
            Node::FoldView {
                view,
                initial,
                state,
                byte,
                update,
            } => {
                self.expect(*view, Type::ByteView, scope);
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                self.expect(*initial, state_ty, scope);
                let update_scope = self.fold_scope(*state, state_ty, *byte, Type::I32, scope);
                self.check_fold_update(id, *update, state_ty, &update_scope);
                Some(state_ty)
            }
            Node::LineIndexFlag { index, key } => {
                match scope.bindings.get(index) {
                    Some(Binding::LineIndex(LineIndexKind::Flag)) => {}
                    Some(Binding::LineIndex(LineIndexKind::Bytes)) => self.analysis.error(
                        "invalid_line_index_lookup",
                        id,
                        "look up a flag in a flag index",
                    ),
                    _ => self.out_of_scope(id, *index),
                }
                self.expect(*key, Type::ByteView, scope);
                Some(Type::I32)
            }
            Node::FoldFile {
                path,
                range,
                stdin_max_bytes,
                initial,
                state,
                byte,
                line,
                block,
                update,
                max_buffer_bytes,
                status,
                until,
                output,
                ..
            } => {
                match (path, range) {
                    (Some(path), None) => self.expect(*path, Type::Path, scope),
                    (None, Some(range)) if stdin_max_bytes.is_none() => {
                        self.check_file_range(id, range, scope)
                    }
                    _ => {
                        self.analysis.error(
                            "invalid_fold_source", id,
                            "choose a path or a range of an open input; only a path can route to standard input",
                        );
                        return None;
                    }
                }
                let (input, input_ty) = match (byte, line, block) {
                    (Some(byte), None, None) => (*byte, Type::I32),
                    (None, Some(line), None) => {
                        if line.max_bytes as usize > BYTE_LIMIT {
                            self.analysis
                                .error("invalid_line_fold", id, "use a bounded line view");
                        }
                        (line.binding, Type::ByteView)
                    }
                    (None, None, Some(block)) => {
                        (block.binding, self.block_input_type(id, block, scope)?)
                    }
                    _ => {
                        self.analysis.error(
                            "invalid_fold_input",
                            id,
                            "select one fold input: a byte, a bounded line, or a block",
                        );
                        return None;
                    }
                };
                self.check_fold_limits(id, *status, *max_buffer_bytes, scope);
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                self.expect(*initial, state_ty, scope);
                let mut update_scope = self.fold_scope(*state, state_ty, input, input_ty, scope);
                if let Some(line) = line {
                    self.check_line_captures(&line.captures, scope, &mut update_scope);
                    if let Some(binding) = line.terminated {
                        self.check_read_parameter(
                            binding,
                            Type::Bool,
                            "invalid_line_binding",
                            &mut update_scope,
                        );
                    }
                    if let Some(projection) = &line.projection {
                        self.check_line_projection(input, projection, &mut update_scope);
                    }
                    if let Some(ordinal) = line.ordinal {
                        self.check_read_parameter(
                            ordinal,
                            Type::Size,
                            "invalid_line_binding",
                            &mut update_scope,
                        );
                    }
                    if let Some(previous) = &line.previous {
                        self.check_line_history(previous, &mut update_scope);
                    }
                    if let Some(boundary) = &line.boundary {
                        self.check_line_boundary(id, boundary, state_ty, scope, &mut update_scope);
                    }
                    if let Some(capture) = &line.index_capture {
                        let kind = match scope.bindings.get(&capture.from) {
                            Some(Binding::LineIndex(kind)) => *kind,
                            _ => {
                                self.out_of_scope(capture.binding, capture.from);
                                LineIndexKind::Flag
                            }
                        };
                        self.bind_line_index(capture.binding, kind, &mut update_scope);
                        if let Some(probe) = &capture.probe {
                            if kind != LineIndexKind::Bytes {
                                self.analysis.error(
                                    "invalid_line_index_lookup",
                                    probe.key,
                                    "borrow a copied value from a byte payload index",
                                );
                            }
                            if let Some(when) = probe.when {
                                self.check_output_value(when, Type::Bool, &update_scope);
                            }
                            self.check_output_value(probe.key, Type::ByteView, &update_scope);
                            self.check_read_parameter(
                                probe.present,
                                Type::Bool,
                                "invalid_line_index_binding",
                                &mut update_scope,
                            );
                            self.check_read_parameter(
                                probe.value,
                                Type::ByteView,
                                "invalid_line_index_binding",
                                &mut update_scope,
                            );
                        }
                    }
                    if let Some(collection) = &line.collect_index {
                        if scope.index_build != Some(id)
                            || output.is_some()
                            || until.is_some()
                            || status.is_none()
                        {
                            self.analysis.error(
                                "invalid_line_index_build",
                                id,
                                "collect keys only while constructing this scoped line index",
                            );
                        }
                        if !(1..=crate::model::LINE_INDEX_LIMIT).contains(&collection.max_entries)
                            || !(1..=BYTE_LIMIT).contains(&(collection.max_key_bytes as usize))
                        {
                            self.analysis.error(
                                "invalid_line_index_capacity",
                                id,
                                "give both index entries and copied key bytes a positive bounded capacity",
                            );
                        }
                        if collection.flag.is_some() == collection.payload.is_some() {
                            self.analysis.error(
                                "invalid_line_index_collection",
                                id,
                                "collect exactly one of a boolean flag and a bounded byte payload",
                            );
                        }
                        if let Some(flag) = collection.flag {
                            self.check_output_value(flag, Type::Bool, &update_scope);
                        }
                        if let Some(payload) = &collection.payload
                            && !(1..=BYTE_LIMIT).contains(&(payload.max_bytes as usize))
                        {
                            self.analysis.error(
                                "invalid_line_index_capacity",
                                id,
                                "give copied payload bytes a positive bounded capacity",
                            );
                        }
                        let copied = std::iter::once((collection.key, "key")).chain(
                            collection
                                .payload
                                .iter()
                                .map(|payload| (payload.value, "value")),
                        );
                        for (view, name) in copied {
                            self.check_output_value(view, Type::ByteView, &update_scope);
                            if !self.view_derives_from(view, line.binding)
                                && !line.projection.as_ref().is_some_and(|projection| {
                                    self.view_derives_from(view, projection.binding)
                                })
                            {
                                self.analysis.error(
                                    "invalid_line_index_origin",
                                    view,
                                    format!("copy the index {name} from the row being collected"),
                                );
                            }
                        }
                        for condition in [collection.when, collection.reject_when]
                            .into_iter()
                            .flatten()
                        {
                            self.check_output_value(condition, Type::Bool, &update_scope);
                        }
                        if let Some(accept) = collection.accept {
                            let mut end = Scope::new(scope.module);
                            self.check_read_parameter(
                                *state,
                                state_ty,
                                "invalid_fold_state",
                                &mut end,
                            );
                            self.check_line_captures(&line.captures, scope, &mut end);
                            self.check_output_value(accept, Type::Bool, &end);
                        }
                        if let Some(observed) = collection.rejected_state
                            && !valid_rejection_binding(scope, *status, observed, state_ty)
                        {
                            self.analysis.error(
                                "invalid_rejected_state",
                                observed,
                                "capture a rejected index row in a separate mutable fold-state binding",
                            );
                        }
                    }
                }
                let request = block.as_ref().and_then(|block| match block.shape() {
                    Some(BlockShape::Requested(request)) => Some(request),
                    _ => None,
                });
                if let Some(request) = request {
                    let mut request_scope = update_scope.clone();
                    request_scope.bindings.remove(&input);
                    self.check_fold_update(id, request.bytes, Type::Size, &request_scope);
                    self.check_read_parameter(
                        request.complete,
                        Type::Bool,
                        "invalid_block_completion",
                        &mut update_scope,
                    );
                }
                let probe = line
                    .as_ref()
                    .and_then(|line| line.index_capture.as_ref()?.probe.as_ref());
                let row_bindings = [
                    Some(input),
                    request.map(|request| request.complete),
                    line.as_ref().and_then(|line| line.terminated),
                    line.as_ref().and_then(|line| line.ordinal),
                    line.as_ref()
                        .and_then(|line| Some(line.projection.as_ref()?.binding)),
                    line.as_ref()
                        .and_then(|line| line.boundary.as_ref()?.observed),
                    line.as_ref()
                        .and_then(|line| Some(line.previous.as_ref()?.binding)),
                    line.as_ref()
                        .and_then(|line| Some(line.previous.as_ref()?.present)),
                    probe.map(|probe| probe.present),
                    probe.map(|probe| probe.value),
                ];
                self.check_fold_update(id, *update, state_ty, &update_scope);
                if let Some(output) = output {
                    if let Some(condition) = output.stdout_when {
                        if line.is_none()
                            || !output.stdout
                            || output.stdout_frame_max_bytes.is_some()
                            || output.line_counts.is_some()
                            || output.count_keys.is_some()
                        {
                            self.analysis.error(
                                "invalid_optional_line_output",
                                id,
                                "choose buffered line output to stdout without output counts",
                            );
                        }
                        self.check_output_value(condition, Type::Bool, scope);
                    }
                    if let Some(fallback) = &output.line_fallback {
                        if line.is_none()
                            || output.keep_line.is_none()
                            || (output.path.is_none()
                                && output.artifact.is_none()
                                && !output.candidate)
                            || output.stdout
                            || output.stdout_on_dash
                            || output.stdout_frame_max_bytes.is_some()
                            || output.line_extent().is_some()
                            || output.line_view.is_some()
                            || !output.line_parts.is_empty()
                            || output.count_keys.is_some()
                        {
                            self.analysis.error(
                                "invalid_line_fallback",
                                id,
                                "use whole-line selection to a staged file, candidate or scoped artifact",
                            );
                        }
                        self.check_output_value(fallback.disabled_by, Type::Bool, &update_scope);
                        self.check_output_value(fallback.keep, Type::Bool, &update_scope);
                    }
                    if let Some(limit) = output.stdout_frame_max_bytes
                        && (!(1..=crate::model::STDOUT_FRAME_LIMIT).contains(&limit)
                            || !line.as_ref().is_some_and(|line| line.boundary.is_none())
                            || !output.stdout
                            || output.path.is_some()
                            || output.accept.is_some()
                            || output.line_counts.is_some()
                            || output.count_keys.is_some()
                            || !output.keep_line.is_some_and(|keep| {
                                self.graph.nodes.get(&keep) == Some(&Node::Bool { value: true })
                            }))
                    {
                        self.analysis.error(
                            "invalid_stdout_frames",
                            id,
                            "publish one bounded response per LF-delimited input line to stdout without an EOF acceptance condition",
                        );
                    }
                    let block_output = output.copy_input || output.encode_layout.is_some();
                    if (output.copy_input && output.encode_layout.is_some())
                        || block_output != block.is_some()
                        || (!block_output
                            && (output.copy_prefix.is_some() || output.copy_suffix.is_some()))
                        || (block_output
                            && (output.stdout
                                || output.stdout_on_dash
                                || !output.on_byte.is_empty()
                                || output.validation.is_some()))
                    {
                        self.analysis.error(
                            "invalid_block_copy",
                            id,
                            "choose one block output mode to a file or a candidate",
                        );
                    }
                    if let Some(layout) = output.encode_layout
                        && let Some(width) = self.binary_frame_width(id, layout)
                    {
                        if width as usize > BYTE_LIMIT {
                            self.analysis.error(
                                "invalid_block_width",
                                id,
                                format!(
                                    "give the encoded frame a width of at most {BYTE_LIMIT} bytes"
                                ),
                            );
                        }
                        if let Some(layouts) = self.binary_layout(id, layout, scope, true)
                            && input_ty != Type::Record(layouts.record)
                        {
                            self.analysis.error("invalid_block_encoding", id,
                                "encode blocks from a decoded input of the output layout's nominal record type");
                        }
                    }
                    if !output.prefix_patch.is_empty()
                        && (!block_output || output.copy_prefix.is_none())
                    {
                        self.analysis.error(
                            "invalid_block_prefix_patch",
                            id,
                            "patch a reserved prefix of staged block output",
                        );
                    }
                    if !output.suffix_patch.is_empty()
                        && (!block_output || output.copy_suffix.is_none())
                    {
                        self.analysis.error(
                            "invalid_block_suffix_patch",
                            id,
                            "patch a reserved suffix of staged block output",
                        );
                    }
                    for buffer in [output.copy_prefix, output.copy_suffix]
                        .into_iter()
                        .flatten()
                    {
                        self.expect_buffer(id, buffer, scope);
                    }
                    self.check_fold_destination(
                        id,
                        output.destination(),
                        "invalid_fold_destination",
                        scope,
                    );
                    if until.is_some() {
                        self.analysis.error(
                            "invalid_fold_output",
                            id,
                            "a streaming replacement reads through the end of the input",
                        );
                    }
                    if let Some(counts) = &output.count_keys {
                        if line.is_none()
                            || output.line_range.is_some() == counts.group_by.is_some()
                            || output.line_splice.is_some()
                            || output.line_view.is_some()
                            || !output.line_parts.is_empty()
                            || output.line_counts.is_some()
                            || !(1..=crate::model::LINE_KEY_LIMIT).contains(&counts.max_keys)
                            || !(1..=BYTE_LIMIT).contains(&(counts.max_key_bytes as usize))
                            || counts.key == counts.count
                            || counts.parts.is_empty()
                        {
                            self.analysis.error(
                                "invalid_line_key_counts",
                                id,
                                "count keys from a line range or a read-only byte view and render a key and count",
                            );
                        }
                        if let Some(group_by) = counts.group_by {
                            self.check_output_value(group_by, Type::ByteView, &update_scope);
                        }
                        let mut render_scope = Scope::new(scope.module);
                        self.check_read_parameter(
                            counts.key,
                            Type::ByteView,
                            "invalid_line_key_counts",
                            &mut render_scope,
                        );
                        self.check_read_parameter(
                            counts.count,
                            Type::Size,
                            "invalid_line_key_counts",
                            &mut render_scope,
                        );
                        self.check_line_parts(id, &counts.parts, false, &render_scope);
                    }
                    if let Some(splice) = &output.line_splice
                        && (output.line_range.is_some()
                            || splice.replacement.len() > crate::model::LINE_REPLACEMENT_LIMIT)
                    {
                        self.analysis.error(
                            "invalid_line_splice",
                            id,
                            format!(
                                "use a single line splice with at most {} replacement bytes",
                                crate::model::LINE_REPLACEMENT_LIMIT,
                            ),
                        );
                    }
                    if let Some(view) = output.line_view {
                        if output.line_extent().is_some() {
                            self.analysis.error(
                                "invalid_line_view",
                                view,
                                "use either one borrowed line view or one explicit range or splice",
                            );
                        }
                        self.check_output_value(view, Type::ByteView, &update_scope);
                        if !self.view_derives_from(view, input) {
                            self.analysis.error(
                                "invalid_line_view_origin",
                                view,
                                "select a view derived from the current line",
                            );
                        }
                    }
                    if !output.line_parts.is_empty() {
                        self.check_line_parts(
                            id,
                            &output.line_parts,
                            output.line_extent().is_some() || output.line_view.is_some(),
                            &update_scope,
                        );
                    }
                    match (line.is_some(), output.keep_line) {
                        (true, Some(keep))
                            if output.on_byte.is_empty()
                                && output.on_end.is_empty()
                                && output.validation.is_none() =>
                        {
                            self.check_output_value(keep, Type::Bool, &update_scope);
                            if let Some(condition) =
                                output.line_splice.as_ref().and_then(|splice| splice.when)
                            {
                                self.check_output_value(condition, Type::Bool, &update_scope);
                            }
                            if let Some(range) = output.line_extent() {
                                for end in [range.start, range.end] {
                                    self.check_output_value(end, Type::Size, &update_scope);
                                }
                            }
                        }
                        (false, None) if output.line_extent().is_some() || output.line_view.is_some()
                            || !output.line_parts.is_empty() => self.analysis.error(
                            "invalid_line_range",
                            id,
                            "a line range needs a line selection",
                        ),
                        (true, _) | (false, Some(_)) => self.analysis.error(
                            "invalid_line_output",
                            id,
                            "line output needs keep_line and does not combine with byte emissions or byte validation",
                        ),
                        (false, None) => {}
                    }
                    self.check_stdout_used(
                        id,
                        output.stdout_on_dash,
                        output.stdout_used,
                        output.rejected_state,
                        scope,
                    );
                    if let Some(counts) = &output.line_counts
                        && (line.is_none()
                            || counts.kept == counts.skipped
                            || [counts.kept, counts.skipped].iter().any(|binding| {
                                !matches!(
                                    scope.bindings.get(binding),
                                    Some(Binding::Scalar {
                                        ty: Type::Size,
                                        mutable: true
                                    })
                                )
                            }))
                    {
                        self.analysis.error(
                            "invalid_line_counts",
                            id,
                            "line counts need two distinct mutable size bindings outside the fold",
                        );
                    }
                    if let Some(observed) = output.rejected_state
                        && ((output.reject_when.is_none() && output.accept.is_none())
                            || status.is_none()
                            || !valid_rejection_binding(scope, *status, observed, state_ty)
                            || output.line_counts.as_ref().is_some_and(|counts| {
                                observed == counts.kept || observed == counts.skipped
                            }))
                    {
                        let code = if line.is_none() && block.is_none() {
                            "invalid_rejected_byte_state"
                        } else {
                            "invalid_rejected_line_state"
                        };
                        self.analysis.error(
                            code,
                            id,
                            "use a rejection condition, a status and a distinct mutable variable of the fold's state type",
                        );
                    }
                    if let Some(validation) = &output.validation {
                        self.file_validation(input, validation, scope);
                    }
                    self.check_emissions(id, &output.on_byte, &update_scope);
                    for binding in row_bindings.iter().flatten() {
                        update_scope.bindings.remove(binding);
                    }
                    self.check_copy_patch(id, "prefix", &output.prefix_patch, &update_scope);
                    self.check_copy_patch(id, "suffix", &output.suffix_patch, &update_scope);
                    self.check_emissions(id, &output.on_end, &update_scope);
                    for predicate in [output.reject_when, output.accept].into_iter().flatten() {
                        self.check_output_value(predicate, Type::Bool, &update_scope);
                    }
                }
                if let Some(until) = until {
                    for binding in row_bindings.iter().flatten() {
                        update_scope.bindings.remove(binding);
                    }
                    self.check_fold_stop(id, *until, &update_scope);
                }
                Some(state_ty)
            }
            Node::FoldLinePair {
                left,
                right,
                order,
                captures,
                initial,
                state,
                update,
                max_buffer_bytes,
                max_line_bytes,
                status,
                outcome,
                output,
                until,
            } => {
                self.check_fold_limits(id, *status, *max_buffer_bytes, scope);
                if *max_line_bytes as usize > BYTE_LIMIT {
                    self.analysis
                        .error("invalid_line_fold", id, "use bounded line views");
                }
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                if let Some(outcome) = outcome {
                    self.check_paired_outcome(id, outcome, state_ty, order.is_some(), scope);
                    if status.is_some() {
                        self.analysis.error(
                            "invalid_paired_line_outcome",
                            id,
                            "select either a typed outcome or a scalar status",
                        );
                    }
                }
                self.expect(*initial, state_ty, scope);
                let mut row =
                    self.fold_scope(*state, state_ty, left.binding, Type::ByteView, scope);
                self.check_read_parameter(
                    right.binding,
                    Type::ByteView,
                    "invalid_line_binding",
                    &mut row,
                );
                for input in [left, right] {
                    self.expect(input.path, Type::Path, scope);
                    for binding in [Some(input.present), input.terminated]
                        .into_iter()
                        .flatten()
                    {
                        self.check_read_parameter(
                            binding,
                            Type::Bool,
                            "invalid_line_binding",
                            &mut row,
                        );
                    }
                }
                for previous in [left.previous.as_ref(), right.previous.as_ref()]
                    .into_iter()
                    .flatten()
                {
                    self.check_line_history(previous, &mut row);
                }
                for input in [left, right] {
                    self.check_paired_projection(input, *state, &mut row);
                }
                if let Some(order) = order {
                    if left.advance.is_some() || right.advance.is_some() {
                        self.analysis.error(
                            "invalid_paired_line_order",
                            id,
                            "select either ordered keys or explicit input advancement",
                        );
                    }
                    self.check_paired_order(id, order, &mut row);
                }
                let mut captured_scope = Scope::new(scope.module);
                self.check_line_captures(captures, scope, &mut captured_scope);
                row.bindings.extend(
                    captured_scope
                        .bindings
                        .iter()
                        .map(|(&id, &binding)| (id, binding)),
                );
                self.check_fold_update(id, *update, state_ty, &row);
                for choice in [left.advance, right.advance].into_iter().flatten() {
                    self.check_output_value(choice, Type::Bool, &row);
                }
                if let Some(output) = output {
                    self.check_fold_destination(
                        id,
                        output.destination(),
                        "invalid_output_destination",
                        scope,
                    );
                    self.check_stdout_used(
                        id,
                        output.stdout_on_dash,
                        output.stdout_used,
                        output.rejected_state,
                        scope,
                    );
                    let selects_raw = output.keep_left.is_some() || output.keep_right.is_some();
                    if selects_raw == output.render.is_some() {
                        self.analysis.error(
                            "invalid_line_output",
                            id,
                            "select the original rows to emit or specify one composed output record",
                        );
                    }
                    if let Some(render) = &output.render {
                        self.check_output_value(render.when, Type::Bool, &row);
                        self.check_line_parts(id, &render.parts, false, &row);
                    }
                    if let Some(observed) = output.rejected_state
                        && (output.reject_when.is_none()
                            || (status.is_none() && outcome.is_none())
                            || !valid_rejection_binding(scope, *status, observed, state_ty))
                    {
                        self.analysis.error("invalid_rejected_line_state", id,
                            "use a distinct mutable state binding, a rejection condition, and a status or typed outcome");
                    }
                    for condition in [output.keep_left, output.keep_right, output.reject_when]
                        .into_iter()
                        .flatten()
                    {
                        self.check_output_value(condition, Type::Bool, &row);
                    }
                }
                if let Some(until) = until {
                    if output.is_some() {
                        self.analysis.error(
                            "invalid_fold_output",
                            id,
                            "a streaming replacement reads through the end of both inputs",
                        );
                    }
                    captured_scope.bindings.insert(*state, row.bindings[state]);
                    self.check_fold_stop(id, *until, &captured_scope);
                }
                Some(
                    outcome
                        .as_ref()
                        .map_or(state_ty, |outcome| Type::Sum(outcome.sum)),
                )
            }
            Node::IfValue {
                condition,
                when_true,
                when_false,
                returns,
            } => {
                if !(returns.is_native_scalar()
                    || returns.is_read_only_borrow()
                    || matches!(
                        returns,
                        Type::Path
                            | Type::OwnedBytes
                            | Type::OwnedArtifact
                            | Type::Record(_)
                            | Type::Sum(_)
                    ))
                {
                    self.analysis.error(
                        "invalid_branch_result",
                        id,
                        "return a supported value of the same type from both branches",
                    );
                }
                self.expect(*condition, Type::Bool, scope);
                self.expect(*when_true, *returns, scope);
                self.expect(*when_false, *returns, scope);
                Some(*returns)
            }
            Node::IntegerDivision {
                dividend,
                divisor,
                otherwise,
                ty,
                ..
            } => {
                if ty.integer_width().is_none() {
                    self.analysis.error(
                        "invalid_integer_division_type",
                        id,
                        "divide signed i32, signed i64, or unsigned size values",
                    );
                }
                for &value in [dividend, divisor, otherwise] {
                    self.expect(value, *ty, scope);
                }
                Some(*ty)
            }
            Node::Binary { op, left, right } => {
                self.expect(*left, op.operand(), scope);
                self.expect(*right, op.operand(), scope);
                Some(op.result())
            }
            Node::Call { function, args } => self.call(id, *function, args, scope),
            Node::UnsafeCCall {
                import,
                args,
                scope: resource_scope,
            } => self.call_c(id, *import, args, *resource_scope, scope),
            Node::Hole { ty } => {
                let (bindings, functions) = self.functions.as_ref().map_or_else(
                    || (Vec::new(), Vec::new()),
                    |candidates| {
                        let bindings = scope
                            .bindings
                            .iter()
                            .filter_map(|(&id, binding)| match binding {
                                Binding::Scalar { ty: candidate, .. } if candidate == ty => {
                                    Some(id)
                                }
                                _ => None,
                            })
                            .collect();
                        let functions = candidates
                            .returning(*ty)
                            .iter()
                            .copied()
                            .filter(|&id| self.can_call(scope.module, id))
                            .collect();
                        (bindings, functions)
                    },
                );
                self.analysis.holes.push(Hole {
                    node: id,
                    ty: *ty,
                    bindings,
                    functions,
                });
                Some(*ty)
            }
            _ => unreachable!("containment was validated"),
        }
    }

    fn call_c(
        &mut self,
        id: Id,
        import: Id,
        args: &[Id],
        resource_scope: Option<Id>,
        scope: &Scope,
    ) -> Option<Type> {
        let Some(Node::CImport {
            signature,
            result,
            borrow,
            invalidates,
            ..
        }) = self.graph.nodes.get(&import)
        else {
            self.analysis.error(
                "invalid_c_import",
                id,
                format!("expected a C import declaration at {import}"),
            );
            for &arg in args {
                self.expression(arg, scope);
            }
            return None;
        };
        self.c_resource_scope(id, *borrow, resource_scope, scope);
        self.check_resource_invalidation(id, scope, |resource| {
            invalidates.contains(&resource).then_some(id)
        });
        self.c_arguments(id, args, &signature.params, scope);
        Some(result.as_ref().map_or_else(
            || signature.returns.graph_type(),
            |result| Type::Record(result.record),
        ))
    }

    fn c_resource_scope(
        &mut self,
        id: Id,
        borrow: Option<CResourceBorrow>,
        resource_scope: Option<Id>,
        scope: &Scope,
    ) {
        let compatible_scope = match (borrow, resource_scope) {
            (None, None) => true,
            (Some(borrow), Some(owner)) => scope.resources.get(&owner) == Some(&borrow.resource),
            _ => false,
        };
        if !compatible_scope {
            self.analysis.error(
                "invalid_c_resource_scope",
                id,
                "use the matching resource inside its active scope",
            );
        }
    }

    fn check_resource_invalidation(
        &mut self,
        id: Id,
        scope: &Scope,
        mut invalidates: impl FnMut(Id) -> Option<Id>,
    ) {
        for (&owner, &resource) in &scope.resources {
            if let Some(operation) = invalidates(resource) {
                let mut diagnostic = Diagnostic::new(
                    "active_c_resource_invalidated",
                    id,
                    "perform the invalidating call after the matching resource scope closes",
                );
                diagnostic.resource_invalidation = Some(crate::diagnostic::ResourceInvalidation {
                    resource,
                    scope: owner,
                    operation,
                });
                self.analysis.diagnostics.push(diagnostic);
            }
        }
    }

    fn c_arguments(&mut self, id: Id, args: &[Id], params: &[CAbiType], scope: &Scope) {
        if args.len() != params.len() {
            self.analysis.error(
                "arity_mismatch",
                id,
                format!("expected {} C arguments, got {}", params.len(), args.len()),
            );
        }
        for (index, &arg) in args.iter().enumerate() {
            if let Some(ty) = params.get(index) {
                self.expect(arg, ty.graph_type(), scope);
            } else {
                self.expression(arg, scope);
            }
        }
    }

    fn check_owned_use(&mut self, id: Id, ty: Type) {
        if !self.graph.result_owns_storage(ty) || self.owned_value_use(id, ty).is_some() {
            return;
        }
        let (code, message) = match ty {
            Type::OwnedArtifact => (
                "unbound_owned_artifact",
                "receive the owned artifact in with_artifact_value or return it to the caller",
            ),
            Type::OwnedBytes => (
                "unbound_owned_bytes",
                "receive an owned byte value in with_bytes or return it to the caller",
            ),
            Type::Sum(_) => (
                "unbound_owned_outcome",
                "receive the resource-owning outcome in match_sum or return ownership to the caller",
            ),
            _ => unreachable!("only owned storage requires a consuming operation"),
        };
        self.analysis.error(code, id, message);
    }

    fn call(
        &mut self,
        id: Id,
        function: Id,
        args: &crate::model::CallArguments,
        scope: &Scope,
    ) -> Option<Type> {
        let Some(Node::Function {
            params, returns, ..
        }) = self.graph.nodes.get(&function)
        else {
            self.analysis.error(
                "invalid_callee",
                id,
                format!("callee {function} must be a function"),
            );
            for arg in args.values() {
                self.expression(arg, scope);
            }
            return None;
        };
        let call = args.invocation(params).expect("validated call bindings");
        let args = &call.arguments;
        self.check_owned_use(id, *returns);
        if !scope.resources.is_empty() {
            let effects = EffectIndex::of(self.graph, false);
            self.check_resource_invalidation(id, scope, |resource| {
                effects.resource_invalidation(function, resource)
            });
        }
        if !self.can_call(scope.module, function) {
            let module = self.memberships[&function].module;
            self.analysis.error(
                "private_callee",
                id,
                format!("function {function} is private to module {module}"),
            );
        }
        if args.len() != params.len() {
            self.analysis.error(
                "arity_mismatch",
                id,
                format!("expected {} arguments, got {}", params.len(), args.len()),
            );
        }
        let mut artifact_outputs = BTreeSet::new();
        for (index, &arg) in args.iter().enumerate() {
            if let Some(param) = params.get(index) {
                let Node::Parameter { ty, .. } = self.graph.nodes[param] else {
                    unreachable!("containment was validated")
                };
                if ty == Type::ArtifactOutput
                    && let Node::ArtifactBorrow {
                        artifact,
                        writable: true,
                    } = self.graph.nodes[&arg]
                    && !artifact_outputs.insert(artifact)
                {
                    self.analysis.error(
                        "aliased_artifact_outputs",
                        arg,
                        "lend a writer to at most one output parameter of the same call",
                    );
                }
                self.expect(arg, ty, scope);
            } else {
                self.expression(arg, scope);
            }
        }
        Some(*returns)
    }

    fn can_call(&self, caller_module: Option<Id>, function: Id) -> bool {
        can_call(&self.memberships, caller_module, function)
    }
}

#[cfg(test)]
mod analysis_reuse_tests {
    use super::*;

    #[test]
    fn metadata_changes_keep_analysis_but_structure_changes_do_not() {
        let graph = Graph::default();
        let mut next = graph.clone();
        let checked = CheckedGraph::new(&graph).unwrap();
        next.revision += 1;
        let shared = validate_structure(&next).unwrap();
        assert!(Arc::ptr_eq(&checked.analysis, &shared));

        next.entry = Some(Id(1));
        let failure = validate_structure(&next).unwrap_err();
        assert_eq!(failure.diagnostics[0].code, "invalid_entry");
        next.entry = graph.entry;
        next.format += 1;
        let failure = validate_structure(&next).unwrap_err();
        assert_eq!(failure.diagnostics[0].code, "unsupported_format");
        next.format = graph.format;
        next.next_id += 1;
        let changed = validate_structure(&next).unwrap();
        assert!(!Arc::ptr_eq(&checked.analysis, &changed));
        next.next_id = graph.next_id;
        next.nodes.insert(Id(1), Node::I32 { value: 0 });
        let failure = validate_structure(&next).unwrap_err();
        assert_eq!(failure.diagnostics[0].code, "invalid_id_sequence");
        assert!(Arc::ptr_eq(
            &checked.analysis,
            &validate_structure(&graph).unwrap()
        ));
        assert!(graph.nodes.is_empty());
    }
}
