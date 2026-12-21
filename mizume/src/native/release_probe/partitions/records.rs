//! Translate explicitly approved JSON field names to interval observations.

use super::{Case, Span, invalid_observation};
use crate::{
    kernel::Outcome, model::deserialize_unique_keys, native::release_probe::valid_metric_name,
};
use serde::Deserialize;
use serde_json::{Value, value::RawValue};
use std::{
    collections::{BTreeMap, BTreeSet},
    num::NonZeroU64,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Projection {
    records: String,
    view: String,
    #[serde(default, deserialize_with = "deserialize_unique_keys")]
    equals: BTreeMap<String, i64>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    fields: BTreeMap<String, Fields>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Fields {
    start: Vec<String>,
    ticks: Vec<String>,
    seconds: Vec<String>,
}

#[derive(Deserialize)]
#[serde(transparent)]
struct Documents(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Document>);

#[derive(Deserialize)]
#[serde(transparent)]
struct Document(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Box<RawValue>>,
);

#[derive(Deserialize)]
#[serde(transparent)]
struct Row(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Value>);

impl Projection {
    pub(super) fn valid(&self, views: &BTreeSet<String>) -> bool {
        valid_metric_name(&self.records)
            && valid_metric_name(&self.view)
            && self
                .equals
                .keys()
                .all(|name| name != &self.view && valid_metric_name(name))
            && self.fields.keys().eq(views)
            && self
                .fields
                .values()
                .all(|fields| fields.valid(&self.view, &self.equals))
    }

    pub(super) fn check(&self, bytes: &[u8], cases: &BTreeMap<String, Case>) -> Outcome<()> {
        let Documents(documents) = serde_json::from_slice(bytes)
            .map_err(|_| invalid_observation("write one raw JSON object per approved case"))?;
        if documents.keys().ne(cases.keys()) {
            return Err(invalid_observation(
                "report exactly the approved partition cases",
            ));
        }
        let mut first_mismatch = None;
        for (case, Document(document)) in documents {
            let rows = document
                .get(&self.records)
                .and_then(|raw| serde_json::from_str::<Vec<Row>>(raw.get()).ok())
                .ok_or_else(|| {
                    invalid_observation(format!(
                        "case {case} needs a record array at {} with unique JSON keys",
                        self.records
                    ))
                })?;
            let mut observations: BTreeMap<_, _> = self
                .fields
                .iter()
                .map(|(view, fields)| (view.as_str(), (fields, Vec::new())))
                .collect();
            for (index, row) in rows.into_iter().enumerate() {
                let (view, (fields, spans)) = row
                    .0
                    .get(&self.view)
                    .and_then(Value::as_str)
                    .and_then(|name| observations.get_mut(name).map(|entry| (name, entry)))
                    .ok_or_else(|| {
                        invalid_observation(format!(
                            "case {case} record {index}: use an approved view in {}",
                            self.view
                        ))
                    })?;
                let rejected = |message| {
                    invalid_observation(format!("case {case} record {index} ({view}): {message}"))
                };
                for (key, &expected) in &self.equals {
                    if row.0.get(key).and_then(Value::as_i64) != Some(expected) {
                        return Err(rejected(format!("require {key} to equal {expected}")));
                    }
                }
                spans.push(fields.read(&row).map_err(rejected)?);
            }
            if first_mismatch.is_none() {
                first_mismatch = observations.into_iter().find_map(|(view, (_, spans))| {
                    cases[&case].check_spans(view, &case, &spans).err()
                });
            }
        }
        first_mismatch.map_or(Ok(()), Err)
    }
}

impl Fields {
    fn valid(&self, view: &str, equals: &BTreeMap<String, i64>) -> bool {
        let mut assigned = BTreeSet::new();
        !self.start.is_empty()
            && !self.ticks.is_empty()
            && !self.seconds.is_empty()
            && self
                .start
                .iter()
                .chain(&self.ticks)
                .chain(&self.seconds)
                .all(|name| {
                    name != view
                        && !equals.contains_key(name)
                        && valid_metric_name(name)
                        && assigned.insert(name)
                })
    }

    fn read(&self, row: &Row) -> Result<Span, String> {
        Ok(Span {
            start: alias(row, "start", &self.start, Value::as_i64)?,
            ticks: alias(row, "ticks", &self.ticks, |value| {
                NonZeroU64::new(value.as_u64()?)
            })?,
            microseconds: alias(row, "seconds", &self.seconds, |value| {
                microseconds(value.as_str()?)
            })?,
        })
    }
}

fn alias<T: Copy + Eq>(
    row: &Row,
    role: &str,
    names: &[String],
    parse: impl Fn(&Value) -> Option<T>,
) -> Result<T, String> {
    let mut selected = None;
    for name in names {
        let Some(raw) = row.0.get(name) else {
            continue;
        };
        let value = parse(raw).ok_or_else(|| format!("invalid {role} field {name}"))?;
        if let Some((prior_name, prior)) = selected {
            if prior != value {
                return Err(format!("{role} fields {prior_name} and {name} disagree"));
            }
        } else {
            selected = Some((name, value));
        }
    }
    selected
        .map(|(_, value)| value)
        .ok_or_else(|| format!("missing an approved {role} field ({})", names.join(", ")))
}

fn microseconds(seconds: &str) -> Option<u64> {
    let (whole, fraction) = match seconds.split_once('.') {
        Some((whole, fraction)) if (1..=6).contains(&fraction.len()) => (whole, fraction),
        Some(_) => return None,
        None => (seconds, ""),
    };
    if !whole
        .bytes()
        .chain(fraction.bytes())
        .all(|byte| byte.is_ascii_digit())
    {
        return None;
    }
    let whole = whole.parse::<u64>().ok()?.checked_mul(1_000_000)?;
    if fraction.is_empty() {
        return Some(whole);
    }
    let micros = fraction.parse::<u64>().ok()? * 10u64.pow(6 - fraction.len() as u32);
    whole.checked_add(micros)
}
