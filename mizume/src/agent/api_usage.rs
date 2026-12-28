mod file_proofs;

use super::api_cases::{ExampleQuery, compare_cases};
use crate::{
    effects::{EffectIndex, FileGrants, FilePolicyResult, assess_call_file_policy},
    kernel::{Outcome, failure},
    model::{
        BooleanCondition, FileEffectPolicy, FilePermission, Graph, Id, Membership, Node,
        RequirementSelection, Type,
    },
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
        .any(|permission| permission.needs_path_origin());
    let mut proofs = context
        .require_retained
        .then(|| file_proofs::Proofs::collect(graph, &context.allowed_file_effects, &context.when));
    let needs_paths = needs_paths || proofs.as_ref().is_some_and(|proofs| proofs.needs_paths);
    let requested = context.allowed_file_effects.iter().copied().collect();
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
        let Some(allowed) = FileGrants::for_call(graph, params, &requested) else {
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

pub(super) fn decision(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    entries: impl IntoIterator<Item = Id>,
    case: ExampleQuery,
    summary: impl FnOnce(Id) -> Value,
) -> Outcome<Value> {
    let comparisons = compare_cases(graph, entries, case)?;
    let mut result = match comparisons.select() {
        Ok((id, _)) => {
            let mut parameter_budget = ParameterBudget::default();
            let mut entry =
                project_entry(graph, memberships, id, summary(id), &mut parameter_budget);
            entry["saved_example"] = comparisons.receipt(id);
            json!({"status":"unique","entry":entry})
        }
        Err(receipt) => receipt,
    };
    result["coverage"] = comparisons.coverage();
    result["revision"] = json!(graph.revision);
    Ok(result)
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
    let direct_targets;
    let targets = match public_scope {
        Some(scope) => &scope.targets,
        None => {
            direct_targets = page.direct.keys().copied().collect();
            &direct_targets
        }
    };
    for (id, node) in graph.requirements_declared_for(targets, RequirementSelection::All) {
        let Node::Requirement {
            targets,
            statement,
            retained,
            allowed_file_effects,
            postcondition,
            ..
        } = node
        else {
            unreachable!("the declared target query returns requirements");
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
            if postcondition.is_some() && public_scope.is_some() {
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
        .map(|case| compare_cases(graph, entries(), case))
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
                object.insert("saved_example".into(), comparisons.receipt(id));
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
