//! Rules that can be checked without a project or a host release policy.

use super::{Apply, DraftMode, MAX_EDITS};
use schemars::{Schema, json_schema};
use serde_json::{Value, json};
use std::{fmt::Write, ops::RangeInclusive};

const SNAPSHOT_SUFFIX: &str = ".spg.json";
const PIPELINE_PLAN: &str = "plan_c_byte_pipeline";
pub(super) const PIPELINE_PLAN_EDITS: usize = 1;
const PREFLIGHT_DIGEST: &str = "expected_preflight_sha256";
const PREFLIGHT_NONCE: &str = "preflight_allocation_nonce";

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

#[derive(Clone, Copy)]
pub(super) enum EditBatch {
    Apply(DraftMode),
    Deliver,
}

impl EditBatch {
    pub(super) fn edit_count(self) -> RangeInclusive<usize> {
        match self {
            Self::Apply(DraftMode::Discard) => 0..=0,
            Self::Deliver | Self::Apply(DraftMode::Resume) => 0..=MAX_EDITS,
            Self::Apply(DraftMode::Atomic | DraftMode::Keep) => 1..=MAX_EDITS,
        }
    }

    pub(super) fn has_changed_held_checks(self, args: &Apply) -> bool {
        matches!(self, Self::Apply(DraftMode::Resume | DraftMode::Discard))
            && (args.verify
                || args.reuse
                || args.repair_from_base
                || args.call_policy.is_some()
                || args.public_migration.is_some())
    }

    pub(super) fn can_plan_pipeline(self, verify: bool, edits: usize) -> bool {
        matches!(self, Self::Apply(DraftMode::Atomic)) && !verify && edits == PIPELINE_PLAN_EDITS
    }
}

fn enabled(field: &str) -> Value {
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
            "if":{"required":["edits"],"properties":{"edits":{"contains":{
                "required":["op"],"properties":{"op":{"const":PIPELINE_PLAN}}
            }}}},
            "then":{"not":{"required":["draft"]},"properties":{
                "verify":{"const":false},"edits":{"minItems":PIPELINE_PLAN_EDITS,"maxItems":PIPELINE_PLAN_EDITS}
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
                {"if":enabled("dry_run"),"then":enabled("retain_preflight")} ]}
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
        }
    ]);
}

pub(super) fn unbound_preflight_nonce(nonce: bool, digest: bool) -> Option<String> {
    (nonce && !digest).then(|| format!("{PREFLIGHT_NONCE} requires {PREFLIGHT_DIGEST}"))
}
