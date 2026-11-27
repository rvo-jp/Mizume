//! Derive the fields of agent-visible nodes and edits from their Serde types.
use crate::{model::Node, protocol::Request};
use schemars::{JsonSchema, generate::SchemaSettings};
use serde_json::{Map, Value, json};
use std::{collections::BTreeMap, fmt::Write, sync::OnceLock};

struct Variant {
    name: String,
    properties: Map<String, Value>,
    required: Vec<String>,
}

struct Tagged {
    tag: &'static str,
    variants: Vec<Variant>,
}

impl Tagged {
    fn from_type<T: JsonSchema>(tag: &'static str) -> Self {
        let schema = SchemaSettings::draft2020_12()
            .for_deserialize()
            .with(|settings| settings.inline_subschemas = true)
            .into_generator()
            .into_root_schema_for::<T>()
            .to_value();
        let variants = schema["oneOf"]
            .as_array()
            .or_else(|| schema["anyOf"].as_array())
            .expect("a tagged wire enum has a schema per variant");
        let mut parsed = Vec::new();
        for variant in variants {
            let mut properties = variant["properties"]
                .as_object()
                .expect("wire variants have named fields")
                .clone();
            let discriminator = properties.remove(tag).expect("wire variants are tagged");
            let name = discriminator["const"]
                .as_str()
                .expect("wire variant tags are strings")
                .to_owned();
            let required = variant["required"]
                .as_array()
                .expect("wire variants require a tag")
                .iter()
                .map(|field| field.as_str().expect("required fields are named"))
                .filter(|&field| field != tag)
                .map(str::to_owned)
                .collect();
            parsed.push(Variant {
                name,
                properties,
                required,
            });
        }
        Self {
            tag,
            variants: parsed,
        }
    }

    fn names(&self) -> Value {
        json!({"enum":self.variants.iter().map(|variant| &variant.name).collect::<Vec<_>>()})
    }

    // The catalog displays each shared property once. Generated conditions
    // then specify which fields belong to each variant and which are required.
    fn apply(&self, schema: &mut Value) {
        let properties = schema["properties"]
            .as_object_mut()
            .expect("catalog properties");
        let mut fields: BTreeMap<&String, Vec<&Value>> = BTreeMap::new();
        let mut shapes = BTreeMap::<_, Vec<&str>>::new();
        for variant in &self.variants {
            for (field, schema) in &variant.properties {
                let schemas = fields.entry(field).or_default();
                if !schemas.contains(&schema) {
                    schemas.push(schema);
                }
            }
            let allowed: Vec<_> = std::iter::once(self.tag)
                .chain(variant.properties.keys().map(String::as_str))
                .collect();
            shapes
                .entry((allowed, &variant.required))
                .or_default()
                .push(&variant.name);
        }
        properties.retain(|name, _| fields.contains_key(name));
        for (field, schemas) in fields {
            properties
                .entry(field.clone())
                .or_insert_with(|| match schemas.as_slice() {
                    [only] => (*only).clone(),
                    _ => json!({"anyOf":schemas}),
                });
        }
        properties.insert(self.tag.to_owned(), self.names());
        let mut alternatives = Vec::new();
        for ((allowed, required), names) in shapes {
            let tag = match names.as_slice() {
                [only] => json!({"const":only}),
                _ => json!({"enum":names}),
            };
            let mut shape = json!({"properties":{self.tag:tag},"propertyNames":{"enum":allowed}});
            if !required.is_empty() {
                shape["required"] = json!(required);
            }
            alternatives.push(shape);
        }
        schema["oneOf"] = json!(alternatives);
    }
}

fn nodes() -> &'static Tagged {
    static NODES: OnceLock<Tagged> = OnceLock::new();
    NODES.get_or_init(|| Tagged::from_type::<Node>("kind"))
}

pub(super) fn apply_nodes(schema: &mut Value) {
    nodes().apply(schema);
}

pub(super) fn apply_edits(schema: &mut Value) {
    static EDITS: OnceLock<Tagged> = OnceLock::new();
    EDITS
        .get_or_init(|| Tagged::from_type::<Request>("op"))
        .apply(schema);
}

pub(in crate::agent) fn node_guide() -> &'static str {
    static GUIDE: OnceLock<String> = OnceLock::new();
    GUIDE.get_or_init(|| {
        let mut guide = include_str!("../../../docs/NODES.md").trim_end().to_owned();
        guide.push_str("\n\n## ノード一覧\n\n| `kind` | 必須フィールド | 任意フィールド |\n| --- | --- | --- |\n");
        for variant in &nodes().variants {
            let fields = |required| {
                variant.properties.keys()
                    .filter(|field| variant.required.contains(field) == required)
                    .map(|field| format!("`{field}`"))
                    .collect::<Vec<_>>().join(", ")
            };
            writeln!(guide, "| `{}` | {} | {} |", variant.name, fields(true), fields(false)).unwrap();
        }
        guide
    })
}
