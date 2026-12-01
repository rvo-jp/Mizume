//! Rules that can be checked without a project or a host release policy.

use super::{DraftMode, MAX_EDITS};
use crate::{
    digest::{HEX_LEN, SHA256_PATTERN},
    kernel::{BatchVerification, EditChecks, Outcome, failure},
    model::{Id, MAX_EXACT_JSON_INTEGER, Node},
    native::Artifact,
    protocol::Request,
};
use schemars::{Schema, json_schema};
use serde_json::{Value, json};
use std::{fmt::Write, ops::RangeInclusive};

const SNAPSHOT_SUFFIX: &str = ".spg.json";
const PIPELINE_PLAN: &str = "plan_c_byte_pipeline";
pub(super) const PIPELINE_PLAN_EDITS: usize = 1;
const PREFLIGHT_DIGEST: &str = "expected_preflight_sha256";
const PREFLIGHT_NONCE: &str = "preflight_allocation_nonce";

const SINGLE_OPERATION: &[&str] = &[
    "complete_dispatch",
    "merge_literals",
    "repair_literal",
    "repair_from_snapshot",
    "restore_result_fields",
];
const CALL_COMPLETION: &str = "complete_call";
const COMPLETION: &[&str] = &["complete_affine", CALL_COMPLETION, "complete_integer_holes"];
pub(super) const DIRECT_EDITS: &[&str] = &[
    "insert",
    "replace",
    "remove",
    "set_entry",
    "set_requirement_retained",
];

pub(super) fn has_unsafe_integer(value: &Value) -> bool {
    match value {
        Value::Number(number) => number
            .as_u64()
            .or_else(|| number.as_i64().map(i64::unsigned_abs))
            .is_some_and(|magnitude| magnitude > MAX_EXACT_JSON_INTEGER),
        Value::Array(items) => items.iter().any(has_unsafe_integer),
        Value::Object(fields) => fields.values().any(has_unsafe_integer),
        _ => false,
    }
}

pub(super) fn sha256_schema(_: &mut schemars::SchemaGenerator) -> Schema {
    json_schema!({"type":"string","pattern":SHA256_PATTERN,"minLength":HEX_LEN,"maxLength":HEX_LEN})
}

pub(super) fn snapshot_fingerprint(generator: &mut schemars::SchemaGenerator) -> Schema {
    let mut schema = sha256_schema(generator);
    schema.ensure_object().insert("description".into(), json!(
        "Optional base fingerprint from overview with include_snapshot_sha256:true. Use with the revision when resuming across sessions."
    ));
    schema
}

pub(super) fn valid_output_name(name: &str) -> bool {
    let safe = |byte: u8| byte.is_ascii_alphanumeric() || b"_-".contains(&byte);
    let mut bytes = name.bytes();
    bytes.next().is_some_and(safe)
        && bytes.all(|byte| safe(byte) || byte == b'.')
        && !name.to_ascii_lowercase().ends_with(SNAPSHOT_SUFFIX)
}

pub(super) fn schema_for_output_name(_: &mut schemars::SchemaGenerator) -> Schema {
    output_name_schema()
}

pub(super) fn output_name_schema() -> Schema {
    let mut reserved = String::new();
    for character in SNAPSHOT_SUFFIX.chars() {
        if character == '.' {
            reserved.push_str(r"\.");
        } else {
            write!(reserved, "[{}{character}]", character.to_ascii_uppercase()).unwrap();
        }
    }
    reserved.push('$');
    json_schema!({"type":"string","pattern":"^[A-Za-z0-9_-]","not":{"anyOf":[
        {"pattern":"[^A-Za-z0-9_.-]"},{"pattern":reserved}
    ]}})
}

pub(super) fn schema_for_shared_library_name(_: &mut schemars::SchemaGenerator) -> Schema {
    let mut name = output_name_schema();
    if let Some(pattern) = Artifact::Dylib.output_name_pattern() {
        name.ensure_object()
            .insert("allOf".into(), json!([{"pattern":pattern}]));
    }
    name
}

pub(super) fn restrict_artifact_output(schema: &mut Value) {
    let kinds = schema["properties"]["artifact"]["enum"]
        .as_array()
        .expect("artifact choices");
    let rules = kinds
        .iter()
        .filter_map(|kind| {
            let artifact: Artifact =
                serde_json::from_value(kind.clone()).expect("known artifact type");
            let pattern = artifact.output_name_pattern()?;
            Some(json!({
                "if":{"required":["artifact"],"properties":{"artifact":{"const":kind}}},
                "then":{"properties":{"output":{"pattern":pattern}}}
            }))
        })
        .collect::<Vec<_>>();
    schema
        .as_object_mut()
        .expect("tool object")
        .entry("allOf")
        .or_insert_with(|| json!([]))
        .as_array_mut()
        .expect("tool constraints")
        .extend(rules);
}

#[derive(Clone, Copy)]
pub(super) enum EditBatch {
    Apply(DraftMode),
    Deliver,
}

impl EditBatch {
    pub(super) fn validate(
        self,
        edits: &[Request],
        checks: &EditChecks,
    ) -> Outcome<BatchVerification> {
        let mode = match self {
            Self::Apply(mode) => mode,
            Self::Deliver => DraftMode::Atomic,
        };
        if matches!(mode, DraftMode::Resume | DraftMode::Discard)
            && (checks.verify
                || checks.reuse
                || checks.repair_from_base
                || checks.policy.is_some()
                || checks.migration.is_some())
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "a held draft uses the checks provided with its initial edit",
            ));
        }
        let count = self.edit_count();
        if !count.contains(&edits.len()) {
            let message = if mode == DraftMode::Discard {
                "discard requires an empty edit list".to_owned()
            } else {
                format!("send {} to {} edits", count.start(), count.end())
            };
            return Err(failure("invalid_edit_count", None, message));
        }
        if edits
            .iter()
            .any(|edit| matches!(edit, Request::PlanCBytePipeline(_)))
            && !self.can_plan_pipeline(checks.verify, edits.len())
        {
            return Err(failure(
                "invalid_pipeline_plan",
                None,
                "prepare a byte pipeline plan as a sole apply edit, then approve it before delivery",
            ));
        }
        let completion = edits.iter().enumerate().find_map(|(index, edit)| {
            let target = match edit {
                Request::CompleteCall { function, .. }
                | Request::CompleteAffine { function, .. } => *function,
                Request::CompleteIntegerHoles(spec) => spec.function,
                _ => return None,
            };
            Some((index, target))
        });
        if let Some((index, target)) = completion {
            let call = matches!(edits[index], Request::CompleteCall { .. });
            let invalid = if index + 1 != edits.len() {
                Some((
                    index,
                    "place the completion after all of its saved examples",
                ))
            } else {
                edits[..index]
                    .iter()
                    .position(|edit| {
                        !(is_direct_acceptance_example(edit, target)
                            || call && is_direct_result_proof(edit, target))
                    })
                    .map(|example| (example, if call {
                        "use a retained direct result example or an approved result proof for this function"
                    } else {
                        "use a retained result example for this function without a native substitution"
                    }))
            };
            if let Some((index, message)) = invalid {
                let mut diagnostics = failure("invalid_edit", Some(target), message);
                diagnostics[0].edit = Some(index);
                return Err(diagnostics);
            }
        }
        let restores_fields = matches!(edits, [Request::RestoreResultFields { .. }]);
        let verification = if restores_fields {
            BatchVerification::RecheckExamples
        } else if completion.is_some()
            || matches!(
                edits,
                [Request::RepairLiteral {}
                    | Request::RepairFromSnapshot { .. }
                    | Request::MergeLiterals { .. }
                    | Request::CompleteDispatch { .. }]
            )
        {
            BatchVerification::VerifiedEdit
        } else {
            BatchVerification::Ordinary
        };
        if verification.is_specialized() && mode != DraftMode::Atomic {
            return Err(failure(
                "invalid_arguments",
                None,
                "a verified repair or merge runs as a standalone atomic edit",
            ));
        }
        if checks.reuse && (!checks.verify || verification.is_specialized()) {
            return Err(failure(
                "invalid_arguments",
                None,
                "reuse requires verify:true on ordinary structural edits",
            ));
        }
        if checks.repair_from_base && (!checks.verify || verification.is_specialized()) {
            return Err(failure(
                "invalid_arguments",
                None,
                "repair_from_base requires verify:true on ordinary structural edits",
            ));
        }
        if !verification.is_specialized()
            && let Some(index) = edits.iter().position(|edit| !is_ordinary_edit(edit))
        {
            let mut diagnostics = failure(
                "invalid_edit",
                None,
                "expected a supported structural edit or a sole verified synthesis, repair, or merge edit; see describe for the complete schema",
            );
            diagnostics[0].edit = Some(index);
            return Err(diagnostics);
        }
        Ok(verification)
    }

    fn edit_count(self) -> RangeInclusive<usize> {
        match self {
            Self::Apply(DraftMode::Discard) => 0..=0,
            Self::Deliver | Self::Apply(DraftMode::Resume) => 0..=MAX_EDITS,
            Self::Apply(DraftMode::Atomic | DraftMode::Keep) => 1..=MAX_EDITS,
        }
    }

    fn can_plan_pipeline(self, verify: bool, edits: usize) -> bool {
        matches!(self, Self::Apply(DraftMode::Atomic)) && !verify && edits == PIPELINE_PLAN_EDITS
    }
}

fn is_direct_acceptance_example(edit: &Request, target: Id) -> bool {
    match edit {
        Request::DeriveExample(spec) => spec.retained_direct_for(target),
        Request::Insert {
            node:
                Node::Requirement {
                    targets,
                    retained: true,
                    expected_result: Some(_),
                    substitute: None,
                    ..
                },
        } => targets.as_slice() == [target],
        _ => false,
    }
}

fn is_direct_result_proof(edit: &Request, target: Id) -> bool {
    matches!(edit, Request::Insert { node: Node::Requirement {
        targets, retained: true, preserve_result_from, postcondition, ..
    }} if targets.as_slice() == [target] && (preserve_result_from.is_some() || postcondition.is_some()))
}

pub(super) fn direct_edits_schema(_: &mut schemars::SchemaGenerator) -> Schema {
    json_schema!({
        "type":"array", "maxItems":MAX_EDITS,
        "items":{"type":"object","required":["op"],"properties":{"op":{"enum":DIRECT_EDITS}}}
    })
}

pub(super) fn is_direct_edit(edit: &Request) -> bool {
    matches!(
        edit,
        Request::Insert { .. }
            | Request::Replace { .. }
            | Request::Remove { .. }
            | Request::SetEntry { .. }
            | Request::SetRequirementRetained { .. }
    )
}

fn is_ordinary_edit(edit: &Request) -> bool {
    is_direct_edit(edit)
        || matches!(
            edit,
            Request::ExportFunction { .. }
                | Request::ImportModule { .. }
                | Request::UpdateModule { .. }
                | Request::AssembleComponent { .. }
                | Request::DeriveExample(_)
                | Request::DeriveCompatibilityPredicate(_)
                | Request::InheritReferenceExamples(_)
                | Request::EnforceFilePolicy { .. }
                | Request::EnforceCallScope { .. }
                | Request::EnforceParameterFlow { .. }
                | Request::ImplementDelegation { .. }
                | Request::ImplementByteFold { .. }
                | Request::ImplementFileFold(_)
                | Request::ImplementFileReductions(_)
                | Request::ExtractParameter { .. }
                | Request::PropagateParameter(_)
                | Request::ChangeCallArgument(_)
                | Request::IntroduceVariant(_)
                | Request::PackParameters(_)
                | Request::ScaffoldSumMatch { .. }
                | Request::ExtendSum(_)
                | Request::ExposeReturnDetails(_)
                | Request::BindCArgument(_)
                | Request::InheritCExamples { .. }
                | Request::ImportCHeader { .. }
                | Request::UpdateNativeArchive { .. }
                | Request::ExportCHeader { .. }
                | Request::DeclareCContracts { .. }
                | Request::RetainCObservations { .. }
                | Request::ExportCBytePipelines(_)
                | Request::PlanCBytePipeline(_)
        )
}

fn contains_edit(operations: &[&str]) -> Value {
    let kind = edit_kinds(operations);
    json!({"required":["edits"],"properties":{"edits":{"contains":kind}}})
}

fn edit_kinds(operations: &[&str]) -> Value {
    json!({"required":["op"],"properties":{"op":{"enum":operations}}})
}

fn single_operation() -> Value {
    json!({"if":contains_edit(SINGLE_OPERATION),"then":{"properties":{"edits":{"maxItems":1}}}})
}

pub(super) fn completion_batch() -> Value {
    let completion = edit_kinds(COMPLETION);
    let direct_example = json!({
        "required":["expected_result"],
        "properties":{"expected_result":{"not":{"type":"null"}},"substitute":{"type":"null"}}
    });
    let result_proofs = ["preserve_result_from", "postcondition"]
        .map(|field| json!({"required":[field],"properties":{(field):{"not":{"type":"null"}}}}));
    json!({
        "if":contains_edit(COMPLETION),
        "then":{"properties":{"edits":{
            "contains":completion,"maxContains":1,
            "description":"Put the completion last. Preceding edits must retain direct result examples for the same function without a native substitution. complete_call also accepts retained result proofs for that function.",
            "items":{"anyOf":[completion,{
                "required":["op","retained"],"properties":{
                    "op":{"const":"derive_example"},"retained":{"const":true},"substitute":{"type":"null"}
                }
            },{
                "required":["op","node"],"properties":{"op":{"const":"insert"},"node":{
                    "type":"object","required":["kind","retained","targets"],
                    "properties":{"kind":{"const":"requirement"},"retained":{"const":true},
                        "targets":{"type":"array","minItems":1,"maxItems":1}
                    },
                    "anyOf":[direct_example,result_proofs[0],result_proofs[1]]
                }}
            }]},
            "if":{"contains":edit_kinds(&[CALL_COMPLETION])},
            "else":{"items":{
                "if":edit_kinds(&["insert"]),
                "then":{"properties":{"node":direct_example}}
            }}
        }}}
    })
}

pub(super) fn enabled(field: &str) -> Value {
    json!({"required":[field],"properties":{(field):{"const":true}}})
}

fn without_fields(fields: &[&str]) -> Value {
    let fields: Vec<_> = fields
        .iter()
        .map(|field| json!({"required":[field]}))
        .collect();
    json!({"not":{"anyOf":fields}})
}

pub(super) fn apply_constraints(schema: &mut Value) {
    let standard = EditBatch::Apply(DraftMode::Atomic).edit_count();
    let discard = EditBatch::Apply(DraftMode::Discard).edit_count();
    let held = json!({"required":["draft"],"properties":{"draft":{"enum":["resume","discard"]}}});
    let mut retained_checks = without_fields(&["call_policy", "public_migration"]);
    retained_checks["properties"] = json!({
        "verify":{"const":false}, "reuse":{"const":false}, "repair_from_base":{"const":false}
    });
    schema["allOf"] = json!([
        {
            "if":{"not":held},
            "then":{"properties":{"edits":{"minItems":standard.start()}}}
        },
        {
            "if":{"required":["draft"],"properties":{"draft":{"const":"discard"}}},
            "then":{"properties":{"edits":{"maxItems":discard.end()}}}
        },
        {"if":held,"then":retained_checks},
        {"if":{"anyOf":[enabled("reuse"), enabled("repair_from_base")]}, "then":enabled("verify")},
        {
            "if":contains_edit(&[PIPELINE_PLAN]),
            "then":{"not":{"required":["draft"]},"properties":{
                "verify":{"const":false},"edits":{"minItems":PIPELINE_PLAN_EDITS,"maxItems":PIPELINE_PLAN_EDITS}
            }}
        },
        single_operation(),
        {
            "if":{"anyOf":[contains_edit(SINGLE_OPERATION),contains_edit(COMPLETION)]},
            "then":{"not":{"required":["draft"]},"properties":{
                "reuse":{"const":false},"repair_from_base":{"const":false}
            }}
        },
        {
            "if":{"required":["operation_id"],"properties":{"operation_id":{"type":"string"}}},
            "then":{"required":["snapshot_sha256"],"not":{"required":["draft"]},"properties":{
                "snapshot_sha256":{"type":"string"},"verify":{"const":false},
                "reuse":{"const":false},"repair_from_base":{"const":false},
                "call_policy":{"type":"null"},"public_migration":{"type":"null"},
                "edits":{"items":{"properties":{"op":{"enum":["insert","replace","remove","set_entry"]}}}}
            }}
        }
    ]);
}

pub(super) fn delivery_constraints(schema: &mut Value) {
    let items = &mut schema["properties"]["edits"]["items"];
    if let Some(variants) = items.get_mut("oneOf").and_then(Value::as_array_mut) {
        variants.retain(|variant| variant["properties"]["op"]["const"] != PIPELINE_PLAN);
    } else if let Some(names) = items["properties"]["op"]["enum"].as_array_mut() {
        names.retain(|name| name != PIPELINE_PLAN);
    }
    schema["dependentRequired"] = json!({(PREFLIGHT_NONCE):[PREFLIGHT_DIGEST]});
    let fold_options = without_fields(&[
        "max_fold_buffer_bytes",
        "fold_lookup_budget_bytes",
        "fold_parallel_lanes",
    ]);
    schema["allOf"] = json!([
        {"if":enabled("dry_run"),"then":without_fields(&[PREFLIGHT_DIGEST])},
        {"if":enabled("retain_preflight"),"then":enabled("dry_run")},
        {
            "if":{"required":["selection"]},
            "then":{"allOf":[without_fields(&[PREFLIGHT_DIGEST]),
                {"if":enabled("dry_run"),"then":enabled("retain_preflight")},
                {"properties":{"edits":{"items":{"properties":{"op":{"enum":DIRECT_EDITS}}}}}} ]}
        },
        {
            "if":{"required":["artifact"],"properties":{"artifact":{"not":{"const":"executable"}}}},
            "then":fold_options
        },
        {
            "if":enabled("export_library_evidence"),
            "then":{"properties":{"artifact":{"not":{"const":"executable"}}}}
        },
        {
            "if":{"required":["revise_requirements"],"properties":{"revise_requirements":{"minItems":1}}},
            "then":without_fields(&["revise_requirements_for"])
        },
        single_operation()
    ]);
    restrict_artifact_output(schema);
}

pub(super) fn unbound_preflight_nonce(nonce: bool, digest: bool) -> Option<String> {
    (nonce && !digest).then(|| format!("{PREFLIGHT_NONCE} requires {PREFLIGHT_DIGEST}"))
}
