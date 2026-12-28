//! A bounded review summary of the contracts inherited from the baseline.
use super::{
    Change, Comparison, ExampleScope, c_abi, declaration_row, plan::Revisions, prior, prior_rule,
    replay_cache::ReusedExamples, retained_example, rules,
};
use crate::{model::Id, native::VerifiedArtifact};
use serde::Serialize;
use serde_json::{Value, json};

const SAMPLES_PER_CATEGORY: usize = 2;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Status {
    Passed,
    NeedsReview,
    Failed,
}

#[derive(Serialize)]
pub(super) struct Assessment {
    pub(super) status: Status,
    changed_retained_requirements: usize,
    c_abi: c_abi::Summary,
    old_rules: rules::Counts,
    old_examples: prior::Counts,
    baseline_comparison: prior::ComparisonCounts,
    #[serde(skip_serializing_if = "Option::is_none")]
    output_verifier_revision: Option<VerifierRevision>,
    #[serde(skip_serializing_if = "Option::is_none")]
    c_output_slot_edits: Option<Vec<Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    unchanged_dispatch_examples: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    shared_library_examples: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    shared_function_examples: Option<usize>,
}

#[derive(Serialize)]
pub(super) struct VerifierRevision {
    pub(super) requirement: Id,
    pub(super) candidate_requirement: Id,
    pub(super) verifier: Id,
    pub(super) approved: bool,
}

pub(super) fn summarize(
    comparison: &Comparison,
    verified: Option<&VerifiedArtifact>,
    reuse: bool,
    revisions: &Revisions,
    evidence: Option<&super::evidence::Evidence>,
) -> (Assessment, Vec<Value>, ReusedExamples) {
    let base = &comparison.baseline.graph;
    let candidate = &comparison.candidate;
    let requirements = &comparison.requirements;
    let output_verifier_revision = comparison.verifier_revision(revisions);
    let approved_verifier = revisions.publication_verifier;
    let revisions = &revisions.requirements;
    let toolchain_changed = evidence.is_some_and(super::evidence::Evidence::toolchain_changed);
    let examples: Vec<_> = requirements
        .values()
        .filter(|row| {
            !revisions.contains(&row.id)
                && (toolchain_changed || !comparison.unchanged_dispatch_examples.contains(&row.id))
                && retained_example(row, ExampleScope::Affected)
        })
        .map(|row| (row.id, &base.nodes[&row.id]))
        .collect();
    let (rows, reused) = comparison.replay(&examples, true, verified, reuse, evidence);
    let c_output_slot_edits = if revisions.is_empty() {
        prior::c_output_slot_edits(&rows, base, candidate)
    } else {
        None
    };
    let (observations, paired, examples) = prior::summarize(rows, true);
    let paired = paired.expect("preservation compares both native observations");
    let superseded = requirements
        .values()
        .filter(|row| !revisions.contains(&row.id) && prior_rule(row))
        .map(|row| (row.id, &base.nodes[&row.id]))
        .collect();
    let (structural, rules) = rules::summarize(rules::run(
        base,
        candidate,
        &comparison.current_members,
        &comparison.candidate_read_budgets,
        superseded,
        approved_verifier,
    ));
    let (declarations, symbols) = c_abi::compare(&comparison.baseline, candidate);
    let changed = requirements.values().filter(|row| {
        !revisions.contains(&row.id)
            && approved_verifier != Some(row.id)
            && row.change != Change::Affected
            && row.before.is_some_and(|before| before.retained)
    });
    let changed_count = changed.clone().count();
    let status = if paired.regression != 0
        || structural.failed != 0
        || declarations.removed_symbols != 0
        || declarations.changed_signatures != 0
    {
        Status::Failed
    } else if changed_count != 0
        || output_verifier_revision
            .as_ref()
            .is_some_and(|revision| !revision.approved)
        || paired.candidate_unchecked != 0
        || paired.baseline_unchecked != 0
        || paired.fails_in_both != 0
        || structural.pending != 0
        || structural.not_run != 0
        || comparison.pending_checks != 0
    {
        Status::NeedsReview
    } else {
        Status::Passed
    };
    let mut samples = Vec::new();
    samples.extend(
        symbols
            .values()
            .filter(|row| row.declaration_changed())
            .chain(symbols.values().filter(|row| !row.declaration_changed()))
            .take(SAMPLES_PER_CATEGORY)
            .map(|record| sample("c_abi", json!(record))),
    );
    samples.extend(
        rules
            .iter()
            .take(SAMPLES_PER_CATEGORY)
            .map(|record| sample("old_rule", json!(record))),
    );
    samples.extend(
        examples
            .iter()
            .take(SAMPLES_PER_CATEGORY)
            .map(|record| sample("old_example", record.report(candidate))),
    );
    samples.extend(changed.take(SAMPLES_PER_CATEGORY).map(|row| {
        sample(
            "retained_requirement_change",
            declaration_row(base, candidate, row.id, row.change, row),
        )
    }));
    (
        Assessment {
            status,
            changed_retained_requirements: changed_count,
            c_abi: declarations,
            old_rules: structural,
            old_examples: observations,
            baseline_comparison: paired,
            output_verifier_revision,
            c_output_slot_edits,
            unchanged_dispatch_examples: (!toolchain_changed
                && !comparison.unchanged_dispatch_examples.is_empty())
            .then_some(comparison.unchanged_dispatch_examples.len()),
            shared_library_examples: (comparison.shared_library_examples != 0)
                .then_some(comparison.shared_library_examples),
            shared_function_examples: (reused.shared_functions != 0)
                .then_some(reused.shared_functions),
        },
        samples,
        reused,
    )
}

fn sample(category: &str, mut row: Value) -> Value {
    row["category"] = json!(category);
    row
}
