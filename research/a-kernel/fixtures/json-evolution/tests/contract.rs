use std::borrow::Cow;

use schemars::{JsonSchema, Schema, SchemaGenerator, generate::SchemaSettings};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value, json};

#[derive(Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
struct Limit {
    limit: u8,
}

#[derive(Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
struct IdList {
    ids: Vec<u8>,
}

#[derive(Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Pinned {
    limit: u8,
    zone: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(untagged)]
enum LegacyV2 {
    Limit(Limit),
    Ids(IdList),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Prior {
    V1,
    V2,
    Opaque,
}

#[derive(Debug, PartialEq, Eq)]
enum Action {
    Limit(Limit),
    Ids(IdList),
    Pinned(Pinned),
}

fn wire_schema<T: JsonSchema>() -> Value {
    serde_json::to_value(
        SchemaSettings::draft2020_12()
            .with(|settings| settings.inline_subschemas = true)
            .into_generator()
            .into_root_schema_for::<T>(),
    )
    .unwrap()
}

impl Prior {
    fn registered_schema(self) -> Option<Value> {
        match self {
            Self::V1 => Some(wire_schema::<Limit>()),
            Self::V2 => Some(wire_schema::<LegacyV2>()),
            Self::Opaque => None,
        }
    }

    fn read(self, input: &Value) -> Option<Action> {
        match self {
            Self::V1 => serde_json::from_value(input.clone())
                .ok()
                .map(Action::Limit),
            Self::V2 => match serde_json::from_value(input.clone()).ok()? {
                LegacyV2::Limit(limit) => Some(Action::Limit(limit)),
                LegacyV2::Ids(ids) => Some(Action::Ids(ids)),
            },
            Self::Opaque => serde_json::from_value(input.clone())
                .ok()
                .map(|Opaque(limit)| Action::Limit(limit)),
        }
    }
}

struct Opaque(Limit);

impl<'de> Deserialize<'de> for Opaque {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let _ = Value::deserialize(deserializer)?;
        Ok(Self(Limit { limit: 0 }))
    }
}

impl JsonSchema for Opaque {
    fn schema_name() -> Cow<'static, str> {
        Limit::schema_name()
    }

    fn json_schema(generator: &mut SchemaGenerator) -> Schema {
        Limit::json_schema(generator)
    }
}

#[derive(Debug, PartialEq, Eq)]
enum Refusal {
    NoPrior,
    OpaquePrior,
    NoDisjointMarker,
}

struct Envelope {
    marker: String,
    prior: Vec<Prior>,
}

impl Envelope {
    // The registered shapes are plain object decoders and ordered unions of
    // those decoders. A schema provided by an arbitrary handler is not evidence.
    fn plan(prior: &[Prior], approved_markers: &[&str]) -> Result<Self, Refusal> {
        if prior.is_empty() {
            return Err(Refusal::NoPrior);
        }
        let schemas = prior
            .iter()
            .map(|reader| reader.registered_schema())
            .collect::<Option<Vec<_>>>()
            .ok_or(Refusal::OpaquePrior)?;
        let marker = approved_markers
            .iter()
            .copied()
            .find(|marker| {
                schemas
                    .iter()
                    .all(|shape| excludes_single_key(shape, marker))
            })
            .ok_or(Refusal::NoDisjointMarker)?;
        Ok(Self {
            marker: marker.to_owned(),
            prior: prior.to_vec(),
        })
    }

    fn write(&self, value: &Pinned) -> Value {
        Value::Object(Map::from_iter([(self.marker.clone(), json!(value))]))
    }

    fn read(&self, prior: Prior, input: &Value) -> Option<Action> {
        if !self.prior.contains(&prior) {
            return None;
        }
        if let Some(action) = prior.read(input) {
            return Some(action);
        }

        let envelope = input.as_object().filter(|fields| fields.len() == 1)?;
        let payload = envelope.get(&self.marker)?;
        serde_json::from_value(payload.clone())
            .ok()
            .map(Action::Pinned)
    }
}

fn excludes_single_key(shape: &Value, marker: &str) -> bool {
    if let Some(cases) = shape["anyOf"].as_array() {
        return !cases.is_empty() && cases.iter().all(|case| excludes_single_key(case, marker));
    }
    shape["type"] == "object"
        && shape["required"].as_array().is_some_and(|required| {
            required.iter().all(Value::is_string)
                && required.iter().any(|key| key.as_str() != Some(marker))
        })
}

#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(untagged)]
#[schemars(title = "ReportRequest")]
enum Prepend {
    Pinned(Pinned),
    Limit(Limit),
    Ids(IdList),
}

#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(untagged)]
#[schemars(title = "ReportRequest")]
enum Append {
    Limit(Limit),
    Ids(IdList),
    Pinned(Pinned),
}

fn schema_without_case_order<T: JsonSchema>() -> Value {
    let mut schema = wire_schema::<T>();
    schema["anyOf"]
        .as_array_mut()
        .unwrap()
        .sort_by_cached_key(Value::to_string);
    schema
}

fn pinned() -> Pinned {
    Pinned {
        limit: 5,
        zone: "north".to_owned(),
    }
}

#[test]
fn schema_union_does_not_decide_what_an_old_value_means() {
    let value = json!({"limit": 5, "zone": "north"});
    assert_eq!(
        Prior::V1.read(&value),
        Some(Action::Limit(Limit { limit: 5 }))
    );
    assert_eq!(
        Prior::V2.read(&value),
        Some(Action::Limit(Limit { limit: 5 }))
    );
    assert!(matches!(
        serde_json::from_value::<Prepend>(value.clone()).unwrap(),
        Prepend::Pinned(_)
    ));

    let newly_written = serde_json::to_value(Append::Pinned(pinned())).unwrap();
    assert_eq!(newly_written, value);
    assert!(matches!(
        serde_json::from_value::<Append>(newly_written).unwrap(),
        Append::Limit(_)
    ));
    assert_eq!(
        schema_without_case_order::<Prepend>(),
        schema_without_case_order::<Append>()
    );
}

#[test]
fn one_certified_shape_serves_both_older_readers() {
    let readers = [Prior::V1, Prior::V2];
    assert!(matches!(
        Envelope::plan(&readers, &["limit", "ids"]),
        Err(Refusal::NoDisjointMarker)
    ));
    let envelope = Envelope::plan(&readers, &["limit", "ids", "pinned"]).unwrap();
    let new = envelope.write(&pinned());
    assert_eq!(new, json!({"pinned": {"limit": 5, "zone": "north"}}));

    for reader in readers {
        let old_inputs = [
            json!({"limit": 5}),
            json!({"limit": 5, "ids": [2], "zone": "north"}),
            json!({"ids": [2]}),
            json!({"limit": 5, "pinned": {"limit": 10, "zone": "south"}}),
        ];
        for input in old_inputs {
            assert_eq!(envelope.read(reader, &input), reader.read(&input));
        }
        assert_eq!(reader.read(&new), None);
        assert_eq!(envelope.read(reader, &new), Some(Action::Pinned(pinned())));
    }
}

#[test]
fn an_identical_schema_cannot_qualify_an_opaque_reader() {
    let opaque_schema = wire_schema::<Opaque>();
    assert_eq!(opaque_schema, wire_schema::<Limit>());
    assert!(excludes_single_key(&opaque_schema, "pinned"));
    let plan = Envelope::plan(&[Prior::V1], &["pinned"]).unwrap();
    let new = plan.write(&pinned());
    assert_eq!(
        Prior::Opaque.read(&new),
        Some(Action::Limit(Limit { limit: 0 }))
    );
    assert_eq!(plan.read(Prior::Opaque, &new), None);
    assert!(matches!(
        Envelope::plan(&[Prior::V1, Prior::Opaque], &["pinned"]),
        Err(Refusal::OpaquePrior)
    ));
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ConventionalEnvelope {
    pinned: Pinned,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Conventional<Old> {
    Old(Old),
    Pinned(ConventionalEnvelope),
}

#[test]
fn a_shared_serde_envelope_matches_the_planned_shape() {
    let frame = serde_json::to_value(ConventionalEnvelope { pinned: pinned() }).unwrap();
    let plan = Envelope::plan(&[Prior::V1, Prior::V2], &["pinned"]).unwrap();
    assert_eq!(frame, plan.write(&pinned()));
    assert!(matches!(
        serde_json::from_value::<Conventional<Limit>>(frame.clone()).unwrap(),
        Conventional::Pinned(value) if value.pinned == pinned()
    ));
    assert!(matches!(
        serde_json::from_value::<Conventional<LegacyV2>>(frame).unwrap(),
        Conventional::Pinned(value) if value.pinned == pinned()
    ));
    let old = json!({"limit": 2, "zone": "north"});
    assert!(matches!(
        serde_json::from_value::<Conventional<Limit>>(old.clone()).unwrap(),
        Conventional::Old(Limit { limit: 2 })
    ));
    assert!(matches!(
        serde_json::from_value::<Conventional<LegacyV2>>(old).unwrap(),
        Conventional::Old(LegacyV2::Limit(Limit { limit: 2 }))
    ));
}

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "kind", content = "body", rename_all = "snake_case")]
enum Explicit {
    Limit(Limit),
    Pinned(Pinned),
}

#[test]
fn explicit_versioned_input_can_use_serde_tagging_directly() {
    let choice = Explicit::Pinned(pinned());
    let frame = serde_json::to_value(&choice).unwrap();
    assert_eq!(
        serde_json::from_value::<Explicit>(frame.clone()).unwrap(),
        choice
    );
    assert_eq!(Prior::V1.read(&frame), None);
}
