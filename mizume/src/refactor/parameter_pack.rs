//! Move an exported implementation to a typed parameter record without changing its old entry.
use super::{
    IdOrName, PublicFunction, copy_retained_examples, delegation, public_targets, variant_owner,
};
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{
        ArgumentPack, Delegation, FieldValue, Graph, Id, Input, Literal, Node, ReturnValue, Type,
    },
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct PackParameters {
    function: PublicFunction,
    variant: String,
    name: String,
    pack: PackSelection,
    caller_modules: Vec<IdOrName>,
    retain_delegation: Option<String>,
    #[serde(default)]
    inherit_examples: bool,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct PackSelection {
    start: usize,
    record: Id,
    #[schemars(length(min = 2), extend("uniqueItems" = true))]
    fields: Option<Vec<Id>>,
}

impl PackSelection {
    fn resolve(self, graph: &Graph, function: Id, params: &[Id]) -> Outcome<ArgumentPack> {
        let invalid = || {
            failure(
                "invalid_parameter_pack",
                function,
                "map at least two consecutive parameters to every same-typed field of an owned record",
            )
        };
        let declared = graph.record_fields(self.record).ok_or_else(invalid)?;
        let infer = self.fields.is_none();
        let mut pack = ArgumentPack {
            start: self.start,
            record: self.record,
            fields: self.fields.unwrap_or_else(|| declared.to_vec()),
        };
        let range = pack.range(params.len()).ok_or_else(invalid)?;
        let parameters = params[range].iter().map(|id| {
            let Node::Parameter { name, ty, .. } = &graph.nodes[id] else {
                unreachable!("validated function parameter");
            };
            (*id, name.as_str(), *ty)
        });
        if infer {
            let fields: BTreeMap<_, _> = declared
                .iter()
                .map(|id| {
                    let Node::RecordField { name, ty, .. } = &graph.nodes[id] else {
                        unreachable!("validated record field");
                    };
                    ((name.as_str(), *ty), *id)
                })
                .collect();
            pack.fields = parameters.clone().map(|(id, name, ty)| {
                fields.get(&(name, ty)).copied().ok_or_else(|| failure(
                    "no_matching_pack_field",
                    id,
                    format!("no field of the same type is named {name:.80}; give the explicit field IDs for a renamed parameter"),
                ))
            }).collect::<Outcome<_>>()?;
        }
        if !pack.matches(graph, parameters.map(|(_, _, ty)| ty)) {
            return Err(invalid());
        }
        Ok(pack)
    }
}

#[derive(Serialize)]
pub(crate) struct PackedParameters {
    legacy: Id,
    variant: Id,
    parameter: Id,
    updated_calls: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    inherited_examples: Option<usize>,
}

impl PackParameters {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<PackedParameters> {
        validate(graph)?;
        let Self {
            function,
            variant,
            name,
            pack,
            caller_modules,
            retain_delegation,
            inherit_examples,
        } = self;
        let (legacy, selected_modules) = public_targets(graph, &function, &caller_modules)?;
        let Some(Node::Function {
            name: legacy_name,
            params,
            returns,
            body,
            result,
            borrows_from,
        }) = graph.nodes.get(&legacy)
        else {
            return Err(failure(
                "expected_function",
                legacy,
                "select the function to pack",
            ));
        };
        let memberships = graph.function_memberships();
        let owner = variant_owner(graph, &memberships, legacy, &variant)?;
        let pack = pack.resolve(graph, legacy, params)?;
        let range = pack.range(params.len()).expect("resolved packing range");
        if name.trim().is_empty()
            || params[..range.start].iter().chain(&params[range.end..]).any(
                |id| matches!(&graph.nodes[id], Node::Parameter { name: old, .. } if *old == name),
            )
        {
            return Err(failure("invalid_parameter_name", legacy, "choose a distinct record parameter name"));
        }

        let mut candidate = graph.clone();
        let parameter = insert_node(
            &mut candidate,
            Node::parameter(name, Type::Record(pack.record)),
        )?;
        let new_params = project_parameters(&mut candidate, graph, params, parameter, &pack)?;
        let relocated_borrow = graph.result_borrow_parameter(legacy).map(|index| {
            let new_index = if index >= range.end {
                index + 1 - range.len()
            } else {
                index
            };
            new_params[new_index]
        });
        let packed = insert_node(
            &mut candidate,
            Node::Function {
                name: variant,
                params: new_params,
                returns: *returns,
                borrows_from: relocated_borrow,
                body: *body,
                result: *result,
            },
        )?;
        let spec = Delegation::Packed {
            function: packed,
            pack: pack.clone(),
        };
        let forward = delegation::forwarding_result(&mut candidate, params, &spec)?;
        let forward_result = insert_node(&mut candidate, forward)?;
        let forward_body = insert_node(
            &mut candidate,
            Node::Block {
                statements: Vec::new(),
            },
        )?;
        candidate.nodes.insert(
            legacy,
            Node::Function {
                name: legacy_name.clone(),
                params: params.clone(),
                returns: *returns,
                borrows_from: *borrows_from,
                body: forward_body,
                result: forward_result,
            },
        );
        let Node::Module {
            functions, exports, ..
        } = candidate.nodes.get_mut(&owner).unwrap()
        else {
            unreachable!("validated module membership");
        };
        functions.push(packed);
        exports.push(packed);
        let mut updated_calls = 0;
        for (site, caller) in graph.call_sites(legacy) {
            if !memberships
                .get(&caller)
                .is_some_and(|m| selected_modules.contains(&m.module))
            {
                continue;
            }
            let Node::Call { args, .. } = &graph.nodes[&site] else {
                unreachable!("call sites are calls");
            };
            let invocation = graph
                .invocation(legacy, args)
                .expect("validated invocation");
            if !invocation.is_in_formal_order() {
                return Err(failure(
                    "call_evaluation_order",
                    site,
                    "packing would change the evaluation order of grouped operands",
                ));
            }
            let mut args = invocation.arguments.into_owned();
            pack_arguments(&mut candidate, &pack, &mut args)?;
            candidate.nodes.insert(site, Node::call(packed, args));
            updated_calls += 1;
        }
        let requirement = retain_delegation
            .map(|statement| delegation::retain(&mut candidate, legacy, statement, spec))
            .transpose()?;
        let inherited_examples = inherit_examples
            .then(|| {
                copy_retained_examples(graph, &mut candidate, &[packed], |example| {
                    if example.target != legacy {
                        return Ok(None);
                    }
                    Ok(Some((
                        format!(
                            "Check packed parameters using retained example {}",
                            example.id
                        ),
                        pack_inputs(&pack, example.id, example.inputs)?,
                        example.expected.clone(),
                    )))
                })
            })
            .transpose()?;
        validate(&candidate)?;
        *graph = candidate;
        Ok(PackedParameters {
            legacy,
            variant: packed,
            parameter,
            updated_calls,
            requirement,
            inherited_examples,
        })
    }
}

fn project_parameters(
    candidate: &mut Graph,
    old: &Graph,
    params: &[Id],
    packed: Id,
    pack: &ArgumentPack,
) -> Outcome<Vec<Id>> {
    let range = pack.range(params.len()).expect("validated packing range");
    let mut direct = BTreeMap::new();
    let mut new = Vec::new();
    for (index, &parameter) in params.iter().enumerate() {
        if index == range.start {
            new.push(packed);
        }
        if !range.contains(&index) {
            let binding = insert_node(candidate, old.nodes[&parameter].clone())?;
            direct.insert(parameter, binding);
            new.push(binding);
        }
    }
    let fields: BTreeMap<_, _> = params[range]
        .iter()
        .copied()
        .zip(pack.fields.iter().copied())
        .collect();
    for (&id, node) in &old.nodes {
        let Node::Read { binding } = node else {
            continue;
        };
        let replacement = if let Some(&field) = fields.get(binding) {
            let value = insert_node(candidate, Node::Read { binding: packed })?;
            Node::RecordGet { value, field }
        } else if let Some(&binding) = direct.get(binding) {
            Node::Read { binding }
        } else {
            continue;
        };
        candidate.nodes.insert(id, replacement);
    }
    Ok(new)
}

pub(super) fn pack_arguments(
    graph: &mut Graph,
    pack: &ArgumentPack,
    args: &mut Vec<Id>,
) -> Outcome<()> {
    let range = pack.range(args.len()).expect("validated packing range");
    // Record fields evaluate in the given order, independently of their storage order.
    let fields = pack
        .fields
        .iter()
        .zip(&args[range.clone()])
        .map(|(&field, &value)| FieldValue { field, value })
        .collect();
    let value = insert_node(
        graph,
        Node::RecordValue {
            record: pack.record,
            fields,
        },
    )?;
    args.splice(range, [value]);
    Ok(())
}

fn pack_inputs(pack: &ArgumentPack, example: Id, inputs: &[Input]) -> Outcome<Vec<Input>> {
    let range = pack.range(inputs.len()).ok_or_else(|| {
        failure(
            "invalid_packed_example",
            example,
            "the packed arguments do not fit the retained example",
        )
    })?;
    let fields = pack
        .fields
        .iter()
        .zip(&inputs[range.clone()])
        .enumerate()
        .map(|(index, (&field, input))| {
            let value = match input {
                Input::I32(value) => Literal::Integer(*value).into(),
                Input::I64 { i64 } => Literal::I64 { i64: *i64 }.into(),
                Input::Bool(value) => Literal::Boolean(*value).into(),
                Input::Choice(value) => Literal::Choice(*value).into(),
                Input::Size { size } => Literal::Size { size: *size }.into(),
                Input::F64 { f64 } => Literal::F64 { f64: *f64 }.into(),
                Input::Sum(value) => ReturnValue::Sum(value.clone()),
                Input::Record { record, fields } => ReturnValue::Record {
                    record: *record,
                    fields: fields.clone(),
                },
                Input::Path(_) | Input::Bytes(_) | Input::Output { .. } => {
                    return Err(failure(
                        "invalid_packed_example",
                        example,
                        format!(
                            "argument {} is not an owned record value",
                            range.start + index
                        ),
                    ));
                }
            };
            Ok((field, value))
        })
        .collect::<Outcome<_>>()?;
    let mut inputs = inputs.to_vec();
    inputs.splice(
        range,
        [Input::Record {
            record: pack.record,
            fields,
        }],
    );
    Ok(inputs)
}
