use std::{collections::BTreeSet, error::Error};

use thiserror::Error;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
enum IndexFailure {
    #[error("index missing")]
    Missing,
    #[error("index stale")]
    Stale,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
#[error("worker busy")]
struct WorkerBusy;

#[derive(Clone, Copy)]
enum Failure {
    Index(IndexFailure),
    Worker(WorkerBusy),
}

const FAILURES: [Failure; 3] = [
    Failure::Index(IndexFailure::Missing),
    Failure::Index(IndexFailure::Stale),
    Failure::Worker(WorkerBusy),
];

fn index(failure: Failure) -> Result<(), IndexFailure> {
    match failure {
        Failure::Index(error) => Err(error),
        Failure::Worker(_) => Ok(()),
    }
}

fn worker(failure: Failure) -> Result<(), WorkerBusy> {
    match failure {
        Failure::Index(_) => Ok(()),
        Failure::Worker(error) => Err(error),
    }
}

#[derive(Debug, PartialEq, Eq)]
enum RepoBucket {
    IndexUnavailable,
    WorkerUnavailable,
}

impl From<IndexFailure> for RepoBucket {
    fn from(_: IndexFailure) -> Self {
        Self::IndexUnavailable
    }
}

impl From<WorkerBusy> for RepoBucket {
    fn from(_: WorkerBusy) -> Self {
        Self::WorkerUnavailable
    }
}

fn collect(failure: Failure) -> Result<(), RepoBucket> {
    index(failure)?;
    worker(failure)?;
    Ok(())
}

#[derive(Debug, PartialEq, Eq, Error)]
#[error("report unavailable")]
struct Unavailable;

impl From<RepoBucket> for Unavailable {
    fn from(_: RepoBucket) -> Self {
        Self
    }
}

fn publish(failure: Failure) -> Result<(), Unavailable> {
    collect(failure)?;
    Ok(())
}

#[derive(Debug, Error)]
#[error("report unavailable")]
struct CliFailure(#[from] Unavailable);

fn cli(failure: Failure) -> Result<(), CliFailure> {
    publish(failure)?;
    Ok(())
}

#[derive(Debug, Error)]
enum RepoFailure {
    #[error("index unavailable")]
    Index(#[from] IndexFailure),
    #[error("worker unavailable")]
    Worker(#[from] WorkerBusy),
}

#[derive(Debug, Error)]
#[error("report unavailable")]
struct ReportFailure(#[from] RepoFailure);

fn collect_with_cause(failure: Failure) -> Result<(), RepoFailure> {
    index(failure)?;
    worker(failure)?;
    Ok(())
}

fn publish_with_cause(failure: Failure) -> Result<(), ReportFailure> {
    collect_with_cause(failure)?;
    Ok(())
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Recovery {
    RebuildIndex,
    BackOff,
}

fn archive(failure: Failure) -> Recovery {
    match failure {
        Failure::Index(_) => Recovery::RebuildIndex,
        Failure::Worker(_) => Recovery::BackOff,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum DisplayState {
    Missing,
    Waiting,
}

fn preview(failure: Failure) -> DisplayState {
    match failure {
        Failure::Index(IndexFailure::Missing) => DisplayState::Missing,
        Failure::Index(IndexFailure::Stale) | Failure::Worker(_) => DisplayState::Waiting,
    }
}

#[test]
fn two_question_mark_boundaries_lose_different_decisions() {
    let [missing, stale, busy] = FAILURES;
    let [missing_bucket, stale_bucket, busy_bucket] =
        FAILURES.map(|failure| collect(failure).unwrap_err());
    let [_, stale_public, busy_public] = FAILURES.map(|failure| publish(failure).unwrap_err());

    assert_eq!(missing_bucket, stale_bucket);
    assert_ne!(missing_bucket, busy_bucket);
    assert_eq!(archive(missing), archive(stale));
    assert_ne!(preview(missing), preview(stale));

    assert_eq!(stale_public, busy_public);
    assert_ne!(archive(stale), archive(busy));

    for failure in FAILURES {
        let error = cli(failure).unwrap_err();
        let source = error.source().unwrap();
        assert!(source.is::<Unavailable>());
        assert!(source.source().is_none());
    }
}

#[test]
fn keeping_causes_preserves_both_policies_and_the_public_message() {
    let mut decisions = BTreeSet::new();
    for failure in FAILURES {
        let retained = publish_with_cause(failure).unwrap_err();
        assert_eq!(
            retained.to_string(),
            publish(failure).unwrap_err().to_string()
        );
        let cause = retained.source().unwrap().source().unwrap();
        let recovered = match retained.0 {
            RepoFailure::Index(error) => {
                assert_eq!(cause.downcast_ref::<IndexFailure>(), Some(&error));
                Failure::Index(error)
            }
            RepoFailure::Worker(error) => {
                assert_eq!(cause.downcast_ref::<WorkerBusy>(), Some(&error));
                Failure::Worker(error)
            }
        };
        let decision = (archive(failure), preview(failure));
        assert_eq!((archive(recovered), preview(recovered)), decision);
        decisions.insert(decision);
    }

    assert_eq!(BTreeSet::from(FAILURES.map(archive)).len(), 2);
    assert_eq!(BTreeSet::from(FAILURES.map(preview)).len(), 2);
    assert_eq!(decisions.len(), 3);
}

fn should_back_off(failure: &ReportFailure, remaining_attempts: u8) -> bool {
    matches!(failure.0, RepoFailure::Worker(_)) && remaining_attempts > 0
}

#[test]
fn same_complete_cause_requires_different_actions_for_different_budgets() {
    let failure = publish_with_cause(Failure::Worker(WorkerBusy)).unwrap_err();

    assert!(
        failure
            .source()
            .unwrap()
            .source()
            .unwrap()
            .is::<WorkerBusy>()
    );
    assert!(should_back_off(&failure, 1));
    assert!(!should_back_off(&failure, 0));
}
