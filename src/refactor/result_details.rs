//! Expose existing result observations while retaining the original scalar API.
use super::{
    PublicFunction, copy_retained_examples, delegation, public_targets, rebind_parameters,
    retained_examples,
};
use crate::{
    check::validate,
    effects::EffectIndex,
    kernel::{Outcome, failure, insert_node},
    library::same_function_slice,
    model::{Delegation, FieldValue, Graph, Id, Node, ReturnValue, Type},
    native::observe_records,
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ExposeResultDetails {
    function: PublicFunction,
    variant: String,
    record: Id,
    legacy_field: Id,
    bindings: Vec<ResultBinding>,
    retain_delegation: Option<String>,
    #[serde(default)]
    observe_retained_examples: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResultBinding {
    field: Id,
    binding: Id,
}

#[derive(Serialize)]
pub(crate) struct ExposedResultDetails {
    legacy: Id,
    detailed: Id,
    legacy_field: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    examples: Option<ObservedExamples>,
}

#[derive(Serialize)]
struct ObservedExamples {
    source_revision: u32,
    observed_examples: usize,
    retained_examples: usize,
}

impl ExposeResultDetails {
    pub(crate) fn apply(self, graph: &mut Graph, base: &Graph) -> Outcome<ExposedResultDetails> {
        validate(graph)?;
        let Self {
            function,
            variant,
            record,
            legacy_field,
            bindings,
            retain_delegation,
            observe_retained_examples,
        } = self;
        let (legacy, _) = public_targets(graph, &function, &[])?;
        let Some(Node::Function {
            name,
            params,
            body,
            returns,
            result,
        }) = graph.nodes.get(&legacy)
        else {
            return Err(failure(
                "expected_function",
                legacy,
                "select the scalar public function to preserve",
            ));
        };
        let memberships = graph.function_memberships();
        let Some(owner) = memberships.get(&legacy).filter(|member| member.exported) else {
            return Err(failure(
                "expected_export",
                legacy,
                "select a function exported by a module",
            ));
        };
        let Node::Module { functions, .. } = &graph.nodes[&owner.module] else {
            unreachable!()
        };
        if variant.trim().is_empty()
            || functions.iter().any(
                |id| matches!(&graph.nodes[id], Node::Function { name, .. } if *name == variant),
            )
        {
            return Err(failure(
                "invalid_variant_name",
                owner.module,
                "use a nonempty, unused function name in this module",
            ));
        }
        let Some(fields) = graph.record_fields(record) else {
            return Err(failure(
                "invalid_record_type",
                record,
                "select the new public return record",
            ));
        };
        if !returns.is_native_scalar()
            || !fields.contains(&legacy_field)
            || !matches!(graph.nodes[&legacy_field], Node::RecordField { ty, .. } if ty == *returns)
        {
            return Err(failure(
                "invalid_legacy_field",
                legacy_field,
                "choose a record field with the original scalar return type",
            ));
        }
        let Node::Block { statements } = &graph.nodes[body] else {
            unreachable!()
        };
        let available: BTreeMap<_, _> = params
            .iter()
            .chain(statements)
            .filter_map(|id| match graph.nodes[id] {
                Node::Parameter { ty, .. } | Node::Let { ty, .. } => Some((*id, ty)),
                _ => None,
            })
            .collect();
        let mut selected = BTreeMap::new();
        for ResultBinding { field, binding } in bindings {
            if field == legacy_field
                || !fields.contains(&field)
                || selected.insert(field, binding).is_some()
            {
                return Err(failure(
                    "invalid_result_field",
                    field,
                    "select each additional field of the return record once",
                ));
            }
            let Node::RecordField { ty, .. } = graph.nodes[&field] else {
                unreachable!()
            };
            if available.get(&binding) != Some(&ty) {
                return Err(failure(
                    "invalid_result_binding",
                    binding,
                    "select a same-typed parameter or top-level local of the original function",
                ));
            }
        }
        if let Some(&missing) = fields
            .iter()
            .find(|&&id| id != legacy_field && !selected.contains_key(&id))
        {
            return Err(failure(
                "missing_result_binding",
                missing,
                "select a source for every additional return field",
            ));
        }
        if observe_retained_examples {
            check_observation_source(base, graph, legacy)?;
        }

        let mut candidate = graph.clone();
        let rebound = rebind_parameters(&mut candidate, params)?;
        // Evaluate the original result exactly once, before reading additional observations.
        let mut values = vec![FieldValue {
            field: legacy_field,
            value: *result,
        }];
        for (&field, &binding) in &selected {
            let binding = rebound.get(&binding).copied().unwrap_or(binding);
            let value = insert_node(&mut candidate, Node::Read { binding })?;
            values.push(FieldValue { field, value });
        }
        let returned = insert_node(
            &mut candidate,
            Node::RecordValue {
                record,
                fields: values,
            },
        )?;
        let detailed = insert_node(
            &mut candidate,
            Node::Function {
                name: variant,
                params: params.iter().map(|id| rebound[id]).collect(),
                body: *body,
                returns: Type::Record(record),
                result: returned,
            },
        )?;
        let forwarding = Delegation::Field {
            function: detailed,
            field: legacy_field,
        };
        let wrapper = delegation::forwarding_result(&mut candidate, params, &forwarding)?;
        let wrapper_result = insert_node(&mut candidate, wrapper)?;
        let wrapper_body = insert_node(&mut candidate, Node::Block { statements: vec![] })?;
        candidate.nodes.insert(
            legacy,
            Node::Function {
                name: name.clone(),
                params: params.clone(),
                body: wrapper_body,
                returns: *returns,
                result: wrapper_result,
            },
        );
        let Node::Module {
            functions, exports, ..
        } = candidate.nodes.get_mut(&owner.module).unwrap()
        else {
            unreachable!()
        };
        functions.push(detailed);
        exports.push(detailed);
        let requirement = retain_delegation
            .map(|statement| delegation::retain(&mut candidate, legacy, statement, forwarding))
            .transpose()?;
        validate(&candidate)?;
        let examples = observe_retained_examples
            .then(|| {
                observe_and_retain(base, &mut candidate, legacy, detailed, record, legacy_field)
            })
            .transpose()?;
        *graph = candidate;
        Ok(ExposedResultDetails {
            legacy,
            detailed,
            legacy_field,
            requirement,
            examples,
        })
    }
}

fn check_observation_source(base: &Graph, draft: &Graph, legacy: Id) -> Outcome<()> {
    if !same_function_slice(base, draft, legacy, None) {
        return Err(failure(
            "changed_observation_source",
            legacy,
            "the function and its dependencies must match the committed revision",
        ));
    }
    let effects = EffectIndex::build(base, false).report(legacy);
    if effects.external_call.is_some()
        || effects.read.is_some()
        || effects.write.is_some()
        || effects.pending.is_some()
    {
        return Err(failure(
            "unsupported_observation_source",
            legacy,
            "observation sources can only use their inputs and local or fixture output storage",
        ));
    }
    Ok(())
}

fn observe_and_retain(
    base: &Graph,
    draft: &mut Graph,
    legacy: Id,
    detailed: Id,
    record: Id,
    legacy_field: Id,
) -> Outcome<ObservedExamples> {
    let targets = [detailed];
    let source_examples: Vec<_> = retained_examples(base)
        .filter(|example| example.target == legacy)
        .filter_map(|example| {
            let value = example.expected.scalar()?;
            let seed = ReturnValue::Record {
                record,
                fields: BTreeMap::from([(legacy_field, value)]),
            };
            Some((example, seed))
        })
        .collect();
    if source_examples.is_empty() {
        return Err(failure(
            "missing_observation_examples",
            legacy,
            "retain a direct function example in the committed revision before observing details",
        ));
    }
    let examples: Vec<_> = source_examples
        .iter()
        .map(|(example, seed)| (example.id, targets.as_slice(), example.inputs, seed))
        .collect();
    let observations = observe_records(draft, &examples)?;
    let observed_examples = observations.len();
    let mut expected = BTreeMap::new();
    for check in observations {
        if !check.passed {
            let mut issue = failure(
                "observation_source_mismatch",
                check.requirement,
                "the observed record must preserve the previous return value and output checks",
            );
            issue[0].function_result = Some(check.result);
            return Err(issue);
        }
        expected.insert(
            check.requirement,
            check
                .result
                .actual
                .expect("a passing native call returned a record"),
        );
    }
    let retained_examples = copy_retained_examples(base, draft, &targets, |example| {
        expected.get(&example.id).map(|result| {
            (
                format!(
                    "Preserve details observed from retained example {}",
                    example.id
                ),
                example.inputs.to_vec(),
                result.clone(),
            )
        })
    })?;
    Ok(ObservedExamples {
        source_revision: base.revision,
        observed_examples,
        retained_examples,
    })
}
