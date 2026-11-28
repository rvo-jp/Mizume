pub(crate) mod affine;
mod audit;
pub(crate) mod branch_merge;
mod byte_pipeline;
mod call_argument;
mod compatibility;
pub(crate) mod delegation;
pub(crate) mod dispatch;
pub(crate) mod file_reductions;
pub(crate) mod integer_holes;
pub(crate) mod merge;
pub(crate) mod parameter_flow;
mod parameter_pack;
mod pipeline_examples;
mod pipeline_plan;
mod reference_records;
mod result_details;
pub(crate) mod scope;
pub(crate) mod synthesis;
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    library,
    model::{
        ApprovedPostcondition, CAbiType, CArgument, CExportLayout, CSignature, Delegation, Graph,
        Id, Input, Literal, Membership, Node, ReturnValue,
    },
};
pub(crate) use audit::MigrationReceipt;
pub(crate) use byte_pipeline::{BytePipelines, ExportedPipeline, compatible_accumulators};
pub(crate) use call_argument::{CallArgumentChange, CallArgumentReceipt};
pub(crate) use compatibility::CompatibilityPredicate;
pub(crate) use parameter_pack::{PackParameters, PackedParameters};
pub(crate) use pipeline_examples::example_sources as pipeline_example_sources;
pub(crate) use pipeline_plan::{PipelinePlan, PlannedPipeline};
pub(crate) use reference_records::{InheritedReferenceExamples, ReferenceRecordExamples};
pub(crate) use result_details::{ExposeResultDetails, ExposedResultDetails};
use serde::{Deserialize, Serialize};
use std::{
    cell::LazyCell,
    collections::{BTreeMap, BTreeSet},
};

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum LiteralSelection {
    Id(Id),
    Value { value: Literal },
}

impl LiteralSelection {
    // The caller has structurally validated the draft. Follow only containment edges.
    fn resolve(self, graph: &Graph, function: Id) -> Outcome<Id> {
        if let Self::Id(id) = self
            && graph.nodes.get(&id).and_then(Literal::from_node).is_none()
        {
            return Err(failure(
                "expected_literal",
                id,
                "select an i32, bool or size literal",
            ));
        }
        let mut pending = vec![function];
        let mut found = None;
        while let Some(id) = pending.pop() {
            let node = &graph.nodes[&id];
            match self {
                Self::Id(selected) if selected == id => return Ok(id),
                Self::Value { value } if value.matches(node) == Some(true) => {
                    if let Some(first) = found {
                        let mut diagnostics = failure(
                            "ambiguous_literal",
                            function,
                            "multiple matching literals; inspect the candidates or query nodes by literal and select an ID",
                        );
                        for candidate in [first, id] {
                            diagnostics.extend(failure(
                                "literal_candidate",
                                candidate,
                                "matching literal in this function",
                            ));
                        }
                        return Err(diagnostics);
                    }
                    found = Some(id);
                }
                _ => {}
            }
            node.children(|child, _| pending.push(child));
        }
        match self {
            Self::Id(id) => Err(failure(
                "literal_outside_function",
                id,
                "select a literal inside the specified function",
            )),
            Self::Value { .. } => found.ok_or_else(|| {
                failure(
                    "literal_not_found",
                    function,
                    "no matching literal in this function",
                )
            }),
        }
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct BindCArgument {
    pub symbol: String,
    pub variant: String,
    pub argument: usize,
    pub value: i32,
    #[serde(default)]
    pub inherit_examples: bool,
    pub retain_delegation: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct BoundCArgument {
    pub id: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub inherited_examples: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub delegation_requirement: Option<Id>,
}

impl BindCArgument {
    pub fn apply(self, graph: &mut Graph) -> Outcome<BoundCArgument> {
        validate(graph)?;
        let Self {
            symbol,
            variant,
            argument,
            value,
            inherit_examples,
            retain_delegation,
        } = self;
        let (old_export, _, function, original) = library::exports(graph)
            .find(|(_, name, _, _)| *name == symbol)
            .ok_or_else(|| failure("missing_c_export", None, "select an existing C symbol"))?;
        let mut signature = CSignature {
            params: original.params().collect(),
            returns: original.returns(),
        };
        if !matches!(
            signature.params.get(argument),
            Some(CAbiType::I32 | CAbiType::U32)
        ) {
            return Err(failure(
                "invalid_bound_argument",
                function,
                "select a zero-based i32 or u32 parameter in the C signature",
            ));
        }
        signature.params.remove(argument);
        let mut c_result = original.result().cloned();
        if let Some(result) = &mut c_result {
            for length in &mut result.lengths {
                if length.parameter > argument {
                    length.parameter -= 1;
                }
            }
        }
        let layout = original.public_layout().map(|layout| {
            let shifted = |parameter| parameter - usize::from(parameter > argument);
            let arguments = layout
                .arguments
                .iter()
                .filter_map(|&component| {
                    Some(match component {
                        CArgument::Value { parameter } if parameter == argument => return None,
                        CArgument::Value { parameter } => CArgument::Value {
                            parameter: shifted(parameter),
                        },
                        CArgument::Address { parameter } => CArgument::Address {
                            parameter: shifted(parameter),
                        },
                        CArgument::Length {
                            parameter,
                            encoding,
                        } => CArgument::Length {
                            parameter: shifted(parameter),
                            encoding,
                        },
                        CArgument::Resource => {
                            unreachable!("C exports do not accept opaque resources")
                        }
                    })
                })
                .collect();
            CExportLayout {
                arguments,
                on_negative_length: layout.on_negative_length,
            }
        });
        let module = graph.function_memberships()[&function].module;
        let Node::Module { functions, .. } = &graph.nodes[&module] else {
            unreachable!()
        };
        if functions
            .iter()
            .any(|id| matches!(&graph.nodes[id], Node::Function { name, .. } if *name == variant))
        {
            return Err(failure(
                "invalid_variant_name",
                module,
                "choose an unused function name in this module",
            ));
        }
        let Node::Function {
            params, returns, ..
        } = &graph.nodes[&function]
        else {
            unreachable!()
        };
        let returns = *returns;
        let mut candidate = graph.clone();
        let mut wrapper_params = Vec::new();
        let mut args = Vec::new();
        for (index, id) in params.iter().enumerate() {
            let expr = if index == argument {
                Node::I32 { value }
            } else {
                let binding = insert_node(&mut candidate, graph.nodes[id].clone())?;
                wrapper_params.push(binding);
                Node::Read { binding }
            };
            args.push(insert_node(&mut candidate, expr)?);
        }
        let result = insert_node(&mut candidate, Node::Call { function, args })?;
        let body = insert_node(&mut candidate, Node::Block { statements: vec![] })?;
        let wrapper = insert_node(
            &mut candidate,
            Node::Function {
                name: variant.clone(),
                params: wrapper_params,
                body,
                returns,
                result,
            },
        )?;
        let export = insert_node(
            &mut candidate,
            Node::CExport {
                symbol: variant,
                function: wrapper,
                arity: None,
                signature: Some(signature),
                result: c_result,
                layout,
            },
        )?;
        let Some(Node::Module {
            functions, exports, ..
        }) = candidate.nodes.get_mut(&module)
        else {
            unreachable!()
        };
        functions.push(wrapper);
        exports.push(wrapper);
        let inherited_examples = inherit_examples
            .then(|| {
                inherit_bound_examples(
                    graph,
                    &mut candidate,
                    [function, old_export],
                    export,
                    argument,
                    value,
                )
            })
            .transpose()?;
        let delegation_requirement = retain_delegation
            .map(|statement| {
                delegation::retain(
                    &mut candidate,
                    export,
                    statement,
                    Delegation::Bound {
                        function,
                        argument,
                        value: Literal::Integer(value),
                    },
                )
            })
            .transpose()?;
        validate(&candidate)?;
        *graph = candidate;
        Ok(BoundCArgument {
            id: export,
            inherited_examples,
            delegation_requirement,
        })
    }
}

fn inherit_bound_examples(
    base: &Graph,
    candidate: &mut Graph,
    sources: [Id; 2],
    export: Id,
    argument: usize,
    value: i32,
) -> Outcome<usize> {
    copy_retained_examples(base, candidate, &[export], |example| {
        if !sources.contains(&example.target)
            || example.inputs.get(argument) != Some(&Input::I32(value))
        {
            return None;
        }
        let mut inputs = example.inputs.to_vec();
        inputs.remove(argument);
        Some((
            example.statement.to_owned(),
            inputs,
            example.expected.clone(),
        ))
    })
}

#[derive(Serialize)]
pub(crate) struct InheritedCExamples {
    c_export: Id,
    inherited_examples: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    source_export: Option<Id>,
}

pub(crate) fn inherit_c_examples(
    graph: &mut Graph,
    export: Id,
    from_export: Option<(&Graph, Id)>,
) -> Outcome<InheritedCExamples> {
    validate(graph)?;
    let Some((_, function, signature)) = graph.nodes.get(&export).and_then(library::c_export)
    else {
        return Err(failure(
            "expected_c_export",
            export,
            "select an existing C export",
        ));
    };
    let (source_graph, source_target) = if let Some((base, source)) = from_export {
        let Some((_, source_function, source_signature)) =
            base.nodes.get(&source).and_then(library::c_export)
        else {
            return Err(failure(
                "expected_c_export",
                source,
                "select a committed C export",
            ));
        };
        if source == export
            || source_function != function
            || source_signature.returns() != signature.returns()
            || source_signature.params().ne(signature.params())
            || !source_signature.same_public_layout(signature)
            || !source_signature.same_result_mapping(signature)
        {
            return Err(failure(
                "incompatible_c_example_source",
                source,
                "select another C export of the same function with matching C argument and result slots",
            ));
        }
        (base, source)
    } else {
        (&*graph, function)
    };
    let mut trial = graph.clone();
    let inherited_examples =
        copy_retained_examples(source_graph, &mut trial, &[export], |example| {
            (example.target == source_target).then(|| {
                (
                    format!("Check C entry point using retained example {}", example.id),
                    example.inputs.to_vec(),
                    example.expected.clone(),
                )
            })
        })?;
    validate(&trial)?;
    *graph = trial;
    Ok(InheritedCExamples {
        c_export: export,
        inherited_examples,
        source_export: from_export.map(|(_, id)| id),
    })
}

struct SavedExample<'a> {
    id: Id,
    target: Id,
    statement: &'a str,
    inputs: &'a [Input],
    expected: &'a ReturnValue,
}

/// Clear only the owned body of an already validated function.
fn clear_function_body(graph: &mut Graph, function: Id) {
    let Node::Function {
        body,
        result,
        returns,
        ..
    } = graph.nodes[&function]
    else {
        unreachable!("select a validated function");
    };
    let original_body = graph
        .nodes
        .insert(
            body,
            Node::Block {
                statements: Vec::new(),
            },
        )
        .unwrap();
    let original_result = graph
        .nodes
        .insert(result, Node::Hole { ty: returns })
        .unwrap();
    let mut remove = Vec::new();
    original_body.children(|child, _| remove.push(child));
    original_result.children(|child, _| remove.push(child));
    while let Some(id) = remove.pop() {
        graph
            .nodes
            .remove(&id)
            .expect("validated containment")
            .children(|child, _| remove.push(child));
    }
}

fn retained_examples(graph: &Graph) -> impl Iterator<Item = SavedExample<'_>> {
    graph.nodes.iter().filter_map(|(&id, node)| {
        let Node::Requirement {
            retained: true,
            statement,
            targets,
            inputs,
            expected_result: Some(expected),
            substitute: None,
            ..
        } = node
        else {
            return None;
        };
        let [target] = targets.as_slice() else {
            return None;
        };
        Some(SavedExample {
            id,
            target: *target,
            statement,
            inputs,
            expected,
        })
    })
}

fn copy_retained_examples(
    base: &Graph,
    candidate: &mut Graph,
    targets: &[Id],
    project: impl Fn(SavedExample<'_>) -> Option<(String, Vec<Input>, ReturnValue)>,
) -> Outcome<usize> {
    let mut cases = BTreeMap::<(Id, Vec<Input>), Vec<ReturnValue>>::new();
    for example in retained_examples(candidate).filter(|example| targets.contains(&example.target))
    {
        cases
            .entry((example.target, example.inputs.to_vec()))
            .or_default()
            .push(example.expected.clone());
    }
    let mut count = 0;
    for (statement, inputs, expected) in retained_examples(base).filter_map(project) {
        for &target in targets {
            let seen = cases.entry((target, inputs.clone())).or_default();
            if seen.contains(&expected) {
                continue;
            }
            seen.push(expected.clone());
            insert_node(
                candidate,
                retained_return_example(
                    target,
                    statement.clone(),
                    inputs.clone(),
                    expected.clone(),
                ),
            )?;
            count += 1;
        }
    }
    Ok(count)
}

fn retain_result_contract(
    graph: &mut Graph,
    function: Id,
    commit: &str,
    predicate: Option<Id>,
) -> Outcome<Id> {
    let approved = predicate.map(|predicate| ApprovedPostcondition {
        commit: commit.to_owned(),
        predicate,
    });
    if let Some((&id, _)) = graph.nodes.iter().find(|(_, node)| {
        matches!(node, Node::Requirement {
            targets, retained: true, preserve_result_from, postcondition, ..
        } if targets.as_slice() == [function] && match &approved {
            Some(approved) => postcondition.as_ref() == Some(approved),
            None => preserve_result_from.as_deref() == Some(commit),
        })
    }) {
        return Ok(id);
    }
    insert_node(
        graph,
        Node::Requirement {
            retained: true,
            preserve_reference: false,
            preserve_result_from: predicate.is_none().then(|| commit.to_owned()),
            postcondition: approved,
            delegation: None,
            allowed_file_effects: None,
            file_read_limits: None,
            forbid_calls: None,
            parameter_flow: None,
            statement: if predicate.is_some() {
                "Satisfy the approved result predicate"
            } else {
                "Preserve every return of the approved implementation"
            }
            .into(),
            targets: vec![function],
            expected_result: None,
            substitute: None,
            exit_code: None,
            inputs: Vec::new(),
            files: None,
        },
    )
}

pub(crate) fn retained_return_example(
    target: Id,
    statement: String,
    inputs: Vec<Input>,
    expected: ReturnValue,
) -> Node {
    Node::Requirement {
        retained: true,
        preserve_reference: false,
        preserve_result_from: None,
        postcondition: None,
        delegation: None,
        allowed_file_effects: None,
        file_read_limits: None,
        forbid_calls: None,
        parameter_flow: None,
        statement,
        targets: vec![target],
        expected_result: Some(expected),
        substitute: None,
        exit_code: None,
        inputs,
        files: None,
    }
}

/// Lift one pure constant into a parameter, preserving every existing call.
pub fn extract_parameter(
    graph: &mut Graph,
    function: Id,
    literal: LiteralSelection,
    name: String,
) -> Outcome<(Id, usize)> {
    validate(graph)?;
    let Some(Node::Function { .. }) = graph.nodes.get(&function) else {
        return Err(failure("expected_function", function, "select a function"));
    };
    if graph.entry == Some(function)
        || graph
            .function_memberships()
            .get(&function)
            .is_some_and(|m| m.exported)
    {
        return Err(failure(
            "external_signature",
            function,
            "choose how to migrate the entry or exported API before changing its signature",
        ));
    }
    let id = literal.resolve(graph, function)?;
    lift(graph, function, id, name)
}

fn lift(graph: &mut Graph, function: Id, literal: Id, name: String) -> Outcome<(Id, usize)> {
    let value = graph
        .nodes
        .get(&literal)
        .and_then(Literal::from_node)
        .ok_or_else(|| {
            failure(
                "expected_literal",
                literal,
                "select an i32, bool or size literal",
            )
        })?;
    let ty = value.ty();
    if name.trim().is_empty() {
        return Err(failure("empty_name", function, "provide a parameter name"));
    }
    let calls: Vec<_> = graph
        .nodes
        .iter()
        .filter_map(|(&id, node)| {
            matches!(node, Node::Call { function: target, .. } if *target == function).then_some(id)
        })
        .collect();
    // Reserve every ID before the first write, including for the interactive draft API.
    let next = u32::try_from(calls.len())
        .ok()
        .and_then(|n| graph.next_id.checked_add(n))
        .and_then(|n| n.checked_add(1))
        .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
    let parameter = Id(graph.next_id);
    graph.nodes.insert(parameter, Node::Parameter { name, ty });
    let Some(Node::Function { params, .. }) = graph.nodes.get_mut(&function) else {
        unreachable!()
    };
    params.push(parameter);
    graph
        .nodes
        .insert(literal, Node::Read { binding: parameter });
    for (&call, id) in calls.iter().zip(parameter.0 + 1..next) {
        graph.nodes.insert(Id(id), value.node());
        let Some(Node::Call { args, .. }) = graph.nodes.get_mut(&call) else {
            unreachable!()
        };
        args.push(Id(id));
    }
    graph.next_id = next;
    Ok((parameter, calls.len()))
}

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(crate) enum IdOrName {
    Id(Id),
    Name(String),
}

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum PublicFunction {
    Id(Id),
    Named { module: IdOrName, name: String },
}

pub(crate) fn unique_named(
    mut ids: impl Iterator<Item = Id>,
    kind: &str,
    name: &str,
    scope: Option<Id>,
) -> Outcome<Id> {
    let first = ids.next().ok_or_else(|| {
        failure(
            "name_not_found",
            scope,
            format!("no {kind} matching {:.80} in the selected scope", name),
        )
    })?;
    if let Some(second) = ids.next() {
        let mut diagnostics = failure(
            "ambiguous_name",
            scope,
            format!("multiple {kind} matches; select one by ID"),
        );
        for id in [first, second] {
            diagnostics.extend(failure("name_candidate", id, format!("matching {kind}")));
        }
        return Err(diagnostics);
    }
    Ok(first)
}

pub(crate) fn resolve_module(graph: &Graph, selector: &IdOrName) -> Outcome<Id> {
    match selector {
        IdOrName::Id(id) if matches!(graph.nodes.get(id), Some(Node::Module { .. })) => Ok(*id),
        IdOrName::Id(id) => Err(failure("invalid_module", *id, "expected a module ID")),
        IdOrName::Name(name) => unique_named(
            graph.nodes.iter().filter_map(|(&id, node)| match node {
                Node::Module {
                    name: candidate, ..
                } if candidate == name => Some(id),
                _ => None,
            }),
            "module",
            name,
            None,
        ),
    }
}

fn public_targets(
    graph: &Graph,
    function: &PublicFunction,
    caller_modules: &[IdOrName],
) -> Outcome<(Id, BTreeSet<Id>)> {
    // With stable IDs the existing path needs no display-name index.
    let named_modules = LazyCell::new(|| {
        let mut names: BTreeMap<&str, Vec<Id>> = BTreeMap::new();
        for (&id, node) in &graph.nodes {
            if let Node::Module { name, .. } = node {
                names.entry(name).or_default().push(id);
            }
        }
        names
    });
    let resolve_module = |selection: &IdOrName, invalid: &'static str| match selection {
        IdOrName::Name(name) => unique_named(
            named_modules
                .get(name.as_str())
                .into_iter()
                .flatten()
                .copied(),
            "module",
            name,
            None,
        ),
        IdOrName::Id(id) if matches!(graph.nodes.get(id), Some(Node::Module { .. })) => Ok(*id),
        IdOrName::Id(id) => Err(failure(invalid, *id, "expected an existing module ID")),
    };
    let function = match function {
        PublicFunction::Id(id) => *id,
        PublicFunction::Named { module, name } => {
            let id = resolve_module(module, "invalid_module")?;
            let Node::Module { functions, .. } = &graph.nodes[&id] else {
                unreachable!()
            };
            unique_named(
                functions.iter().copied().filter(
                    |f| matches!(&graph.nodes[f], Node::Function { name: n, .. } if n == name),
                ),
                "function",
                name,
                Some(id),
            )?
        }
    };
    let mut selected = BTreeSet::new();
    for selector in caller_modules {
        let module = resolve_module(selector, "invalid_caller_module")?;
        if !selected.insert(module) {
            return Err(failure(
                "invalid_caller_module",
                module,
                "list distinct existing caller modules",
            ));
        }
    }
    Ok((function, selected))
}

fn variant_owner(
    graph: &Graph,
    memberships: &BTreeMap<Id, Membership>,
    function: Id,
    name: &str,
) -> Outcome<Id> {
    let Some(owner) = memberships.get(&function).filter(|member| member.exported) else {
        return Err(failure(
            "expected_export",
            function,
            "select a function exported by a module",
        ));
    };
    let Node::Module { functions, .. } = &graph.nodes[&owner.module] else {
        unreachable!()
    };
    if name.trim().is_empty()
        || functions.iter().any(
            |id| matches!(&graph.nodes[id], Node::Function { name: existing, .. } if existing == name),
        )
    {
        return Err(failure(
            "invalid_variant_name",
            owner.module,
            "use a nonempty, unused function name in this module",
        ));
    }
    Ok(owner.module)
}

#[derive(Clone, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct PublicMigration {
    function: PublicFunction,
    literal: LiteralSelection,
    name: String,
    variant: String,
    caller_modules: Vec<IdOrName>,
    retain_delegation: Option<String>,
}

fn selected_value(literal: &Node) -> Literal {
    Literal::from_node(literal).expect("resolved scalar literal")
}

fn rebind_parameters(
    graph: &mut Graph,
    params: &[Id],
    roots: [Id; 2],
) -> Outcome<BTreeMap<Id, Id>> {
    let mut bindings = BTreeMap::new();
    for &param in params {
        let node = graph.nodes[&param].clone();
        bindings.insert(param, insert_node(graph, node)?);
    }
    if bindings.is_empty() {
        return Ok(bindings);
    }
    // Only the moved body and result use these bindings.
    let mut pending = roots.to_vec();
    while let Some(id) = pending.pop() {
        let node = &graph.nodes[&id];
        if let Node::Read { binding } = node
            && let Some(&fresh) = bindings.get(binding)
        {
            graph.nodes.insert(id, Node::Read { binding: fresh });
        } else {
            node.children(|child, _| pending.push(child));
        }
    }
    Ok(bindings)
}

/// Publish a parameterized implementation while preserving the existing public entry.
pub fn introduce_variant(
    graph: &mut Graph,
    migration: PublicMigration,
) -> Outcome<(Id, Id, usize)> {
    let PublicMigration {
        function,
        literal,
        name,
        variant,
        caller_modules,
        retain_delegation,
    } = migration;
    validate(graph)?;
    let (function, selected) = public_targets(graph, &function, &caller_modules)?;
    let Some(Node::Function {
        name: legacy_name,
        params,
        body,
        returns,
        result,
    }) = graph.nodes.get(&function)
    else {
        return Err(failure(
            "expected_function",
            function,
            "select the public function to preserve",
        ));
    };
    let memberships = graph.function_memberships();
    let owner = variant_owner(graph, &memberships, function, &variant)?;
    if params
        .iter()
        .any(|id| matches!(&graph.nodes[id], Node::Parameter { name: n, .. } if *n == name))
    {
        return Err(failure(
            "duplicate_parameter",
            function,
            "choose a fresh parameter name",
        ));
    }
    let literal = literal.resolve(graph, function)?;
    let sites = graph.call_sites(function);
    // Work privately, including ID allocation, so refusal also preserves a partially edited session draft.
    let mut candidate = graph.clone();
    let bindings = rebind_parameters(&mut candidate, params, [*body, *result])?;
    let new_params = params.iter().map(|param| bindings[param]).collect();
    let api = insert_node(
        &mut candidate,
        Node::Function {
            name: variant,
            params: new_params,
            body: *body,
            result: *result,
            returns: *returns,
        },
    )?;
    let forwarded = delegation::forwarding_reads(&mut candidate, params)?;
    let wrapper_body = insert_node(&mut candidate, Node::Block { statements: vec![] })?;
    let wrapper_result = insert_node(
        &mut candidate,
        Node::Call {
            function: api,
            args: forwarded,
        },
    )?;
    candidate.nodes.insert(
        function,
        Node::Function {
            name: legacy_name.clone(),
            params: params.clone(),
            body: wrapper_body,
            result: wrapper_result,
            returns: *returns,
        },
    );
    let Node::Module {
        functions, exports, ..
    } = candidate.nodes.get_mut(&owner).unwrap()
    else {
        unreachable!()
    };
    functions.push(api);
    exports.push(api);
    for (site, caller) in sites {
        if memberships
            .get(&caller)
            .is_some_and(|m| selected.contains(&m.module))
        {
            let Some(Node::Call {
                function: target, ..
            }) = candidate.nodes.get_mut(&site)
            else {
                unreachable!()
            };
            *target = api;
        }
    }
    // Only the new wrapper and the explicitly migrated calls can refer to the fresh function ID.
    let (parameter, calls) = lift(&mut candidate, api, literal, name)?;
    if let Some(statement) = retain_delegation {
        delegation::retain(
            &mut candidate,
            function,
            statement,
            Delegation::Default {
                function: api,
                default: selected_value(&graph.nodes[&literal]),
            },
        )?;
    }
    validate(&candidate)?;
    *graph = candidate;
    Ok((api, parameter, calls - 1))
}
