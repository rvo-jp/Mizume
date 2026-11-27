//! Compare the observations of differently shaped APIs with one producer trace.
use crate::{
    check::forwarding::transparent_target,
    diagnostic::Diagnostic,
    kernel::{Outcome, failure},
    library,
    model::{Graph, Id, deserialize_unique_keys},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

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

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Stream,
    Collect,
    First,
}

#[derive(Deserialize, PartialEq)]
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
    #[serde(default)]
    follow_exports: bool,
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

    pub(super) fn follow_exports(&self) -> bool {
        self.follow_exports
    }

    pub(super) fn inherit(
        &self,
        graph: &Graph,
        symbols: &[String],
    ) -> Outcome<BTreeMap<String, String>> {
        let exports: BTreeMap<_, _> = library::exports(graph)
            .map(|(id, symbol, function, abi)| (symbol, (id, function, abi)))
            .collect();
        let mut origins = BTreeMap::new();
        let mut sources: BTreeMap<Id, Vec<&String>> = BTreeMap::new();
        for name in self.views.keys() {
            if symbols.binary_search(name).is_err() {
                return Err(failure(
                    "invalid_release_probe_coverage",
                    None,
                    format!("the approved event view {name} must name a covered C export"),
                ));
            }
            if let Some(function) = origin(graph, exports[name.as_str()].1, &mut origins) {
                sources.entry(function).or_default().push(name);
            }
        }
        let mut inherited = BTreeMap::new();
        for symbol in symbols
            .iter()
            .filter(|name| !self.views.contains_key(*name))
        {
            let (id, function, abi) = exports[symbol.as_str()];
            let mut matching = origin(graph, function, &mut origins)
                .and_then(|function| sources.get(&function))
                .into_iter()
                .flatten()
                .copied()
                .filter(|name| abi.same_result_mapping(exports[name.as_str()].2));
            let source = matching
                .next()
                .filter(|first| matching.all(|next| self.views[*first] == self.views[next]));
            let Some(source) = source else {
                return Err(failure(
                    "missing_release_probe_view",
                    id,
                    format!(
                        "approve an event view for {symbol}; no unique approved view can be inherited"
                    ),
                ));
            };
            inherited.insert(symbol.clone(), source.clone());
        }
        Ok(inherited)
    }

    pub(super) fn check(
        &self,
        path: &Path,
        inherited: &BTreeMap<String, String>,
    ) -> Outcome<usize> {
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
        let mut views: BTreeMap<_, _> = self.views.iter().collect();
        views.extend(
            inherited
                .iter()
                .map(|(name, source)| (name, &self.views[source])),
        );
        if actual.0.keys().ne(views.keys().copied()) {
            return Err(invalid());
        }
        for (name, view) in views {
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
        Ok((self.views.len() + inherited.len()) * self.cases.0.len())
    }
}

fn origin(graph: &Graph, mut function: Id, known: &mut BTreeMap<Id, Option<Id>>) -> Option<Id> {
    let mut path = BTreeSet::new();
    let end = loop {
        if let Some(&end) = known.get(&function) {
            break end;
        }
        if !path.insert(function) {
            break None;
        }
        let Some(target) = transparent_target(graph, function) else {
            break Some(function);
        };
        function = target;
    };
    known.extend(path.into_iter().map(|id| (id, end)));
    end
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
