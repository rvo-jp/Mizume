//! Agent schemas are projections of the input types that Serde accepts.
use super::super::protocol::Request;
use crate::{
    digest::{HEX_LEN, SHA256_PATTERN},
    model::{CAbiType, FileInputSource, FoldInput, FoldSource, ReadLimitScope},
};
use schemars::{JsonSchema, generate::SchemaSettings};
use serde_json::{Map, Value, json};
use std::{collections::BTreeSet, fmt::Write, sync::OnceLock};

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
        require_path_source(variant(&mut schema["$defs"]["Node"], "kind", "policy_path"));
        require_path_source(variant(&mut schema, "op", "bind_file_paths"));
        require_one_form(variant(&mut schema, "op", "complete_pinned_result"));
        variant(&mut schema["$defs"]["Node"], "kind", "policy_path_definition")
            ["properties"]["requirements"]["uniqueItems"] = json!(true);
        let file_input = variant(&mut schema["$defs"]["Node"], "kind", "with_file_input");
        let supplied = |field: &str| {
            json!({"required": [field], "properties": {field: {"not": {"type": "null"}}}})
        };
        file_input["oneOf"] = Value::Array(
            FileInputSource::KEYS.iter().map(|key| supplied(key)).collect(),
        );
        let fold = variant(&mut schema["$defs"]["Node"], "kind", "fold_file");
        fold["oneOf"] = json!(FoldSource::KEYS.map(supplied));
        fold["not"] = json!({"allOf": FoldSource::RANGE_BUDGET_CONFLICT.map(supplied)});
        let inputs: Vec<_> = FoldInput::KEYS.iter().map(|key| supplied(key)).collect();
        fold["allOf"] = json!([{"oneOf": inputs}]);
        let enabled = |field: &str| json!({"required":[field],"properties":{field:{"const":true}}});
        for name in ["FileTransform", "PairedLineOutput"] {
            let mut destinations = vec![supplied("path"), supplied("artifact"), enabled("candidate")];
            if name == "FileTransform" {
                destinations.push(enabled("stdout"));
            }
            let output = &mut schema["$defs"][name];
            output["oneOf"] = json!(destinations);
            output["if"] = enabled("stdout_on_dash");
            output["then"] = supplied("path");
        }
        schema["$defs"]["FileReadLimit"]["properties"]["scope"]["default"] =
            json!(ReadLimitScope::default());
        schema["$defs"]["FileReadLimit"]["not"] =
            json!({"allOf":[supplied("parameter"),supplied("role")]});
        c_abi_positions(&mut schema);
        let example = &mut schema["$defs"]["ReferenceExample"];
        example["properties"]["statement"]["minLength"] = json!(1);
        // An explicit null has the same meaning as absence for these fields.
        example["not"] = json!({"allOf":[supplied("with_argument"),supplied("with_arguments")]});
        example["if"] = json!({"anyOf":[supplied("with_argument"),supplied("with_arguments")]});
        example["then"] = json!({"required":["expected_result","statement"],"properties":{
            "expected_result":{"not":{"type":"null"}},"statement":{"type":"string"}}});
        schema
    })
}

fn c_abi_positions(schema: &mut Value) {
    let definitions = &mut schema["$defs"];
    let types: Vec<_> = definitions["CAbiType"]["enum"]
        .as_array()
        .expect("C ABI types")
        .iter()
        .map(|value| {
            let abi = serde_json::from_value::<CAbiType>(value.clone()).expect("serialized C type");
            (value, abi)
        })
        .collect();
    let supported = |accept: fn(CAbiType) -> bool| {
        types
            .iter()
            .filter_map(|&(value, abi)| accept(abi).then(|| value.clone()))
            .collect::<Vec<_>>()
    };
    let scalar = supported(|ty| ty.graph_type().is_native_scalar());
    let status = supported(CAbiType::is_release_status);
    let acquisition = supported(CAbiType::is_acquisition_parameter);
    definitions["CScalar"] = json!({"enum":scalar});
    definitions["CReleaseStatus"] = json!({"enum":status});
    definitions["CAcquisitionParameter"] = json!({"enum":acquisition});
    let scalar = reference("CScalar");
    let optional = json!({"anyOf":[reference("CReleaseStatus"),{"type":"null"}]});
    definitions["CSignature"]["properties"]["returns"] = scalar;
    definitions["CReleaseRetry"]["properties"]["fallback_returns"] = optional.clone();
    let resource = variant(&mut definitions["Node"], "kind", "c_resource");
    resource["properties"]["acquire_params"]["items"] = reference("CAcquisitionParameter");
    resource["properties"]["release_returns"] = optional;
}

fn variant<'a>(schema: &'a mut Value, tag: &str, name: &str) -> &'a mut Value {
    let index = variant_index(schema, tag, name).expect("known wire variant");
    &mut schema["oneOf"][index]
}

fn variant_index(schema: &Value, tag: &str, name: &str) -> Option<usize> {
    schema["oneOf"]
        .as_array()
        .expect("tagged wire enum")
        .iter()
        .position(|branch| branch["properties"][tag]["const"] == name)
}

fn constrain_sha256(property: &mut Value) {
    property["pattern"] = json!(SHA256_PATTERN);
    property["minLength"] = json!(HEX_LEN);
    property["maxLength"] = json!(HEX_LEN);
}

fn require_path_source(schema: &mut Value) {
    require_one_form(schema);
    schema["properties"]["requirements"]["uniqueItems"] = json!(true);
}

fn require_one_form(schema: &mut Value) {
    let forms = schema
        .as_object_mut()
        .expect("tagged choice schema")
        .remove("anyOf")
        .expect("choice forms");
    let cases = forms.as_array().expect("choice alternatives");
    let properties = schema["properties"]
        .as_object_mut()
        .expect("discriminator fields");
    for form in cases {
        properties.extend(
            form["properties"]
                .as_object()
                .expect("alternative fields")
                .clone(),
        );
    }
    schema["oneOf"] = Value::Array(
        cases
            .iter()
            .map(|form| json!({"required":form["required"]}))
            .collect(),
    );
    schema["additionalProperties"] = json!(false);
}

fn require_archive_pin(archive: &mut Value) {
    constrain_sha256(&mut archive["properties"]["sha256"]);
    let targets = &mut archive["properties"]["targets"];
    targets["type"] = json!("object"); // The custom deserializer rejects an explicit null.
    targets["minProperties"] = json!(1);
    for digest in targets["properties"]
        .as_object_mut()
        .expect("target names")
        .values_mut()
    {
        constrain_sha256(digest);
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

pub(in crate::agent) enum SchemaLookupError {
    UnknownItem,
    UnknownField,
}

#[derive(Clone, Copy)]
pub(in crate::agent) enum SchemaItem {
    Node,
    Edit,
}

impl SchemaItem {
    pub(in crate::agent) fn schema(
        self,
        name: &str,
        field: Option<&[String]>,
    ) -> Result<Value, SchemaLookupError> {
        let (schema, tag) = match self {
            Self::Node => (&edits()["$defs"]["Node"], "kind"),
            Self::Edit => (edits(), "op"),
        };
        let index = variant_index(schema, tag, name).ok_or(SchemaLookupError::UnknownItem)?;
        let mut shape = &schema["oneOf"][index];
        if let Some(field) = field {
            if field.is_empty() {
                return Err(SchemaLookupError::UnknownField);
            }
            for name in field {
                shape = schema_property(shape, name).ok_or(SchemaLookupError::UnknownField)?;
            }
        }
        let mut result = shape.clone();
        if result.is_object() {
            attach_definitions(&mut result);
        }
        Ok(result)
    }
}

fn schema_property<'a>(mut schema: &'a Value, name: &str) -> Option<&'a Value> {
    let mut followed = BTreeSet::new();
    loop {
        if let Some(properties) = schema.get("properties") {
            return properties.get(name);
        }
        if let Some(key) = definition_name(schema) {
            if !followed.insert(key) {
                return None;
            }
            schema = wire_definition(key)?;
            continue;
        }
        // Nullable wrappers have one actual shape. A choice between shapes
        // is left for the caller to inspect at the enclosing field.
        let alternatives = schema.get("anyOf")?.as_array()?;
        let mut shapes = alternatives
            .iter()
            .filter(|candidate| candidate["type"] != "null");
        schema = shapes.next()?;
        if shapes.next().is_some() {
            return None;
        }
    }
}

pub(super) fn reference(name: &str) -> Value {
    json!({"$ref":format!("#/$defs/{name}")})
}

fn definition_name(schema: &Value) -> Option<&str> {
    schema.get("$ref")?.as_str()?.strip_prefix("#/$defs/")
}

fn wire_definition(name: &str) -> Option<&'static Value> {
    edits()["$defs"].get(name)
}

pub(super) fn attach_definitions(schema: &mut Value) {
    fn collect(value: &Value, definitions: &mut Map<String, Value>) {
        match value {
            Value::Object(properties) => {
                if let Some(name) = definition_name(value)
                    && !definitions.contains_key(name)
                {
                    let definition = wire_definition(name)
                        .unwrap_or_else(|| panic!("missing schema definition {name}"));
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
    let mut definitions = match schema
        .as_object_mut()
        .expect("object schema")
        .remove("$defs")
    {
        Some(Value::Object(definitions)) => definitions,
        None => Map::new(),
        _ => unreachable!("schema definitions are an object"),
    };
    collect(schema, &mut definitions);
    if !definitions.is_empty() {
        schema["$defs"] = Value::Object(definitions);
    }
}

pub(in crate::agent) fn node_guide() -> &'static str {
    static GUIDE: OnceLock<String> = OnceLock::new();
    GUIDE.get_or_init(|| {
        let document = crate::agent::reference::source("NODES.md").expect("embedded node reference");
        // File-level authority describes repository edits, outside the protocol guide.
        let document = document
            .split_once('\n')
            .filter(|(line, _)| {
                matches!(
                    line.trim_end_matches('\r'),
                    "<!-- authority: user -->"
                        | "<!-- authority: agent -->"
                        | "<!-- authority: unknown -->"
                )
            })
            .map_or(document, |(_, body)| body);
        let mut guide = document.trim_end().to_owned();
        guide.push_str("\n\n## ノード一覧\n\n| `kind` | 必須フィールド | 任意フィールド |\n| --- | --- | --- |\n");
        for variant in edits()["$defs"]["Node"]["oneOf"].as_array().expect("node kinds") {
            let properties = variant["properties"].as_object().expect("node properties");
            let required = variant["required"].as_array().expect("required node fields");
            let alternatives: Vec<Vec<_>> = std::iter::once(variant)
                .chain(variant["allOf"].as_array().into_iter().flatten())
                .filter_map(|constraint| {
                    constraint["oneOf"]
                        .as_array()?
                        .iter()
                        .map(|form| match form["required"].as_array()?.as_slice() {
                            [field] if properties.contains_key(field.as_str()?) => field.as_str(),
                            _ => None,
                        })
                        .collect()
                })
                .collect();
            let fields = |mandatory| {
                let mut fields: Vec<_> = properties.keys()
                    .filter(|field| *field != "kind" && !alternatives.iter().flatten().any(|name| *name == field.as_str())
                        && required.iter().any(|name| name == field.as_str()) == mandatory)
                    .map(|field| format!("`{field}`")).collect();
                if mandatory {
                    fields.extend(alternatives.iter().map(|group| format!("{} のいずれか", group.iter()
                        .map(|field| format!("`{field}`")).collect::<Vec<_>>().join(" / "))));
                }
                fields.join(", ")
            };
            let name = properties["kind"]["const"].as_str().expect("node kind");
            writeln!(guide, "| `{name}` | {} | {} |", fields(true), fields(false)).unwrap();
        }
        guide
    })
}
