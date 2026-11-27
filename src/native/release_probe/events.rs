//! Compare the observations of differently shaped APIs with one producer trace.
use crate::{
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    model::deserialize_unique_keys,
};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, path::Path};

use super::{read_report, valid_metric_name};

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Event {
    Value { channel: String, value: i64 },
    Error { code: String },
    End,
}

impl Event {
    fn valid(&self) -> bool {
        match self {
            Self::Value { channel, .. } => valid_metric_name(channel),
            Self::Error { code } => valid_metric_name(code),
            Self::End => true,
        }
    }
}

#[derive(Deserialize)]
#[serde(transparent)]
struct Cases(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Vec<Event>>);

#[derive(Deserialize)]
#[serde(transparent)]
struct Observation(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Cases>);

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Stream,
    Collect,
    First,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct View {
    mode: Mode,
    channel: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Contract {
    cases: Cases,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    views: BTreeMap<String, View>,
}

#[derive(Debug, Serialize)]
pub(crate) struct Mismatch {
    view: String,
    case: String,
    index: usize,
    expected: Option<Event>,
    actual: Option<Event>,
}

impl Contract {
    pub(super) fn valid(&self) -> bool {
        !self.cases.0.is_empty()
            && !self.views.is_empty()
            && self.cases.0.iter().all(|(name, trace)| {
                valid_metric_name(name)
                    && matches!(trace.last(), Some(Event::End))
                    && trace[..trace.len() - 1]
                        .iter()
                        .enumerate()
                        .all(|(index, event)| {
                            event.valid()
                                && match event {
                                    Event::Value { .. } => true,
                                    Event::Error { .. } => index + 2 == trace.len(),
                                    Event::End => false,
                                }
                        })
            })
            && self.views.iter().all(|(name, view)| {
                valid_metric_name(name) && view.channel.as_deref().is_none_or(valid_metric_name)
            })
    }

    pub(super) fn check(&self, path: &Path) -> Outcome<usize> {
        const LIMIT: u64 = 512 * 1024;
        let invalid = || {
            failure(
                "invalid_release_probe_events",
                None,
                "write a JSON observation of every approved view and case to the events file",
            )
        };
        let bytes = read_report(path, LIMIT).ok_or_else(invalid)?;
        let actual: Observation = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        if actual.0.keys().ne(self.views.keys()) {
            return Err(invalid());
        }
        for (name, view) in &self.views {
            let actual = &actual.0[name].0;
            if actual.keys().ne(self.cases.0.keys()) || !actual.values().flatten().all(Event::valid)
            {
                return Err(invalid());
            }
            for (case, trace) in &self.cases.0 {
                let expected = view.project(trace);
                let observed = &actual[case];
                for index in 0..expected.len().max(observed.len()) {
                    let (expected, actual) = (expected.get(index).copied(), observed.get(index));
                    if expected != actual {
                        let mut diagnostic = Diagnostic::new(
                            "release_probe_event_mismatch",
                            None,
                            "the observed events differ from the approved producer trace projected to this API",
                        );
                        diagnostic.release_probe_events = Some(Box::new(Mismatch {
                            view: name.clone(),
                            case: case.clone(),
                            index,
                            expected: expected.cloned(),
                            actual: actual.cloned(),
                        }));
                        return Err(vec![diagnostic]);
                    }
                }
            }
        }
        Ok(self.views.len() * self.cases.0.len())
    }
}

impl View {
    fn project<'a>(&self, trace: &'a [Event]) -> Vec<&'a Event> {
        let value = |event: &Event| {
            matches!(event, Event::Value { channel, .. }
                if self.channel.as_ref().is_none_or(|selected| selected == channel))
        };
        match self.mode {
            Mode::Stream => trace
                .iter()
                .filter(|event| !matches!(event, Event::Value { .. }) || value(event))
                .collect(),
            Mode::Collect => match trace
                .iter()
                .find(|event| matches!(event, Event::Error { .. }))
            {
                Some(error) => vec![error],
                None => trace.iter().filter(|event| value(event)).collect(),
            },
            Mode::First => trace
                .iter()
                .find(|event| matches!(event, Event::Error { .. }) || value(event))
                .into_iter()
                .collect(),
        }
    }
}
