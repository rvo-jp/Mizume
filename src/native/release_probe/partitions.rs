//! Check approved coverage and units without fixing the boundaries of the observations.

mod records;

use super::{read_report, valid_metric_name};
use crate::{
    diagnostic::Diagnostic,
    history,
    kernel::{Failure, Outcome, failure},
    model::deserialize_unique_keys,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    num::{NonZeroU32, NonZeroU64},
    path::Path,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Case {
    start: i64,
    end: i64,
    ticks_per_second: NonZeroU32,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Span {
    start: i64,
    ticks: NonZeroU64,
    microseconds: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Contract {
    format: u32,
    views: Vec<String>,
    record_projection: Option<records::Projection>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    cases: BTreeMap<String, Case>,
}

pub(super) struct Approved {
    views: BTreeSet<String>,
    cases: BTreeMap<String, Case>,
    sha256: String,
    record_projection: Option<records::Projection>,
}

#[derive(Deserialize)]
#[serde(transparent)]
struct ObservedCases(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Vec<Span>>,
);

#[derive(Deserialize)]
#[serde(transparent)]
struct Observation(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, ObservedCases>,
);

#[derive(Debug, Serialize)]
pub(crate) struct Mismatch {
    view: String,
    case: String,
    index: usize,
    reason: &'static str,
    expected_start: i64,
    approved_end: i64,
    ticks_per_second: NonZeroU32,
    actual: Option<Span>,
}

#[derive(Serialize)]
pub(super) struct Receipt {
    checked_cases: usize,
    contract_sha256: String,
}

impl Approved {
    pub(super) fn load(directory: &Path, commit: &str, file: &str) -> Outcome<Self> {
        const CODE: &str = "invalid_release_probe_partition_contract";
        let invalid = || {
            failure(
                CODE,
                None,
                "approve unique partition views and named ranges with a positive tick rate",
            )
        };
        let bytes = history::tracked_file(directory, commit, file, 16 * 1024, CODE)?;
        let contract: Contract = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        let view_count = contract.views.len();
        let views: BTreeSet<_> = contract.views.into_iter().collect();
        if contract.format != 1
            || views.is_empty()
            || views.len() != view_count
            || !views.iter().all(|name| valid_metric_name(name))
            || !contract
                .record_projection
                .as_ref()
                .is_none_or(|projection| projection.valid(&views))
            || contract.cases.is_empty()
            || !contract
                .cases
                .iter()
                .all(|(name, case)| valid_metric_name(name) && case.start <= case.end)
        {
            return Err(invalid());
        }
        Ok(Self {
            views,
            cases: contract.cases,
            sha256: format!("{:x}", Sha256::digest(bytes)),
            record_projection: contract.record_projection,
        })
    }

    pub(super) fn check(self, path: &Path) -> Outcome<Receipt> {
        let invalid = || {
            invalid_observation(
                "write interval observations for every approved partition view and case",
            )
        };
        let bytes = read_report(path, 512 * 1024).ok_or_else(invalid)?;
        if let Some(projection) = self.record_projection {
            projection.check(&bytes, &self.cases)?;
        } else {
            let actual: Observation = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
            if actual.0.keys().ne(&self.views) {
                return Err(invalid());
            }
            if actual
                .0
                .values()
                .any(|view| view.0.keys().ne(self.cases.keys()))
            {
                return Err(invalid());
            }
            for (name, observed) in actual.0 {
                for (case, spans) in observed.0 {
                    self.cases[&case].check_spans(&name, &case, &spans)?;
                }
            }
        }
        Ok(Receipt {
            checked_cases: self.views.len() * self.cases.len(),
            contract_sha256: self.sha256,
        })
    }
}

fn invalid_observation(message: impl Into<String>) -> Failure {
    failure("invalid_release_probe_partitions", None, message)
}

impl Case {
    fn check_spans(&self, view: &str, case: &str, spans: &[Span]) -> Outcome<()> {
        let mismatch = |index, reason, expected_start, actual| {
            let mut diagnostic = Diagnostic::new(
                "release_probe_partition_mismatch",
                None,
                "the observed intervals violate the approved coverage or time units",
            );
            diagnostic.release_probe_partitions = Some(Box::new(Mismatch {
                view: view.to_owned(),
                case: case.to_owned(),
                index,
                expected_start,
                approved_end: self.end,
                ticks_per_second: self.ticks_per_second,
                reason,
                actual,
            }));
            vec![diagnostic]
        };
        let mut next = self.start;
        for (index, &span) in spans.iter().enumerate() {
            if span.start != next {
                return Err(mismatch(index, "discontinuity", next, Some(span)));
            }
            let end = i128::from(span.start) + i128::from(span.ticks.get());
            if end > i128::from(self.end) {
                return Err(mismatch(index, "past_end", next, Some(span)));
            }
            let rate = i128::from(self.ticks_per_second.get());
            let observed = i128::from(span.microseconds) * rate;
            let expected = i128::from(span.ticks.get()) * 1_000_000;
            if 2 * (observed - expected).abs() > rate {
                return Err(mismatch(index, "duration", next, Some(span)));
            }
            // The end is at least the i64 start and at most the approved i64 end.
            next = end as i64;
        }
        if next != self.end {
            return Err(mismatch(spans.len(), "incomplete", next, None));
        }
        Ok(())
    }
}
