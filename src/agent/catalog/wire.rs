//! Agent schemas are projections of the input types that Serde accepts.
use crate::{
    model::{CAbiType, ReadLimitScope},
    protocol::Request,
};
use schemars::{JsonSchema, generate::SchemaSettings};
use serde_json::{Map, Value, json};
use std::{fmt::Write, sync::OnceLock};

pub(super) fn generate<T: JsonSchema>() -> Value {
    let mut schema = SchemaSettings::draft2020_12()
        .for_deserialize()
        .into_generator()
        .into_root_schema_for::<T>()
        .to_value();
    let root = schema.as_object_mut().expect("object schema");
    root.remove("$schema");
    root.remove("title");
    normalize_schema(&mut schema);
    schema
}

// The generated integer format is an annotation in Draft 2020-12. Enforce the
// same representable range even if a validator ignores format annotations.
fn normalize_schema(schema: &mut Value) {
    match schema {
        Value::Object(map) => {
            // Missing optional fields already express the default. A cursor
            // may be omitted but does not accept a literal null.
            if map.get("default").is_some_and(Value::is_null) {
                map.remove("default");
            }
            let limits = match map.get("format").and_then(Value::as_str) {
                Some("int8") => Some((json!(i8::MIN), json!(i8::MAX))),
                Some("int16") => Some((json!(i16::MIN), json!(i16::MAX))),
                Some("int32") => Some((json!(i32::MIN), json!(i32::MAX))),
                Some("int64") => Some((json!(i64::MIN), json!(i64::MAX))),
                Some("int") => Some((json!(isize::MIN), json!(isize::MAX))),
                Some("uint8") => Some((json!(0), json!(u8::MAX))),
                Some("uint16") => Some((json!(0), json!(u16::MAX))),
                Some("uint32") => Some((json!(0), json!(u32::MAX))),
                Some("uint64") => Some((json!(0), json!(u64::MAX))),
                Some("uint") => Some((json!(0), json!(usize::MAX))),
                _ => None,
            };
            if let Some((minimum, maximum)) = limits {
                map.remove("format");
                map.entry("minimum").or_insert(minimum);
                map.entry("maximum").or_insert(maximum);
            }
            map.values_mut().for_each(normalize_schema);
        }
        Value::Array(items) => items.iter_mut().for_each(normalize_schema),
        _ => {}
    }
}

pub(super) fn edits() -> &'static Value {
    static EDITS: OnceLock<Value> = OnceLock::new();
    EDITS.get_or_init(|| {
        let mut schema = generate::<Request>();
        let requirement = variant(&mut schema["$defs"]["Node"], "kind", "requirement");
        requirement["properties"]["file_read_limits"]["minItems"] = json!(1);
        require_archive_pin(variant(
            &mut schema["$defs"]["Node"],
            "kind",
            "native_archive",
        ));
        require_archive_pin(variant(&mut schema, "op", "update_native_archive"));
        let limit = schema["$defs"]["FileReadLimit"]
            .as_object_mut()
            .expect("file read limit schema");
        let per_invocation = ReadLimitScope::PerInvocation;
        limit["properties"]["scope"]["default"] = json!(ReadLimitScope::default());
        limit.insert(
            "if".into(),
            json!({"required":["scope"],"properties":{"scope":{"const":per_invocation}}}),
        );
        limit.insert(
            "then".into(),
            json!({"properties":{"max_bytes":{"maximum":per_invocation.max_bytes()}}}),
        );
        limit.insert(
            "else".into(),
            json!({"properties":{"max_bytes":{"maximum":ReadLimitScope::PerRead.max_bytes()}}}),
        );
        c_scalar_positions(&mut schema);
        let example = &mut schema["$defs"]["ReferenceExample"];
        example["properties"]["statement"]["minLength"] = json!(1);
        // An explicit null has the same meaning as absence for these fields.
        let supplied =
            |field: &str| json!({"required":[field],"properties":{field:{"not":{"type":"null"}}}});
        example["not"] = json!({"allOf":[supplied("with_argument"),supplied("with_arguments")]});
        example["if"] = json!({"anyOf":[supplied("with_argument"),supplied("with_arguments")]});
        example["then"] = json!({"required":["expected_result","statement"],"properties":{
            "expected_result":{"not":{"type":"null"}},"statement":{"type":"string"}}});
        schema
    })
}

fn c_scalar_positions(schema: &mut Value) {
    let definitions = &mut schema["$defs"];
    let scalar: Vec<_> = definitions["CAbiType"]["enum"]
        .as_array()
        .expect("C ABI types")
        .iter()
        .filter(|value| {
            serde_json::from_value::<CAbiType>((*value).clone())
                .expect("serialized C type")
                .graph_type()
                .is_native_scalar()
        })
        .collect();
    definitions["CScalar"] = json!({"enum":scalar});
    let scalar = reference("CScalar");
    let optional = json!({"anyOf":[scalar,{"type":"null"}]});
    definitions["CSignature"]["properties"]["returns"] = scalar.clone();
    definitions["CReleaseRetry"]["properties"]["fallback_returns"] = optional.clone();
    let resource = variant(&mut definitions["Node"], "kind", "c_resource");
    resource["properties"]["acquire_params"]["items"] = scalar;
    resource["properties"]["release_returns"] = optional;
}

fn variant<'a>(schema: &'a mut Value, tag: &str, name: &str) -> &'a mut Value {
    schema["oneOf"]
        .as_array_mut()
        .expect("tagged wire enum")
        .iter_mut()
        .find(|branch| branch["properties"][tag]["const"] == name)
        .expect("known wire variant")
}

fn require_archive_pin(archive: &mut Value) {
    archive["properties"]["sha256"]["pattern"] = json!("^[0-9a-f]{64}$");
    let targets = &mut archive["properties"]["targets"];
    targets["type"] = json!("object"); // The custom deserializer rejects an explicit null.
    targets["minProperties"] = json!(1);
    for digest in targets["properties"]
        .as_object_mut()
        .expect("target names")
        .values_mut()
    {
        digest["pattern"] = json!("^[0-9a-f]{64}$");
    }
    archive["oneOf"] = json!([
        {"required":["sha256"],"properties":{"sha256":{"type":"string"}}},
        {"required":["targets"]}
    ]);
}

pub(super) fn edit_names() -> Value {
    let names: Vec<_> = edits()["oneOf"]
        .as_array()
        .expect("wire operations")
        .iter()
        .map(|variant| &variant["properties"]["op"]["const"])
        .collect();
    json!({"enum":names})
}

pub(in crate::agent) fn item_schema(tag: &str, name: &str) -> Option<Value> {
    let schema = if tag == "kind" {
        &edits()["$defs"]["Node"]
    } else {
        edits()
    };
    let mut shape = schema["oneOf"]
        .as_array()?
        .iter()
        .find(|variant| variant["properties"][tag]["const"] == name)?
        .clone();
    attach_definitions(&mut shape);
    Some(shape)
}

pub(super) fn reference(name: &str) -> Value {
    json!({"$ref":format!("#/$defs/{name}")})
}

pub(super) fn attach_definitions(schema: &mut Value) {
    fn collect(value: &Value, definitions: &mut Map<String, Value>) {
        match value {
            Value::Object(properties) => {
                if let Some(name) = properties
                    .get("$ref")
                    .and_then(Value::as_str)
                    .and_then(|path| path.strip_prefix("#/$defs/"))
                    && !definitions.contains_key(name)
                {
                    let definition = &edits()["$defs"][name];
                    assert!(!definition.is_null(), "missing schema definition {name}");
                    definitions.insert(name.to_owned(), definition.clone());
                    collect(definition, definitions);
                }
                for child in properties.values() {
                    collect(child, definitions);
                }
            }
            Value::Array(items) => items.iter().for_each(|item| collect(item, definitions)),
            _ => {}
        }
    }
    let mut definitions = Map::new();
    collect(schema, &mut definitions);
    if !definitions.is_empty() {
        schema["$defs"] = Value::Object(definitions);
    }
}

pub(in crate::agent) fn node_guide() -> &'static str {
    static GUIDE: OnceLock<String> = OnceLock::new();
    GUIDE.get_or_init(|| {
        let mut guide = include_str!("../../../docs/NODES.md").trim_end().to_owned();
        guide.push_str("\n\n## ノード一覧\n\n| `kind` | 必須フィールド | 任意フィールド |\n| --- | --- | --- |\n");
        for variant in edits()["$defs"]["Node"]["oneOf"].as_array().expect("node kinds") {
            let properties = variant["properties"].as_object().expect("node properties");
            let required = variant["required"].as_array().expect("required node fields");
            let fields = |mandatory| {
                properties.keys().filter(|field| *field != "kind" && required.iter().any(|name| name == field.as_str()) == mandatory)
                    .map(|field| format!("`{field}`")).collect::<Vec<_>>().join(", ")
            };
            let name = properties["kind"]["const"].as_str().expect("node kind");
            writeln!(guide, "| `{name}` | {} | {} |", fields(true), fields(false)).unwrap();
        }
        guide
    })
}
