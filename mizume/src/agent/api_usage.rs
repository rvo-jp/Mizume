mod file_proofs;

use crate::{
    check::{example_target_matches, return_value_compatible},
    effects::{Effect, EffectIndex, FilePolicyResult, assess_call_file_policy},
    kernel::{Kernel, Outcome, failure},
    model::{
        BooleanCondition, FileEffect, FileEffectPolicy, FilePermission, Graph, Id, Input, Literal,
        Membership, Node, ReturnValue, Type,
    },
    native,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct ParameterBudget(usize);

impl Default for ParameterBudget {
    fn default() -> Self {
        Self(2 * 1024)
    }
}

impl ParameterBudget {
    pub(super) fn project(&mut self, graph: &Graph, params: &[Id]) -> Option<Vec<Value>> {
        let mut bytes = b",\"parameters\":[]".len();
        if bytes > self.0 {
            return None;
        }
        let mut parameters = Vec::new();
        for id in params {
            let Node::Parameter { name, ty, role } = &graph.nodes[id] else {
                unreachable!("a committed function has only parameter nodes in params");
            };
            if name.len() > self.0 - bytes {
                return None;
            }
            let mut parameter = json!({"name":name,"type":ty});
            if let Some(role) = role {
                parameter["role"] = json!(role);
            }
            bytes += parameter.to_string().len() + usize::from(!parameters.is_empty());
            if bytes > self.0 {
                return None;
            }
            parameters.push(parameter);
        }
        self.0 -= bytes;
        Some(parameters)
    }
}

const MAX_REQUIREMENTS: usize = 4;
const STATEMENT_LIMIT: usize = 480;
const STATEMENT_BUDGET: usize = 4 * 1024;
pub(super) const MIN_CASES: usize = 2;
pub(super) const MAX_CASES: usize = 8;
pub(super) const EXAMPLE_QUERY_DESCRIPTION: &str = "Compare direct saved examples at exact typed inputs, including output buffer initial bytes. Use from_requirement to reuse a saved input and its expected result. With all_of, give distinct inputs of the same signature. Substitution and path examples are excluded.";

pub(super) const MAX_CALL_PARAMETERS: usize = 32;
pub(super) const MAX_CALL_PERMISSIONS: usize = MAX_CALL_PARAMETERS * 2 + 2;
const CALL_SAMPLES: usize = 4;
const MAX_CALL_CONDITIONS: usize = 16;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct CallContext {
    #[schemars(length(max = MAX_CALL_PARAMETERS))]
    parameters: Option<Vec<Type>>,
    returns: Option<Type>,
    #[schemars(schema_with = "call_permissions_schema")]
    allowed_file_effects: Vec<FilePermission>,
    #[serde(default)]
    #[schemars(schema_with = "call_conditions_schema")]
    when: Vec<BooleanCondition>,
    #[serde(default)]
    require_retained: bool,
}

fn call_permissions_schema(generator: &mut schemars::SchemaGenerator) -> schemars::Schema {
    let permission = call_selector_schema::<FilePermission>(generator);
    schemars::json_schema!({"type":"array", "items":permission, "maxItems":MAX_CALL_PERMISSIONS, "uniqueItems":true})
}

fn call_conditions_schema(generator: &mut schemars::SchemaGenerator) -> schemars::Schema {
    let condition = call_selector_schema::<BooleanCondition>(generator);
    schemars::json_schema!({"type":"array", "items":condition, "maxItems":MAX_CALL_CONDITIONS})
}

fn call_selector_schema<T: schemars::JsonSchema>(
    generator: &mut schemars::SchemaGenerator,
) -> Value {
    let mut schema = T::json_schema(generator).to_value();
    let alternatives = schema["anyOf"]
        .as_array_mut()
        .expect("argument selector alternatives");
    alternatives.retain(|choice| choice["properties"].get("parameter").is_none());
    for choice in alternatives {
        if let Some(argument) = choice
            .get_mut("properties")
            .and_then(|properties| properties.get_mut("argument"))
        {
            argument["maximum"] = json!(MAX_CALL_PARAMETERS - 1);
        }
    }
    schema
}

impl CallContext {
    fn validate(&self, graph: &Graph) -> Outcome<()> {
        if self
            .parameters
            .as_ref()
            .is_some_and(|types| types.len() > MAX_CALL_PARAMETERS)
            || self.allowed_file_effects.len() > MAX_CALL_PERMISSIONS
        {
            return Err(failure(
                "invalid_call_policy",
                None,
                format!(
                    "select at most {MAX_CALL_PARAMETERS} parameters and {MAX_CALL_PERMISSIONS} permissions"
                ),
            ));
        }
        let mut distinct = BTreeSet::new();
        for &permission in &self.allowed_file_effects {
            if !distinct.insert(permission) {
                return Err(failure(
                    "invalid_call_policy",
                    None,
                    "select each file permission once",
                ));
            }
            if matches!(permission, FilePermission::Parameter { .. }) {
                return Err(failure(
                    "invalid_call_policy",
                    None,
                    "select file permissions by parameter role or zero-based argument position for for_call",
                ));
            }
            if let Some(role) = permission.invalid_role(graph) {
                return Err(failure(
                    "invalid_call_policy",
                    role,
                    "select a declared path parameter role",
                ));
            }
            if let FilePermission::Argument { argument, .. } = permission
                && !self.accepts_argument_type(argument, Type::Path)
            {
                return Err(failure(
                    "invalid_call_policy",
                    None,
                    format!("permission argument {argument} must index a path parameter"),
                ));
            }
        }
        if self.when.len() > MAX_CALL_CONDITIONS {
            return Err(failure(
                "invalid_call_policy",
                None,
                format!("specify at most {MAX_CALL_CONDITIONS} Boolean input conditions"),
            ));
        }
        for &condition in &self.when {
            if matches!(condition, BooleanCondition::Parameter { .. }) {
                return Err(failure(
                    "invalid_call_policy",
                    None,
                    "select Boolean inputs by parameter role or zero-based argument position",
                ));
            }
            if let Some(role) = condition.invalid_role(graph) {
                return Err(failure(
                    "invalid_call_policy",
                    role,
                    "select a declared Boolean parameter role",
                ));
            }
            if let BooleanCondition::Argument { argument, .. } = condition
                && !self.accepts_argument_type(argument, Type::Bool)
            {
                return Err(failure(
                    "invalid_call_policy",
                    None,
                    format!("condition argument {argument} must index a Boolean parameter"),
                ));
            }
        }
        Ok(())
    }

    fn accepts_argument_type(&self, argument: u32, expected: Type) -> bool {
        (argument as usize) < MAX_CALL_PARAMETERS
            && self
                .parameters
                .as_ref()
                .is_none_or(|types| types.get(argument as usize) == Some(&expected))
    }

    fn matches_signature(&self, graph: &Graph, params: &[Id], returns: Type) -> bool {
        self.returns.is_none_or(|wanted| wanted == returns)
            && self.parameters.as_ref().is_none_or(|wanted| {
                params
                    .iter()
                    .map(|id| {
                        graph.nodes[id]
                            .declared_type()
                            .expect("a committed function references typed parameters")
                    })
                    .eq(wanted.iter().copied())
            })
    }

    fn known_inputs(&self, graph: &Graph, params: &[Id]) -> Option<Vec<(Id, bool)>> {
        let mut known = BTreeMap::new();
        for &condition in &self.when {
            let (_, parameter, equals) = condition.for_parameters(graph, params)?;
            if known
                .insert(parameter, equals)
                .is_some_and(|prior| prior != equals)
            {
                return None;
            }
        }
        Some(known.into_iter().collect())
    }

    fn entry(
        &self,
        graph: &Graph,
        id: Id,
        module: Id,
        file_policy: Option<file_proofs::Scope>,
        parameter_budget: &mut ParameterBudget,
    ) -> Value {
        let Node::Function {
            name,
            params,
            returns,
            ..
        } = &graph.nodes[&id]
        else {
            unreachable!("call compatibility selects SPG functions");
        };
        let mut entry = json!({"id":id,"module":module});
        if name.len() <= 160 {
            entry["name"] = json!(name);
        } else {
            entry["name_omitted"] = json!(true);
        }
        if self.returns.is_none() {
            entry["returns"] = json!(returns);
        }
        if let Some(index) = graph.result_borrow_parameter(id) {
            entry["result_borrows_argument"] = json!(index);
        }
        if self.parameters.is_none() {
            if let Some(parameters) = parameter_budget.project(graph, params) {
                entry["parameters"] = json!(parameters);
            } else {
                entry["parameter_count"] = json!(params.len());
            }
        }
        if let Some(scope) = file_policy {
            entry["file_contract"] = json!(scope.requirement);
            entry["file_policy_evidence"] = json!(scope.evidence(graph));
            let Node::Module { name, .. } = &graph.nodes[&module] else {
                unreachable!("membership references a module");
            };
            if name.len() <= 160 {
                entry["module_name"] = json!(name);
            }
        }
        entry
    }
}

#[derive(Default, Serialize)]
struct CallCoverage {
    compatible: usize,
    incompatible_signature: usize,
    forbidden_file_effect: usize,
    unknown_file_effect: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    missing_retained_file_policy: Option<usize>,
}

pub(super) fn call_compatibility(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    entries: Vec<Id>,
    context: CallContext,
) -> Outcome<Value> {
    context.validate(graph)?;
    let needs_paths = context
        .allowed_file_effects
        .iter()
        .any(|permission| !matches!(permission, FilePermission::Any(_)));
    let mut proofs = context
        .require_retained
        .then(|| file_proofs::Proofs::collect(graph, &context.allowed_file_effects, &context.when));
    let needs_paths = needs_paths || proofs.as_ref().is_some_and(|proofs| proofs.needs_paths);
    let mut effects = None;
    let mut coverage = CallCoverage {
        missing_retained_file_policy: context.require_retained.then_some(0),
        ..CallCoverage::default()
    };
    let mut compatible = Vec::new();
    let mut forbidden = Vec::new();
    let mut unknown = Vec::new();
    let mut parameter_budget = ParameterBudget::default();
    for id in entries {
        let Node::Function {
            params, returns, ..
        } = &graph.nodes[&id]
        else {
            unreachable!("call compatibility selects SPG functions");
        };
        if !context.matches_signature(graph, params, *returns) {
            coverage.incompatible_signature += 1;
            continue;
        }
        let Some(allowed) = context
            .allowed_file_effects
            .iter()
            .map(|permission| permission.for_parameters(graph, params))
            .collect::<Option<BTreeSet<_>>>()
        else {
            coverage.incompatible_signature += 1;
            continue;
        };
        let Some(known) = context.known_inputs(graph, params) else {
            coverage.incompatible_signature += 1;
            continue;
        };
        let index = effects.get_or_insert_with(|| EffectIndex::of(graph, needs_paths));
        let module = memberships[&id].module;
        let mut file_policy = None;
        if let Some(proofs) = &mut proofs {
            match proofs.find(graph, index, id, module)? {
                file_proofs::Verdict::Checked(scope) => file_policy = Some(scope),
                file_proofs::Verdict::Pending(scope, pending) => {
                    coverage.unknown_file_effect += 1;
                    if unknown.len() < CALL_SAMPLES {
                        let mut item =
                            context.entry(graph, id, module, Some(scope), &mut parameter_budget);
                        item["reason"] = json!("pending_retained_file_policy");
                        item["pending"] = json!(pending);
                        unknown.push(item);
                    }
                    continue;
                }
                file_proofs::Verdict::Absent => {
                    *coverage
                        .missing_retained_file_policy
                        .as_mut()
                        .expect("count proof gaps") += 1;
                    continue;
                }
            }
        }
        match assess_call_file_policy(graph, index, id, known, &allowed) {
            FilePolicyResult::Satisfied => {
                coverage.compatible += 1;
                if compatible.len() < CALL_SAMPLES {
                    compatible.push(context.entry(
                        graph,
                        id,
                        module,
                        file_policy,
                        &mut parameter_budget,
                    ));
                }
            }
            FilePolicyResult::Violated(evidence) => {
                coverage.forbidden_file_effect += 1;
                if forbidden.len() < CALL_SAMPLES {
                    let mut item = json!(evidence);
                    if let Some(parameter) = evidence.parameter {
                        let argument = params.iter().position(|&id| id == parameter).expect(
                            "file policy origins refer to the selected function's parameters",
                        );
                        item["argument"] = json!(argument);
                    }
                    forbidden.push(item);
                }
            }
            FilePolicyResult::Unknown {
                witness,
                effect,
                reason,
            } => {
                coverage.unknown_file_effect += 1;
                if unknown.len() < CALL_SAMPLES {
                    let mut item = json!({"id":id,"reason":reason,"witness":witness});
                    if let Some(effect) = effect {
                        item["effect"] = json!(effect);
                    }
                    unknown.push(item);
                }
            }
        }
    }
    let mut result = match (coverage.compatible, coverage.unknown_file_effect) {
        (2.., _) => json!({"status":"ambiguous","compatible":compatible}),
        (_, 1..) => json!({"status":"unknown","compatible":compatible,"unknown":unknown}),
        (1, 0) => {
            json!({"status":"unique","entry":compatible.pop().expect("one compatible entry")})
        }
        (0, 0) => json!({"status":"no_match","forbidden":forbidden}),
    };
    result["coverage"] = json!(coverage);
    result["revision"] = json!(graph.revision);
    Ok(result)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum ExampleCase {
    Values {
        inputs: Vec<Literal>,
        expected_result: Literal,
    },
    Reference {
        from_requirement: Id,
        expected_result: Option<ReturnValue>,
    },
}

impl ExampleCase {
    fn resolve(self, graph: &Graph) -> Outcome<ResolvedCase> {
        match self {
            Self::Values {
                inputs,
                expected_result,
            } => Ok(ResolvedCase {
                inputs: inputs
                    .into_iter()
                    .map(|value| Input::from(ReturnValue::Scalar(value)))
                    .collect(),
                expected: ReturnValue::Scalar(expected_result),
            }),
            Self::Reference {
                from_requirement,
                expected_result,
            } => match graph.nodes.get(&from_requirement) {
                Some(Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(expected),
                    substitute: None,
                    ..
                }) if targets.len() == 1
                    && inputs.iter().all(|input| !matches!(input, Input::Path(_))) =>
                {
                    let result = expected_result.unwrap_or_else(|| expected.clone());
                    if result.ty() != expected.ty() || !return_value_compatible(graph, &result) {
                        return Err(failure(
                            "invalid_case_result",
                            from_requirement,
                            "the requested result needs the saved example's result type and valid fields",
                        ));
                    }
                    Ok(ResolvedCase {
                        inputs: inputs.clone(),
                        expected: result,
                    })
                }
                _ => Err(failure(
                    "invalid_case_source",
                    from_requirement,
                    "select a direct saved return example without path inputs",
                )),
            },
        }
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum ExampleQuery {
    Single(ExampleCase),
    All {
        #[schemars(length(min = MIN_CASES, max = MAX_CASES))]
        all_of: Vec<ExampleCase>,
    },
}

struct ResolvedCase {
    inputs: Vec<Input>,
    expected: ReturnValue,
}

impl ResolvedCase {
    fn compare(&self, graph: &Graph, inputs: &[Input], result: &ReturnValue) -> Option<bool> {
        if !same_arguments(graph, &self.inputs, inputs) {
            return None;
        }
        compare_observations(
            std::iter::once(compare_returns(&self.expected, result))
                .chain(compare_outputs(&self.inputs, inputs)),
        )
    }
}

impl ExampleQuery {
    fn resolve(self, graph: &Graph) -> Outcome<Vec<ResolvedCase>> {
        let cases = match self {
            Self::Single(case) => return Ok(vec![case.resolve(graph)?]),
            Self::All { all_of } if (MIN_CASES..=MAX_CASES).contains(&all_of.len()) => all_of,
            Self::All { .. } => {
                return Err(failure(
                    "invalid_case_count",
                    None,
                    format!("give {MIN_CASES} to {MAX_CASES} cases in all_of"),
                ));
            }
        };
        let cases: Vec<_> = cases
            .into_iter()
            .map(|case| case.resolve(graph))
            .collect::<Outcome<_>>()?;
        let first = &cases[0];
        for (index, case) in cases.iter().enumerate().skip(1) {
            if case.expected.ty() != first.expected.ty()
                || case
                    .inputs
                    .iter()
                    .map(Input::ty)
                    .ne(first.inputs.iter().map(Input::ty))
            {
                return Err(failure(
                    "inconsistent_case_types",
                    None,
                    format!("case {index} needs the same input and result types as case 0"),
                ));
            }
            if let Some(duplicate) = cases[..index]
                .iter()
                .position(|other| same_arguments(graph, &case.inputs, &other.inputs))
            {
                return Err(failure(
                    "duplicate_case_inputs",
                    None,
                    format!(
                        "cases {duplicate} and {index} have the same input; require their results in one saved example"
                    ),
                ));
            }
        }
        Ok(cases)
    }
}

#[derive(Serialize)]
#[serde(untagged)]
pub(super) enum MatchingExamples {
    Single { id: Id },
    All { ids: Vec<Id> },
}

impl MatchingExamples {
    pub(super) fn ids(&self) -> &[Id] {
        match self {
            Self::Single { id } => std::slice::from_ref(id),
            Self::All { ids } => ids,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case", tag = "status")]
pub(super) enum ExampleVerdict {
    Matches {
        #[serde(flatten)]
        examples: MatchingExamples,
    },
    Differs {
        id: Id,
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Conflicting {
        matching: Id,
        different: Id,
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Unrecorded {
        #[serde(skip_serializing_if = "Option::is_none")]
        case_index: Option<usize>,
    },
    Incompatible,
}

#[derive(Clone, Default)]
struct ExampleEvidence {
    matching: Option<Id>,
    different: Option<Id>,
}

impl ExampleEvidence {
    fn record(&mut self, id: Id, matches: bool) {
        let first = if matches {
            &mut self.matching
        } else {
            &mut self.different
        };
        first.get_or_insert(id);
    }
}

fn verdict(evidence: Vec<ExampleEvidence>) -> ExampleVerdict {
    let multiple = evidence.len() > 1;
    let mut matches = Vec::with_capacity(evidence.len());
    let mut different = None;
    let mut unrecorded = None;
    for (index, observation) in evidence.into_iter().enumerate() {
        let case_index = multiple.then_some(index);
        match (observation.matching, observation.different) {
            (Some(matching), Some(different)) => {
                return ExampleVerdict::Conflicting {
                    matching,
                    different,
                    case_index,
                };
            }
            (Some(id), None) => matches.push(id),
            (None, Some(id)) => {
                different.get_or_insert(ExampleVerdict::Differs { id, case_index });
            }
            (None, None) => {
                unrecorded.get_or_insert(ExampleVerdict::Unrecorded { case_index });
            }
        }
    }
    if let Some(blocking) = different.or(unrecorded) {
        return blocking;
    }
    let examples = if multiple {
        MatchingExamples::All { ids: matches }
    } else {
        MatchingExamples::Single { id: matches[0] }
    };
    ExampleVerdict::Matches { examples }
}

fn same_arguments(graph: &Graph, requested: &[Input], recorded: &[Input]) -> bool {
    requested.len() == recorded.len()
        && requested
            .iter()
            .zip(recorded)
            .all(|(input, observed)| match (input, observed) {
                (Input::Output { output }, Input::Output { output: other }) => {
                    output.initial == other.initial
                }
                _ => input.same_value(observed, graph),
            })
}

// Missing observations cannot confirm a case, but a known difference can disprove it.
fn compare_observations(checks: impl IntoIterator<Item = Option<bool>>) -> Option<bool> {
    let mut complete = true;
    for check in checks {
        match check {
            Some(true) => {}
            Some(false) => return Some(false),
            None => complete = false,
        }
    }
    complete.then_some(true)
}

fn compare_returns(expected: &ReturnValue, recorded: &ReturnValue) -> Option<bool> {
    match (expected, recorded) {
        (
            ReturnValue::Record { record, fields },
            ReturnValue::Record {
                record: other,
                fields: observed,
            },
        ) if record == other => compare_observations(fields.iter().map(|(id, value)| {
            observed
                .get(id)
                .and_then(|found| compare_returns(value, found))
        })),
        (ReturnValue::Sum(expected), ReturnValue::Sum(recorded))
            if expected.sum == recorded.sum && expected.variant == recorded.variant =>
        {
            match (expected.payload.as_deref(), recorded.payload.as_deref()) {
                (Some(expected), Some(recorded)) => compare_returns(expected, recorded),
                _ => Some(expected.payload == recorded.payload),
            }
        }
        _ => Some(expected == recorded),
    }
}

fn compare_outputs(requested: &[Input], recorded: &[Input]) -> impl Iterator<Item = Option<bool>> {
    requested
        .iter()
        .zip(recorded)
        .filter_map(|(input, observed)| match (input, observed) {
            (Input::Output { output }, Input::Output { output: other }) => output
                .expected
                .as_ref()
                .map(|expected| other.expected.as_ref().map(|found| found == expected)),
            _ => None,
        })
}

pub(super) fn compare_cases(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    entries: impl IntoIterator<Item = Id>,
    case: ExampleQuery,
) -> Outcome<BTreeMap<Id, ExampleVerdict>> {
    let cases = case.resolve(graph)?;
    let first = &cases[0];
    let mut verdicts = BTreeMap::new();
    let mut eligible = BTreeMap::new();
    for id in entries {
        if example_target_matches(graph, memberships, id, first.expected.ty(), &first.inputs) {
            eligible.insert(id, vec![ExampleEvidence::default(); cases.len()]);
        } else {
            verdicts.insert(id, ExampleVerdict::Incompatible);
        }
    }

    if !eligible.is_empty() {
        for (&id, node) in &graph.nodes {
            let Node::Requirement {
                targets,
                inputs: recorded,
                expected_result: Some(result),
                substitute: None,
                ..
            } = node
            else {
                continue;
            };
            if let [target] = targets.as_slice()
                && let Some(evidence) = eligible.get_mut(target)
            {
                for (case, observed) in cases.iter().zip(evidence) {
                    if let Some(matches) = case.compare(graph, recorded, result) {
                        observed.record(id, matches);
                    }
                }
            }
        }
    }
    verdicts.extend(
        eligible
            .into_iter()
            .map(|(id, evidence)| (id, verdict(evidence))),
    );
    Ok(verdicts)
}

fn at_case(mut receipt: Value, case_index: Option<usize>) -> Value {
    if let Some(index) = case_index {
        receipt["case_index"] = json!(index);
    }
    receipt
}

pub(super) fn select_case(
    verdicts: &BTreeMap<Id, ExampleVerdict>,
) -> Result<(Id, &MatchingExamples), Value> {
    for (id, verdict) in verdicts {
        if let ExampleVerdict::Conflicting {
            matching,
            different,
            case_index,
        } = verdict
        {
            return Err(at_case(
                json!({"status":"conflicting","export":id,"matching":matching,"different":different}),
                *case_index,
            ));
        }
    }
    for (id, verdict) in verdicts {
        if let ExampleVerdict::Unrecorded { case_index } = verdict {
            return Err(at_case(
                json!({"status":"unrecorded","export":id}),
                *case_index,
            ));
        }
    }
    let mut matching = verdicts.iter().filter_map(|(&id, verdict)| match verdict {
        ExampleVerdict::Matches { examples } => Some((id, examples)),
        _ => None,
    });
    match (matching.next(), matching.next()) {
        (None, _) => Err(json!({"status":"no_match"})),
        (Some((first, _)), Some((second, _))) => {
            Err(json!({"status":"ambiguous","exports":[first,second]}))
        }
        (Some(entry), None) => Ok(entry),
    }
}

#[derive(Default, Serialize)]
struct CaseCoverage {
    matches: usize,
    differs: usize,
    conflicting: usize,
    unrecorded: usize,
    incompatible: usize,
}

pub(super) fn decision(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    entries: impl IntoIterator<Item = Id>,
    case: ExampleQuery,
    summary: impl FnOnce(Id) -> Value,
) -> Outcome<Value> {
    let comparisons = compare_cases(graph, memberships, entries, case)?;
    let mut coverage = CaseCoverage::default();
    for verdict in comparisons.values() {
        let count = match verdict {
            ExampleVerdict::Matches { .. } => &mut coverage.matches,
            ExampleVerdict::Differs { .. } => &mut coverage.differs,
            ExampleVerdict::Conflicting { .. } => &mut coverage.conflicting,
            ExampleVerdict::Unrecorded { .. } => &mut coverage.unrecorded,
            ExampleVerdict::Incompatible => &mut coverage.incompatible,
        };
        *count += 1;
    }
    let mut result = match select_case(&comparisons) {
        Ok((id, _)) => {
            let mut parameter_budget = ParameterBudget::default();
            let mut entry =
                project_entry(graph, memberships, id, summary(id), &mut parameter_budget);
            entry["saved_example"] = json!(comparisons[&id]);
            json!({"status":"unique","entry":entry})
        }
        Err(receipt) => receipt,
    };
    result["coverage"] = json!(coverage);
    result["revision"] = json!(graph.revision);
    Ok(result)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(super) struct NativeCase {
    target: Id,
    revision: Option<u32>,
    #[schemars(description = EXAMPLE_QUERY_DESCRIPTION)]
    case: ExampleQuery,
}

pub(super) fn observe_case(kernel: &Kernel, args: NativeCase) -> Outcome<Value> {
    let graph = kernel.committed();
    kernel.require_revision(args.revision.unwrap_or(graph.revision))?;
    let cases = args.case.resolve(graph)?;
    let first = &cases[0];
    let target = args.target;
    if !example_target_matches(
        graph,
        &graph.function_memberships(),
        target,
        first.expected.ty(),
        &first.inputs,
    ) {
        return Err(failure(
            "incompatible_api_case",
            target,
            "choose a public API with matching input and result types",
        ));
    }
    let function = match graph.nodes[&target] {
        Node::CExport { function, .. } => function,
        _ => target,
    };
    let effects = EffectIndex::of(graph, false);
    if effects.has_any(
        function,
        &[
            Effect::File(FileEffect::Read),
            Effect::File(FileEffect::Write),
            Effect::ExternalCall,
            Effect::Pending,
        ],
    ) {
        let effects = effects.report(function);
        return Ok(
            json!({"revision":graph.revision,"target":target,"status":"blocked_effects","effects":effects}),
        );
    }
    let requests: Vec<_> = cases
        .iter()
        .map(|case| {
            (
                target,
                std::slice::from_ref(&target),
                case.inputs.as_slice(),
                &case.expected,
            )
        })
        .collect();
    let Some(observations) = native::probe_return_examples(graph, &requests)? else {
        return Ok(json!({"revision":graph.revision,"target":target,"status":"inconclusive"}));
    };
    if observations.len() != cases.len() {
        return Err(failure(
            "invalid_native_result",
            target,
            "expected one observation per requested case",
        ));
    }
    let observed: Vec<_> = observations.into_iter().enumerate().map(|(index, observation)| {
        let mut row = json!({"case_index":index,"status":if observation.passed {"matches"} else {"differs"}});
        if !observation.passed {
            if let Some(actual) = observation.result.actual.and_then(|result| result.scalar())
                && Some(actual) != cases[index].expected.scalar()
            {
                row["actual_result"] = json!(actual);
            }
            if let Some(output) = observation.result.outputs.iter().find(|output| output.first_difference.is_some()) {
                row["output_difference"] = json!(output);
            }
        }
        row
    }).collect();
    Ok(json!({"revision":graph.revision,"target":target,"status":"checked","cases":observed}))
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Evidence {
    Statement,
    SavedExample,
    SavedCondition,
}

struct Requirement<'a> {
    id: Id,
    statement: &'a str,
    retained: bool,
    evidence: Evidence,
    occurrences: usize,
}

impl Requirement<'_> {
    fn display_order(&self) -> (bool, bool, Id) {
        (
            self.evidence != Evidence::SavedCondition,
            !self.retained,
            self.id,
        )
    }
}

#[derive(Default)]
struct Requirements<'a> {
    groups: Vec<Requirement<'a>>,
    shared: Vec<Id>,
    omitted: bool,
}

impl<'a> Requirements<'a> {
    fn add_shared(&mut self, id: Id) {
        if self.shared.last() == Some(&id) {
            return;
        }
        if self.shared.len() < MAX_REQUIREMENTS {
            self.shared.push(id);
        } else {
            self.omitted = true;
        }
    }

    fn add(&mut self, requirement: Requirement<'a>) {
        if let Some(group) = self.groups.iter_mut().find(|group| {
            requirement.evidence == Evidence::SavedExample
                && group.evidence == Evidence::SavedExample
                && group.statement == requirement.statement
                && group.retained == requirement.retained
        }) {
            group.occurrences += 1;
        } else {
            self.groups.push(requirement);
            self.groups.sort_by_key(Requirement::display_order);
            if self.groups.len() > MAX_REQUIREMENTS {
                self.groups.pop();
                self.omitted = true;
            }
        }
    }
}

const MAX_FILE_CONTRACTS: usize = 4;
const MAX_FILE_PERMISSIONS: usize = 8;

#[derive(Default)]
struct PublicPageScope {
    targets: BTreeSet<Id>,
    parameters: BTreeSet<Id>,
}

impl PublicPageScope {
    fn on_page(
        graph: &Graph,
        memberships: &BTreeMap<Id, Membership>,
        entries: impl Iterator<Item = Id>,
    ) -> Self {
        let mut scope = Self::default();
        for id in entries {
            let Node::Function { params, .. } = &graph.nodes[&id] else {
                unreachable!("the file contract view selects public SPG functions");
            };
            scope.targets.extend([id, memberships[&id].module]);
            scope.parameters.extend(params);
        }
        scope
    }
}
#[derive(Default, Serialize)]
struct FileContracts {
    count: usize,
    items: Vec<FileContract>,
}

#[derive(Serialize)]
struct FileContract {
    id: Id,
    retained: bool,
    selected_targets: Vec<Id>,
    allowed_file_effects: Vec<FilePermission>,
    #[serde(skip_serializing_if = "Option::is_none")]
    when: Option<BooleanCondition>,
    permission_count: usize,
}

impl FileContracts {
    fn add(
        &mut self,
        id: Id,
        retained: bool,
        targets: &[Id],
        scope: &PublicPageScope,
        policy: &FileEffectPolicy,
    ) {
        let selected_targets: Vec<_> = targets
            .iter()
            .copied()
            .filter(|target| scope.targets.contains(target))
            .collect();
        if selected_targets.is_empty() {
            return;
        }
        self.count += 1;
        if self.items.len() == MAX_FILE_CONTRACTS
            && (!retained || self.items.last().is_some_and(|item| item.retained))
        {
            return;
        }
        let relevant = policy
            .permissions()
            .iter()
            .filter(|permission| match permission {
                FilePermission::Parameter { parameter, .. } => scope.parameters.contains(parameter),
                _ => true,
            });
        let when = match policy {
            FileEffectPolicy::Always(_) => None,
            FileEffectPolicy::Conditional(rule) => Some(rule.when),
        };
        self.items.push(FileContract {
            id,
            retained,
            selected_targets,
            allowed_file_effects: relevant
                .clone()
                .take(MAX_FILE_PERMISSIONS)
                .copied()
                .collect(),
            permission_count: relevant.count(),
            when,
        });
        self.items.sort_by_key(|item| (!item.retained, item.id));
        self.items.truncate(MAX_FILE_CONTRACTS);
    }
}

#[derive(Default)]
struct PageRequirements<'a> {
    direct: BTreeMap<Id, Requirements<'a>>,
    files: FileContracts,
    module_postconditions: Vec<(Id, Id)>,
    module_postcondition_count: usize,
}

fn collect_requirements<'a>(
    graph: &'a Graph,
    entries: impl IntoIterator<Item = Id>,
    public_scope: Option<&PublicPageScope>,
) -> PageRequirements<'a> {
    let mut page = PageRequirements {
        direct: entries
            .into_iter()
            .map(|id| (id, Requirements::default()))
            .collect(),
        ..PageRequirements::default()
    };
    for (&id, node) in &graph.nodes {
        let Node::Requirement {
            targets,
            statement,
            retained,
            allowed_file_effects,
            postcondition,
            ..
        } = node
        else {
            continue;
        };
        if let (Some(scope), Some(allowed)) = (public_scope, allowed_file_effects) {
            page.files.add(id, *retained, targets, scope, allowed);
        }
        let [target] = targets.as_slice() else {
            for target in targets {
                if let Some(requirements) = page.direct.get_mut(target) {
                    requirements.add_shared(id);
                }
            }
            continue;
        };
        let Some(requirements) = page.direct.get_mut(target) else {
            if postcondition.is_some()
                && public_scope.is_some_and(|scope| scope.targets.contains(target))
            {
                page.module_postcondition_count += 1;
                if page.module_postconditions.len() < MAX_REQUIREMENTS {
                    page.module_postconditions.push((id, *target));
                }
            }
            continue;
        };
        let checks = node.requirement_checks().expect("requirement node");
        let evidence = if checks.has_saved_condition() {
            Evidence::SavedCondition
        } else if checks.returns {
            Evidence::SavedExample
        } else {
            Evidence::Statement
        };
        requirements.add(Requirement {
            id,
            statement,
            retained: *retained,
            evidence,
            occurrences: 1,
        });
    }
    page
}

fn project_entry(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    id: Id,
    mut summary: Value,
    parameter_budget: &mut ParameterBudget,
) -> Value {
    let object = summary.as_object_mut().expect("summary is an object");
    object.remove("kind");
    let function = match &graph.nodes[&id] {
        Node::Function { params, .. } => {
            object.remove("exported");
            if let Some(parameters) = parameter_budget.project(graph, params) {
                object.remove("parameter_count");
                object.insert("parameters".into(), json!(parameters));
            }
            id
        }
        Node::CExport { function, .. } => *function,
        _ => unreachable!("API views include only functions and C exports"),
    };
    let module = memberships[&function].module;
    let Node::Module { name, .. } = &graph.nodes[&module] else {
        unreachable!("a function membership refers to a module");
    };
    object.insert("module".into(), json!({"id":module,"name":name}));
    summary
}

pub(super) fn project(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    roots: Vec<(Id, Value)>,
    next: Option<Id>,
    c_api: bool,
    case: Option<ExampleQuery>,
) -> Outcome<Value> {
    let entries = || roots.iter().map(|(id, _)| *id);
    let comparisons = case
        .map(|case| compare_cases(graph, memberships, entries(), case))
        .transpose()?;
    let key = if c_api { "exports" } else { "functions" };
    if roots.is_empty() {
        return Ok(json!({"revision":graph.revision,(key):[],"next_after":next}));
    }
    let requirements = if comparisons.is_some() {
        PageRequirements::default()
    } else {
        let public_scope =
            (!c_api).then(|| PublicPageScope::on_page(graph, memberships, entries()));
        collect_requirements(graph, entries(), public_scope.as_ref())
    };

    let mut parameter_budget = ParameterBudget::default();
    let mut statement_budget = STATEMENT_BUDGET;
    let entries: Vec<_> = roots
        .into_iter()
        .map(|(id, summary)| {
            let mut summary = project_entry(graph, memberships, id, summary, &mut parameter_budget);
            let object = summary.as_object_mut().expect("summary is an object");
            if let Some(comparisons) = &comparisons {
                object.insert("saved_example".into(), json!(comparisons[&id]));
                return summary;
            }
            let requirements = &requirements.direct[&id];
            if !requirements.shared.is_empty() {
                object.insert("shared_requirements".into(), json!(requirements.shared));
            }
            if requirements.omitted {
                object.insert("requirements_omitted".into(), json!(true));
            }
            let rows: Vec<_> = requirements
                .groups
                .iter()
                .map(|group| {
                    let mut row = json!({
                        "id": group.id, "retained": group.retained,
                        "evidence": group.evidence, "occurrences": group.occurrences,
                    });
                    if group.statement.len() <= STATEMENT_LIMIT {
                        let encoded = json!(group.statement);
                        let bytes = encoded.to_string().len();
                        if bytes <= statement_budget {
                            row["statement"] = encoded;
                            statement_budget -= bytes;
                            return row;
                        }
                    }
                    row["statement_omitted"] = json!(true);
                    row
                })
                .collect();
            object.insert("requirements".into(), json!(rows));
            summary
        })
        .collect();
    let mut result = json!({"revision":graph.revision,(key):entries,"next_after":next});
    if requirements.files.count > 0 {
        result["file_contracts"] = json!(requirements.files);
    }
    if requirements.module_postcondition_count > 0 {
        let items: Vec<_> = requirements
            .module_postconditions
            .iter()
            .map(|(id, module)| json!({"id":id,"module":module}))
            .collect();
        result["module_postconditions"] = json!({
            "count":requirements.module_postcondition_count,"items":items
        });
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saved_record_outcomes_only_compare_requested_fields() {
        let result = |fields: &[(u32, i32)]| ReturnValue::Record {
            record: Id(1),
            fields: fields
                .iter()
                .map(|&(id, value)| (Id(id), Literal::Integer(value).into()))
                .collect(),
        };
        let partial = result(&[(2, 6)]);
        let complete = result(&[(2, 6), (3, 7)]);
        let different = result(&[(2, 8)]);
        assert_eq!(compare_returns(&partial, &complete), Some(true));
        assert_eq!(compare_returns(&complete, &partial), None);
        assert_eq!(compare_returns(&complete, &different), Some(false));
        assert_eq!(compare_returns(&complete, &result(&[(3, 8)])), Some(false));
    }
}
