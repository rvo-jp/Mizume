//! Derive new retained observations from an explicitly selected Git reference implementation.
use super::{copy_retained_examples, retained_examples};
use crate::{
    check::{example_target_matches, validate},
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Node, ReturnValue, Type},
    native::observe_reference_records,
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ReferenceRecordExamples {
    source_entry: Id,
    function: Id,
    #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
    pub(crate) reference_commit: String,
    pub(crate) reference_snapshot: String,
    reference_function: Id,
    legacy_field: Id,
    reference_fields: Vec<ReferenceField>,
    statement: String,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct ReferenceField {
    reference_field: Id,
    field: Id,
}

#[derive(Serialize)]
pub(crate) struct InheritedReferenceExamples {
    reference_commit: String,
    reference_function: Id,
    fixture_source: Id,
    observed_examples: usize,
    inherited_examples: usize,
}

impl ReferenceRecordExamples {
    pub(crate) fn apply(
        self,
        graph: &mut Graph,
        base: &Graph,
        reference: &Graph,
        commit: String,
    ) -> Outcome<InheritedReferenceExamples> {
        validate(graph)?;
        validate(reference)?;
        let source_record = public_record(reference, self.reference_function)?;
        let result_record = public_record(graph, self.function)?;
        let legacy_type = field_type(reference, source_record, self.legacy_field)?;
        let fields = self.field_mapping(reference, source_record, graph, result_record)?;
        if self.statement.trim().is_empty() {
            return Err(failure(
                "expected_reference_statement",
                self.function,
                "describe the new requirement",
            ));
        }
        let output_targets = [self.function];
        let reference_targets = [self.reference_function];
        let reference_memberships = reference.function_memberships();
        let mut sources = Vec::new();
        for example in retained_examples(base).filter(|example| example.target == self.source_entry)
        {
            if example
                .inputs
                .iter()
                .any(|input| matches!(input, Input::Record { .. }))
            {
                return Err(failure(
                    "invalid_reference_example",
                    example.id,
                    "nominal record inputs need an explicit cross-snapshot mapping",
                ));
            }
            let Some(value) = example
                .expected
                .scalar()
                .filter(|value| value.ty() == legacy_type)
            else {
                return Err(failure(
                    "invalid_reference_example",
                    example.id,
                    "the reference field must match the saved scalar return type",
                ));
            };
            let expected = ReturnValue::Record {
                record: source_record,
                fields: BTreeMap::from([(self.legacy_field, value.into())]),
            };
            if !example_target_matches(
                reference,
                &reference_memberships,
                self.reference_function,
                expected.ty(),
                example.inputs,
            ) {
                return Err(failure(
                    "invalid_reference_example",
                    example.id,
                    "the reference function must accept the saved inputs",
                ));
            }
            sources.push((example, expected));
        }
        if sources.is_empty() {
            return Err(failure(
                "missing_reference_examples",
                self.source_entry,
                "select an entry with retained function examples in the committed revision",
            ));
        }
        let requests: Vec<_> = sources
            .iter()
            .map(|(example, expected)| {
                (
                    example.id,
                    reference_targets.as_slice(),
                    example.inputs,
                    expected,
                )
            })
            .collect();
        let checks = observe_reference_records(reference, &requests)?;
        let observed_examples = checks.len();
        let mut expected = BTreeMap::new();
        for check in checks {
            if !check.passed {
                let mut issue = failure(
                    "reference_observation_mismatch",
                    check.requirement,
                    "the reference must preserve the saved scalar result and output checks",
                );
                issue[0].function_result = Some(check.result);
                return Err(issue);
            }
            let Some(ReturnValue::Record {
                fields: observed, ..
            }) = check.result.actual
            else {
                unreachable!("a passing native reference returned the declared record");
            };
            expected.insert(
                check.requirement,
                ReturnValue::Record {
                    record: result_record,
                    fields: fields
                        .iter()
                        .map(|(&field, source)| (field, observed[source].clone()))
                        .collect(),
                },
            );
        }
        let mut trial = graph.clone();
        let inherited_examples =
            copy_retained_examples(base, &mut trial, &output_targets, |example| {
                Ok(expected.get(&example.id).map(|result| {
                    (
                        self.statement.clone(),
                        example.inputs.to_vec(),
                        result.clone(),
                    )
                }))
            })?;
        validate(&trial)?;
        *graph = trial;
        Ok(InheritedReferenceExamples {
            reference_commit: commit,
            reference_function: self.reference_function,
            fixture_source: self.source_entry,
            observed_examples,
            inherited_examples,
        })
    }

    fn field_mapping(
        &self,
        reference: &Graph,
        source: Id,
        graph: &Graph,
        result: Id,
    ) -> Outcome<BTreeMap<Id, Id>> {
        let mut mapped = BTreeMap::new();
        let mut used = BTreeSet::new();
        for &ReferenceField {
            reference_field,
            field,
        } in &self.reference_fields
        {
            if field_type(reference, source, reference_field)? != field_type(graph, result, field)?
                || !used.insert(reference_field)
                || mapped.insert(field, reference_field).is_some()
            {
                return Err(failure(
                    "invalid_reference_field",
                    field,
                    "map each destination field to a distinct reference field with the same type",
                ));
            }
        }
        if mapped.len()
            != graph
                .record_fields(result)
                .expect("validated record type")
                .len()
        {
            return Err(failure(
                "invalid_reference_field",
                result,
                "supply a reference for every destination field",
            ));
        }
        Ok(mapped)
    }
}

fn public_record(graph: &Graph, function: Id) -> Outcome<Id> {
    if let Some(Node::Function {
        returns: Type::Record(record),
        ..
    }) = graph.nodes.get(&function)
        && graph
            .function_memberships()
            .get(&function)
            .is_some_and(|member| member.exported)
    {
        return Ok(*record);
    }
    Err(failure(
        "expected_reference_record",
        function,
        "select a public function returning a record",
    ))
}

fn field_type(graph: &Graph, record: Id, field: Id) -> Outcome<Type> {
    if graph
        .record_fields(record)
        .is_some_and(|fields| fields.contains(&field))
        && let Some(Node::RecordField { ty, .. }) = graph.nodes.get(&field)
    {
        return Ok(*ty);
    }
    Err(failure(
        "invalid_reference_field",
        field,
        "select a field belonging to this record",
    ))
}
