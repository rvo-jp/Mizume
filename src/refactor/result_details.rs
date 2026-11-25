//! Expose existing result observations while retaining the original scalar API.
use super::{PublicFunction, delegation, public_targets, rebind_parameters};
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{Delegation, FieldValue, Graph, Id, Node, Type},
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
}

impl ExposeResultDetails {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ExposedResultDetails> {
        validate(graph)?;
        let Self {
            function,
            variant,
            record,
            legacy_field,
            bindings,
            retain_delegation,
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
        *graph = candidate;
        Ok(ExposedResultDetails {
            legacy,
            detailed,
            legacy_field,
            requirement,
        })
    }
}
