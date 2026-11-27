//! Compare the observations of differently shaped APIs with one producer trace.
use crate::{
    check::forwarding::transparent_target,
    diagnostic::Diagnostic,
    history,
    kernel::{Outcome, failure},
    library,
    model::{Graph, Id, deserialize_unique_keys},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

use super::{MAX_GENERATED_JSON_BYTES, read_report, valid_digest, valid_metric_name};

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

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(untagged)]
enum Case {
    Trace(Vec<Event>),
    Parameterized(ParameterizedCase),
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct ParameterizedCase {
    input: CaseInput,
    trace: Vec<Event>,
    #[serde(default, skip_serializing_if = "States::is_empty")]
    state: States,
}

#[derive(Clone, Default, Deserialize, PartialEq, Serialize)]
#[serde(transparent)]
struct States(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Vec<i64>>);

impl States {
    fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    fn valid(&self) -> bool {
        self.0.keys().all(|name| valid_metric_name(name))
    }
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(transparent)]
pub(super) struct CaseInput(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Argument>,
);

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(untagged)]
enum Argument {
    Integer(i64),
    Boolean(bool),
    Text(String),
}

impl Case {
    fn trace(&self) -> &[Event] {
        match self {
            Self::Trace(trace) => trace,
            Self::Parameterized(case) => &case.trace,
        }
    }

    fn state(&self, group: &str) -> Option<&[i64]> {
        match self {
            Self::Trace(_) => None,
            Self::Parameterized(case) => case.state.0.get(group).map(Vec::as_slice),
        }
    }

    fn preserves(
        &self,
        original: &Self,
        checked_groups: &BTreeSet<&str>,
        revised: Option<&States>,
    ) -> bool {
        match (self, original) {
            (Self::Parameterized(case), Self::Parameterized(original)) => {
                case.input == original.input
                    && case.trace == original.trace
                    && original.state.0.iter().all(|(group, old)| {
                        let expected = revised
                            .and_then(|states| states.0.get(group))
                            .unwrap_or(old);
                        case.state.0.get(group) == Some(expected)
                    })
                    && case.state.0.keys().all(|group| {
                        original.state.0.contains_key(group)
                            || checked_groups.contains(group.as_str())
                    })
            }
            _ => self == original,
        }
    }

    fn input(&self) -> Option<&CaseInput> {
        match self {
            Self::Trace(_) => None,
            Self::Parameterized(case) => Some(&case.input),
        }
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(transparent)]
struct Cases(#[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Case>);

#[derive(Deserialize)]
#[serde(transparent)]
struct GeneratedRevisions(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, States>,
);

#[derive(Deserialize)]
#[serde(transparent)]
struct ObservedCases(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, ObservedCase>,
);

#[derive(Deserialize)]
#[serde(untagged)]
enum ObservedCase {
    Trace(Vec<Event>),
    WithState(ObservedState),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ObservedState {
    trace: Vec<Event>,
    state: Vec<i64>,
}

impl ObservedCase {
    fn parts(&self) -> (&[Event], Option<&[i64]>) {
        match self {
            Self::Trace(events) => (events, None),
            Self::WithState(observation) => (&observation.trace, Some(&observation.state)),
        }
    }
}

#[derive(Deserialize)]
#[serde(transparent)]
struct Observation(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, ObservedCases>,
);

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Stream,
    Collect,
    First,
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct View {
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    channel: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    state: Option<String>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Contract {
    #[serde(default)]
    cases: Cases,
    #[serde(skip_serializing_if = "Option::is_none")]
    generated_cases_sha256: Option<String>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    views: BTreeMap<String, View>,
    #[serde(default)]
    follow_exports: bool,
    #[serde(skip_serializing)]
    baseline: Option<Baseline>,
    #[serde(skip)]
    revised_states: BTreeMap<String, States>,
    #[serde(skip)]
    generated_revised_states_count: Option<usize>,
}

#[derive(Deserialize)]
#[serde(untagged)]
pub(super) enum Configuration {
    Inline(Contract),
    Pinned(Changes),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Changes {
    baseline: Baseline,
    #[serde(default)]
    add_cases: Cases,
    add_generated_cases_sha256: Option<String>,
    replace_generated_cases_sha256: Option<String>,
    #[serde(default, deserialize_with = "deserialize_unique_keys")]
    add_states: BTreeMap<String, States>,
    #[serde(default, deserialize_with = "deserialize_unique_keys")]
    revise_states: BTreeMap<String, States>,
    #[serde(default, deserialize_with = "deserialize_unique_keys")]
    set_views: BTreeMap<String, View>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Baseline {
    pub(super) file: String,
    #[serde(default)]
    revise_views: Vec<String>,
    #[serde(default, deserialize_with = "deserialize_unique_keys")]
    revise_generated_states: BTreeMap<String, Vec<String>>,
    generated_revision_sha256: Option<String>,
}

impl Baseline {
    fn valid(&self) -> bool {
        history::valid_snapshot_json_name(&self.file)
            && self.revise_views.iter().all(|name| valid_metric_name(name))
            && self.revise_views.iter().collect::<BTreeSet<_>>().len() == self.revise_views.len()
            && self
                .generated_revision_sha256
                .as_deref()
                .is_none_or(valid_digest)
            && (self.generated_revision_sha256.is_none() || self.revise_generated_states.is_empty())
            && self.revise_generated_states.iter().all(|(name, groups)| {
                valid_metric_name(name)
                    && !groups.is_empty()
                    && groups.iter().all(|group| valid_metric_name(group))
                    && groups.iter().collect::<BTreeSet<_>>().len() == groups.len()
            })
    }
}

#[derive(Debug, Serialize)]
pub(crate) struct Mismatch {
    view: String,
    case: String,
    index: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    state: Option<String>,
    expected: Option<ObservedValue>,
    actual: Option<ObservedValue>,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
enum ObservedValue {
    Event(Event),
    State(i64),
}

impl Mismatch {
    fn rejection(self, message: &str) -> crate::kernel::Failure {
        let mut diagnostic = Diagnostic::new("release_probe_event_mismatch", None, message);
        diagnostic.release_probe_events = Some(Box::new(self));
        vec![diagnostic]
    }
}

impl Configuration {
    pub(super) fn valid(&self) -> bool {
        match self {
            Self::Inline(contract) => contract.valid(),
            Self::Pinned(changes) => {
                changes.baseline.valid()
                    && changes.add_cases.valid()
                    && changes
                        .add_generated_cases_sha256
                        .as_deref()
                        .is_none_or(valid_digest)
                    && changes
                        .replace_generated_cases_sha256
                        .as_deref()
                        .is_none_or(valid_digest)
                    && !(changes.add_generated_cases_sha256.is_some()
                        && changes.replace_generated_cases_sha256.is_some())
                    && changes.add_states.iter().chain(&changes.revise_states).all(
                        |(case, states)| {
                            valid_metric_name(case) && !states.is_empty() && states.valid()
                        },
                    )
                    && valid_views(&changes.set_views)
            }
        }
    }

    pub(super) fn baseline(&self) -> Option<&Baseline> {
        match self {
            Self::Inline(contract) => contract.baseline.as_ref(),
            Self::Pinned(changes) => Some(&changes.baseline),
        }
    }

    pub(super) fn follows_exports_inline(&self) -> bool {
        matches!(self, Self::Inline(contract) if contract.follow_exports())
    }

    pub(super) fn resolve(&self, approved: Option<&Contract>) -> Outcome<Contract> {
        let changes = match self {
            Self::Inline(contract) => return Ok(contract.clone()),
            Self::Pinned(changes) => changes,
        };
        let mut contract = approved
            .expect("a pinned configuration loads an approved contract")
            .clone();
        if let Some(digest) = &changes.add_generated_cases_sha256 {
            if contract.generated_cases_sha256.is_some() {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    "retain the already approved generated cases",
                ));
            }
            contract.generated_cases_sha256 = Some(digest.clone());
        }
        if let Some(digest) = &changes.replace_generated_cases_sha256 {
            if !contract
                .generated_cases_sha256
                .as_ref()
                .is_some_and(|previous| previous != digest)
            {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    "replace an existing generated cases SHA-256 with a different one",
                ));
            }
            contract.generated_cases_sha256 = Some(digest.clone());
        }
        let checked_before: BTreeSet<_> = contract
            .views
            .values()
            .filter_map(|view| view.state.as_deref())
            .collect();
        let mut revised_groups = BTreeSet::new();
        for (name, states) in &changes.revise_states {
            let Some(Case::Parameterized(case)) = contract.cases.0.get_mut(name) else {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    format!("select an approved case with inputs before revising state in {name}"),
                ));
            };
            for (group, values) in &states.0 {
                let Some(prior) = case
                    .state
                    .0
                    .get_mut(group)
                    .filter(|_| checked_before.contains(group.as_str()))
                else {
                    return Err(failure(
                        "release_probe_contract_changed",
                        None,
                        format!(
                            "select an approved and checked state group {group} in case {name}"
                        ),
                    ));
                };
                if prior == values {
                    return Err(failure(
                        "release_probe_contract_changed",
                        None,
                        format!("state group {group} in case {name} did not change"),
                    ));
                }
                prior.clone_from(values);
                revised_groups.insert(group.as_str());
            }
        }
        for (name, states) in &changes.add_states {
            let Some(Case::Parameterized(case)) = contract.cases.0.get_mut(name) else {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    format!("select an approved case with inputs before adding state to {name}"),
                ));
            };
            for (group, values) in &states.0 {
                if case.state.0.contains_key(group) {
                    return Err(failure(
                        "release_probe_contract_changed",
                        None,
                        format!("case {name} already has an approved state group {group}"),
                    ));
                }
                case.state.0.insert(group.clone(), values.clone());
            }
        }
        let uses_inputs = (!contract.cases.0.is_empty()).then(|| contract.cases.uses_inputs());
        for (name, case) in &changes.add_cases.0 {
            if contract.cases.0.contains_key(name) {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    format!("case {name} already has an approved producer trace"),
                ));
            }
            if uses_inputs.is_some_and(|uses_inputs| case.input().is_some() != uses_inputs) {
                return Err(failure(
                    "release_probe_contract_changed",
                    None,
                    format!("case {name} must use the input mode of the approved event contract"),
                ));
            }
            contract.cases.0.insert(name.clone(), case.clone());
        }
        contract.views.extend(changes.set_views.clone());
        for group in contract
            .views
            .values()
            .filter_map(|view| view.state.as_deref())
        {
            revised_groups.remove(group);
        }
        if let Some(group) = revised_groups.first() {
            return Err(failure(
                "release_probe_contract_changed",
                None,
                format!("retain a view that checks the revised state group {group}"),
            ));
        }
        contract.revised_states = changes.revise_states.clone();
        contract.baseline = Some(changes.baseline.clone());
        if !contract.covers_states() {
            return Err(failure(
                "release_probe_contract_changed",
                None,
                "supply the requested state groups in every approved case",
            ));
        }
        Ok(contract)
    }
}

impl Cases {
    fn generated(bytes: &[u8]) -> Outcome<Self> {
        let invalid = || {
            failure(
                "invalid_release_probe_generated_cases",
                None,
                "generate a nonempty JSON object of valid named event cases",
            )
        };
        let cases: Self = serde_json::from_slice(bytes).map_err(|_| invalid())?;
        if cases.0.is_empty() || !cases.valid() {
            return Err(invalid());
        }
        Ok(cases)
    }

    fn uses_inputs(&self) -> bool {
        self.0
            .first_key_value()
            .is_some_and(|(_, case)| case.input().is_some())
    }

    fn valid(&self) -> bool {
        let uses_inputs = self.uses_inputs();
        self.0.iter().all(|(name, case)| {
            let trace = case.trace();
            valid_metric_name(name)
                && case.input().is_some() == uses_inputs
                && case
                    .input()
                    .is_none_or(|input| input.0.keys().all(|key| valid_metric_name(key)))
                && match case {
                    Case::Trace(_) => true,
                    Case::Parameterized(case) => case.state.valid(),
                }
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
    }
}

fn valid_views(views: &BTreeMap<String, View>) -> bool {
    views.iter().all(|(name, view)| {
        valid_metric_name(name)
            && view.channel.as_deref().is_none_or(valid_metric_name)
            && view.state.as_deref().is_none_or(valid_metric_name)
    })
}

impl Contract {
    pub(super) fn valid(&self) -> bool {
        (!self.cases.0.is_empty() || self.generated_cases_sha256.is_some())
            && self
                .generated_cases_sha256
                .as_deref()
                .is_none_or(valid_digest)
            && !self.views.is_empty()
            && self.baseline.as_ref().is_none_or(Baseline::valid)
            && self.cases.valid()
            && valid_views(&self.views)
            && self.covers_states()
    }

    pub(super) fn generated_cases_sha256(&self) -> Option<&str> {
        self.generated_cases_sha256.as_deref()
    }

    pub(super) fn generated_revision_sha256(&self) -> Option<&str> {
        self.baseline.as_ref()?.generated_revision_sha256.as_deref()
    }

    pub(super) fn generated_revised_states_count(&self) -> Option<usize> {
        self.generated_revised_states_count
    }

    pub(super) fn add_generated_cases(
        &mut self,
        bytes: &[u8],
        previous: Option<(&Self, &[u8])>,
        revisions: Option<&[u8]>,
    ) -> Outcome<()> {
        let invalid = |message| failure("invalid_release_probe_generated_cases", None, message);
        let generated = Cases::generated(bytes)?;
        if let Some((baseline, bytes)) = previous {
            self.preserve_generated(baseline, &Cases::generated(bytes)?, &generated, revisions)?;
        }
        for (name, case) in generated.0 {
            use std::collections::btree_map::Entry;

            match self.cases.0.entry(name) {
                Entry::Vacant(slot) => slot.insert(case),
                Entry::Occupied(_) => {
                    return Err(invalid(
                        "generated cases must have distinct names from inline cases",
                    ));
                }
            };
        }
        if !self.valid() {
            return Err(invalid(
                "generate valid cases with the approved input mode and state groups",
            ));
        }
        Ok(())
    }

    fn preserve_generated(
        &mut self,
        baseline: &Self,
        old: &Cases,
        new: &Cases,
        revisions: Option<&[u8]>,
    ) -> Outcome<()> {
        let approval = self
            .baseline
            .as_ref()
            .expect("generated cases have a baseline");
        let changed = |message| failure("release_probe_contract_changed", None, message);
        let before = baseline
            .views
            .values()
            .filter_map(|view| view.state.as_deref())
            .collect::<BTreeSet<_>>();
        let after = self
            .views
            .values()
            .filter_map(|view| view.state.as_deref())
            .collect::<BTreeSet<_>>();
        let changed_state = |name: &str, group: &str| -> Outcome<&[i64]> {
            let previous = old.0.get(name).and_then(|case| case.state(group));
            let proposed = new.0.get(name).and_then(|case| case.state(group));
            let Some((_, value)) = previous
                .zip(proposed)
                .filter(|(old, new)| old != new && before.contains(group) && after.contains(group))
            else {
                return Err(changed(format!(
                    "select a changed generated state group checked in both versions for {name}/{group}"
                )));
            };
            Ok(value)
        };

        let generated_revisions = if let Some(bytes) = revisions {
            let invalid = || {
                failure(
                    "invalid_release_probe_generated_cases",
                    None,
                    "generate a JSON object of named cases and nonempty state groups",
                )
            };
            let GeneratedRevisions(derived) =
                serde_json::from_slice(bytes).map_err(|_| invalid())?;
            for (name, states) in &derived {
                if !valid_metric_name(name) || states.is_empty() || !states.valid() {
                    return Err(invalid());
                }
                for (group, expected) in &states.0 {
                    if changed_state(name, group)? != expected {
                        return Err(changed(format!(
                            "use the approved derived state for generated case {name}/{group}"
                        )));
                    }
                }
            }
            derived
        } else {
            let mut specified = BTreeMap::new();
            for (name, groups) in &approval.revise_generated_states {
                let mut revised = States::default();
                for group in groups {
                    revised
                        .0
                        .insert(group.clone(), changed_state(name, group)?.to_vec());
                }
                specified.insert(name.clone(), revised);
            }
            specified
        };
        for (name, original) in &old.0 {
            if !new
                .0
                .get(name)
                .is_some_and(|case| case.preserves(original, &after, generated_revisions.get(name)))
            {
                return Err(changed(format!(
                    "retain approved input, trace and unmodified state for generated case {name}"
                )));
            }
        }
        if revisions.is_some() {
            self.generated_revised_states_count = Some(
                generated_revisions
                    .values()
                    .map(|states| states.0.len())
                    .sum(),
            );
        } else {
            self.revised_states.extend(generated_revisions);
        }
        Ok(())
    }

    fn covers_states(&self) -> bool {
        self.views
            .values()
            .filter_map(|view| view.state.as_deref())
            .all(|group| {
                self.cases
                    .0
                    .values()
                    .all(|case| case.state(group).is_some())
            })
    }

    pub(super) fn input_manifest(&self) -> Option<BTreeMap<&str, &CaseInput>> {
        self.cases.uses_inputs().then(|| {
            self.cases
                .0
                .iter()
                .map(|(name, case)| {
                    (
                        name.as_str(),
                        case.input().expect("all approved cases have inputs"),
                    )
                })
                .collect()
        })
    }

    pub(super) fn follow_exports(&self) -> bool {
        self.follow_exports
    }

    pub(super) fn revised_states(&self) -> BTreeMap<String, Vec<String>> {
        self.revised_states
            .iter()
            .map(|(case, states)| (case.clone(), states.0.keys().cloned().collect()))
            .collect()
    }

    pub(super) fn preserve(
        &self,
        baseline: &Contract,
        old_inherited: &BTreeMap<String, String>,
        inherited: &BTreeMap<String, String>,
    ) -> Outcome<Vec<String>> {
        let approval = self
            .baseline
            .as_ref()
            .expect("event preservation was requested");
        let changed = |message| failure("release_probe_contract_changed", None, message);
        if baseline.generated_cases_sha256.is_some() && self.generated_cases_sha256.is_none() {
            return Err(changed(
                "retain an approved generated cases source".to_owned(),
            ));
        }
        if (!approval.revise_generated_states.is_empty()
            || approval.generated_revision_sha256.is_some())
            && (baseline.generated_cases_sha256.is_none()
                || self.generated_cases_sha256 == baseline.generated_cases_sha256)
        {
            return Err(changed(
                "change the approved generated source before revising its states".to_owned(),
            ));
        }
        if baseline.follow_exports && !self.follow_exports {
            return Err(changed("keep following the covered C exports".to_owned()));
        }
        let before = baseline.resolved_views(old_inherited);
        let after = self.resolved_views(inherited);
        let checked_groups = after
            .values()
            .filter_map(|view| view.state.as_deref())
            .collect();
        for (name, original) in &baseline.cases.0 {
            if !self.cases.0.get(name).is_some_and(|case| {
                case.preserves(original, &checked_groups, self.revised_states.get(name))
            }) {
                return Err(changed(format!(
                    "retain approved inputs, results and state for case {name} and check any added state"
                )));
            }
        }
        let mut approved: BTreeSet<_> = approval.revise_views.iter().map(String::as_str).collect();
        let mut revised = Vec::new();
        for (name, prior) in before {
            let Some(&view) = after.get(name) else {
                return Err(changed(format!(
                    "retain the approved event view for {name}"
                )));
            };
            if prior != view {
                if !approved.remove(name) {
                    return Err(changed(format!(
                        "approve the change to the event view for {name}"
                    )));
                }
                revised.push(name.to_owned());
            }
        }
        if let Some(name) = approved.first() {
            return Err(changed(format!(
                "{name} does not have an approved baseline event view that changed"
            )));
        }
        Ok(revised)
    }

    fn resolved_views<'a>(
        &'a self,
        inherited: &'a BTreeMap<String, String>,
    ) -> BTreeMap<&'a str, &'a View> {
        let mut views: BTreeMap<_, _> = self
            .views
            .iter()
            .map(|(name, view)| (name.as_str(), view))
            .collect();
        views.extend(
            inherited
                .iter()
                .map(|(name, source)| (name.as_str(), &self.views[source])),
        );
        views
    }

    pub(super) fn explicit_views(&self) -> impl Iterator<Item = &str> {
        self.views.keys().map(String::as_str)
    }

    pub(super) fn has_explicit_view(&self, symbol: &str) -> bool {
        self.views.contains_key(symbol)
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
        let limit = if self.generated_cases_sha256.is_some() {
            MAX_GENERATED_JSON_BYTES
        } else {
            LIMIT
        };
        let bytes = read_report(path, limit).ok_or_else(invalid)?;
        let actual: Observation = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        let views = self.resolved_views(inherited);
        if actual
            .0
            .keys()
            .map(String::as_str)
            .ne(views.keys().copied())
        {
            return Err(invalid());
        }
        for (name, view) in &views {
            let cases = &actual.0[*name].0;
            if cases.keys().ne(self.cases.0.keys())
                || cases.values().any(|case| {
                    let (trace, state) = case.parts();
                    !trace.iter().all(Event::valid) || (view.state.is_some() && state.is_none())
                })
            {
                return Err(invalid());
            }
        }
        for (name, view) in views {
            let actual = &actual.0[name].0;
            for (case, expectation) in &self.cases.0 {
                let expected = view.project(expectation.trace());
                let (trace, state) = actual[case].parts();
                for index in 0..expected.len().max(trace.len()) {
                    let (expected, actual) = (expected.get(index).copied(), trace.get(index));
                    if expected != actual {
                        return Err(Mismatch {
                            view: name.to_owned(),
                            case: case.clone(),
                            index,
                            state: None,
                            expected: expected.cloned().map(ObservedValue::Event),
                            actual: actual.cloned().map(ObservedValue::Event),
                        }.rejection("the observed events differ from the approved producer trace projected to this API"));
                    }
                }
                if let Some(group) = &view.state {
                    let expected = expectation.state(group).expect("approved state group");
                    let state = state.expect("validated state observation");
                    for index in 0..expected.len().max(state.len()) {
                        let (expected, actual) =
                            (expected.get(index).copied(), state.get(index).copied());
                        if expected != actual {
                            return Err(Mismatch {
                                view: name.to_owned(),
                                case: case.clone(),
                                index,
                                state: Some(group.clone()),
                                expected: expected.map(ObservedValue::State),
                                actual: actual.map(ObservedValue::State),
                            }
                            .rejection(
                                "the observed state differs from the approved state for this API",
                            ));
                        }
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
