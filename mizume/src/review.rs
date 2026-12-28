//! Compare validated snapshots and optionally replay historical examples on the candidate.
mod alignment;
mod c_abi;
pub(crate) mod evidence;
mod fields;
mod file_effects;
mod git_comparison;
mod impact;
mod native_observations;
pub(crate) mod plan;
mod preservation;
mod prior;
pub(crate) mod proofs;
mod publication;
pub(crate) mod release_policy;
mod replay_cache;
pub(crate) mod result_equivalence;
mod rules;
mod verification;
pub(crate) use git_comparison::{
    GitBaseline, GitComparison, RecordedEvidenceRequest, ReleaseComparison,
};
pub(crate) use native_observations::{
    observe as observe_library, retain as retain_library_observations,
};
pub(crate) use verification::{Verify, add_proof_reuse_counts, check_library, verify};

use self::alignment::AlignedBase;
use crate::{
    check::{Analysis, CheckedGraph, dispatch::UnchangedDispatches},
    diagnostic::Diagnostic,
    effects::ReadBudgets,
    kernel::{Diff, Outcome, failure},
    model::{Graph, Id, Membership, Node},
    native::VerifiedArtifact,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    cell::OnceCell,
    collections::{BTreeMap, BTreeSet},
    ops::Bound::{Excluded, Unbounded},
    sync::Arc,
};

const PAGE: usize = 20;

pub(crate) enum Baseline<'a> {
    Snapshot(&'a str),
    Git(&'a str),
}

#[derive(Clone, Copy, Default, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Section {
    #[default]
    Requirements,
    RequirementChanges,
    PriorExamples,
    PriorSummary,
    PriorRules,
    PriorCAbi,
    ImpactPath,
    Preservation,
    Boundaries,
    FileEffectChanges,
    Functions,
    Equivalence,
    Postcondition,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ExampleScope {
    #[default]
    Superseded,
    Affected,
}

pub(crate) struct Projection {
    pub section: Section,
    pub after: Option<Id>,
    pub target: Option<Id>,
    pub base_predicate: Option<Id>,
    pub domain: Option<crate::model::DomainCompatibility>,
    pub compare_baseline: bool,
    pub reuse: bool,
    pub example_scope: ExampleScope,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Change {
    Added,
    Removed,
    Revised,
    Affected,
}

fn change<T>(before: Option<T>, after: Option<T>, revised: bool) -> Change {
    match (before, after) {
        (None, Some(_)) => Change::Added,
        (Some(_), None) => Change::Removed,
        _ if revised => Change::Revised,
        _ => Change::Affected,
    }
}

#[derive(Clone, Copy, Serialize)]
struct Requirement {
    retained: bool,
    native_example: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    static_condition: Option<StaticCondition>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    runtime_read_limit: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    runtime_output_commit: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    preserve_reference: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    result_equivalence: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    postcondition: bool,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum StaticCondition {
    Checked,
    Pending,
}

impl Requirement {
    fn from_node(node: &Node, pending: bool) -> Option<Self> {
        let Node::Requirement { retained, .. } = node else {
            return None;
        };
        let checks = node.requirement_checks()?;
        Some(Self {
            retained: *retained,
            native_example: checks.native(),
            static_condition: checks.static_rules().then_some(if pending {
                StaticCondition::Pending
            } else {
                StaticCondition::Checked
            }),
            runtime_read_limit: checks.read_limit,
            runtime_output_commit: checks.publish_output,
            preserve_reference: checks.reference_policy,
            result_equivalence: checks.result_equivalence,
            postcondition: checks.postcondition.is_some(),
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Boundary {
    Function {
        #[serde(skip_serializing_if = "std::ops::Not::not")]
        entry: bool,
        #[serde(skip_serializing_if = "Option::is_none")]
        module: Option<Id>,
    },
    CExport {
        function: Id,
    },
}

#[derive(Clone, Copy, Default, Serialize)]
struct DirectRequirements {
    linked: usize,
    native_examples: usize,
}

#[derive(Clone, Copy, Serialize)]
struct BoundaryEvidence {
    #[serde(flatten)]
    boundary: Boundary,
    direct_requirements: DirectRequirements,
}

#[derive(Serialize)]
struct Item<T> {
    id: Id,
    change: Change,
    #[serde(skip_serializing_if = "Option::is_none")]
    before: Option<T>,
    #[serde(skip_serializing_if = "Option::is_none")]
    after: Option<T>,
}

impl<T: Copy> Item<T> {
    fn new(id: Id, before: Option<T>, after: Option<T>, revised: bool) -> Self {
        Self {
            id,
            change: change(before, after, revised),
            before,
            after,
        }
    }
}

pub(crate) struct Comparison {
    baseline: AlignedBase,
    candidate: Arc<Graph>,
    base_members: Arc<BTreeMap<Id, Membership>>,
    current_members: Arc<BTreeMap<Id, Membership>>,
    seeds: BTreeSet<Id>,
    requirements: BTreeMap<Id, Item<Requirement>>,
    boundaries: BTreeMap<Id, Item<BoundaryEvidence>>,
    functions: BTreeMap<Id, Change>,
    verifier_change: Option<publication::VerifierChange>,
    pending_checks: usize,
    file_effect_changes: OnceCell<file_effects::Comparison>,
    unchanged_dispatch_examples: BTreeSet<Id>,
    shared_library_examples: usize,
    candidate_read_budgets: ReadBudgets,
    baseline_observations: replay_cache::Observations,
    candidate_observations: replay_cache::Observations,
    summary: Value,
}

impl Comparison {
    pub(crate) fn prepare(base: Graph, candidate: Arc<Graph>) -> Outcome<Self> {
        let before = CheckedGraph::new(&base)?;
        let current = CheckedGraph::new(&candidate)?;
        let before_pending = pending_requirements(before.analysis());
        let current_pending = pending_requirements(current.analysis());
        let current_holes = current.analysis().holes.len();
        let baseline_read_budgets = before.analysis().read_budgets().clone();
        let candidate_read_budgets = current.analysis().read_budgets().clone();
        let baseline = AlignedBase::prepare(base, &candidate)?;
        let base = &baseline.graph;
        let diff = Diff::between(base, &candidate);
        let revised: BTreeSet<_> = diff.updated.iter().copied().collect();
        let mut seeds: BTreeSet<_> = diff
            .added
            .iter()
            .chain(&diff.removed)
            .chain(&diff.updated)
            .copied()
            .collect();
        let before_members = base.function_memberships();
        let current_members = candidate.function_memberships();
        let renamed_modules: BTreeSet<_> = diff
            .updated
            .iter()
            .copied()
            .filter(|id| {
                matches!((&base.nodes[id], &candidate.nodes[id]),
                (Node::Module { name: old, .. }, Node::Module { name: new, .. }) if old != new)
            })
            .collect();
        let mut membership_changes = BTreeSet::new();
        for &id in before_members.keys().chain(current_members.keys()) {
            let old = before_members.get(&id);
            let new = current_members.get(&id);
            if old != new || new.is_some_and(|member| renamed_modules.contains(&member.module)) {
                membership_changes.insert(id);
            }
        }
        seeds.extend(membership_changes.iter().copied());
        if base.entry != candidate.entry {
            seeds.extend(base.entry);
            seeds.extend(candidate.entry);
        }

        // Each snapshot is traversed independently so a deleted dependency still
        // surfaces without constructing paths that existed in neither revision.
        let before_affected = affected(base, &seeds);
        let current_affected = affected(&candidate, &seeds);
        let affected_ids: BTreeSet<_> = before_affected.union(&current_affected).copied().collect();
        let before_links = boundary_requirements(base);
        let current_links = boundary_requirements(&candidate);
        let mut ids = affected_ids.clone();
        let shared_examples = c_abi::shared_library_examples(base, &candidate, &affected_ids);
        let shared_library_examples = shared_examples.len();
        ids.extend(shared_examples);
        let old_publication = base.entry_publication().map(|(_, paths)| paths);
        let new_publication = candidate.entry_publication().map(|(_, paths)| paths);
        let changed_runtime_policy = old_publication != new_publication || {
            let baseline_read_budgets = if baseline.has_translation() {
                ReadBudgets::for_aligned_graph(base)
            } else {
                baseline_read_budgets
            };
            baseline_read_budgets != candidate_read_budgets
        };
        // Native exit-code examples run the selected executable even if their
        // declaration links to a different program node.
        if changed_runtime_policy
            || [
                (&old_publication, &before_affected),
                (&new_publication, &current_affected),
            ]
            .iter()
            .any(|(publication, affected)| {
                publication
                    .as_ref()
                    .and_then(|output| output.verify_candidate.as_ref())
                    .is_some_and(|verify| affected.contains(&verify.function))
            })
            || base.entry != candidate.entry
            || base.entry.is_some_and(|id| before_affected.contains(&id))
            || candidate
                .entry
                .is_some_and(|id| current_affected.contains(&id))
            || base
                .command_line()
                .is_some_and(|cli| before_affected.contains(&cli.id))
            || candidate
                .command_line()
                .is_some_and(|cli| current_affected.contains(&cli.id))
        {
            ids.extend(base.entry);
            ids.extend(candidate.entry);
            ids.extend(base.entry_publication().map(|(requirement, _)| requirement));
            ids.extend(
                candidate
                    .entry_publication()
                    .map(|(requirement, _)| requirement),
            );
            ids.extend(
                base.nodes
                    .iter()
                    .chain(&candidate.nodes)
                    .filter_map(|(&id, node)| {
                        matches!(
                            node,
                            Node::Requirement {
                                exit_code: Some(_),
                                ..
                            } | Node::Requirement {
                                file_read_limits: Some(_),
                                ..
                            }
                        )
                        .then_some(id)
                    }),
            );
        }
        let mut changed_links = BTreeSet::new();
        for id in &seeds {
            for graph in [base.as_ref(), candidate.as_ref()] {
                if let Some(targets) = graph
                    .nodes
                    .get(id)
                    .and_then(|node| node.requirement_targets(graph))
                {
                    changed_links.extend(targets.iter().copied());
                }
            }
        }
        ids.extend(changed_links.iter().copied());
        for (&id, node) in base.nodes.iter().chain(&candidate.nodes) {
            if matches!(node, Node::CExport { function, .. } if changed_links.contains(function)) {
                ids.insert(id);
            }
        }
        let mut functions = BTreeMap::new();
        let mut boundaries = BTreeMap::new();
        let mut requirements = BTreeMap::new();
        for id in ids {
            let old = base.nodes.get(&id);
            let new = candidate.nodes.get(&id);
            let revised = revised.contains(&id);
            let before_requirement = old.and_then(|node| {
                Requirement::from_node(node, before_pending.contains(&baseline.source_id(id)))
            });
            let after_requirement =
                new.and_then(|node| Requirement::from_node(node, current_pending.contains(&id)));
            if before_requirement.is_some() || after_requirement.is_some() {
                requirements.insert(
                    id,
                    Item::new(id, before_requirement, after_requirement, revised),
                );
            }
            let old_function = matches!(old, Some(Node::Function { .. })).then_some(());
            let new_function = matches!(new, Some(Node::Function { .. })).then_some(());
            if affected_ids.contains(&id) && (old_function.is_some() || new_function.is_some()) {
                functions.insert(
                    id,
                    change(
                        old_function,
                        new_function,
                        revised || membership_changes.contains(&id),
                    ),
                );
            }
            let before_boundary = boundary(id, base, before_members.get(&id), &before_links);
            let after_boundary = boundary(id, &candidate, current_members.get(&id), &current_links);
            if before_boundary.is_some() || after_boundary.is_some() {
                boundaries.insert(
                    id,
                    Item::new(
                        id,
                        before_boundary,
                        after_boundary,
                        revised
                            || before_boundary.map(|e| e.boundary)
                                != after_boundary.map(|e| e.boundary)
                            || membership_changes.contains(&id),
                    ),
                );
            }
        }

        let requirement_changes = requirements
            .values()
            .filter(|row| row.change != Change::Affected);
        let changed_count = requirement_changes.clone().count();
        let revised_retained = requirement_changes
            .filter(|row| row.before.is_some_and(|before| before.retained))
            .count();
        let mut summary = json!({
            "base_revision":base.revision,
            "revision":candidate.revision,
            "identity":if baseline.historical().tracked_ids.is_some() { "tracked_ids" } else { "node_numbers" },
            "checked":{"static":"passed","native":"not_run",
                "external_clients":"not_checked","intent":"not_checked"},
            "pending":{"holes":current_holes,"static_requirements":current_pending.len()},
            "changes":diff.counts(),
            "impact":{"requirements":requirements.len(),"requirement_changes":changed_count,
                "revised_or_removed_retained":revised_retained,
                "boundaries":boundaries.len(),"functions":functions.len()},
        });
        if baseline.relocated_nodes != 0 {
            summary["relocated_nodes"] = json!(baseline.relocated_nodes);
        }
        let base_members = if baseline.has_translation() {
            baseline.historical().function_memberships()
        } else {
            before_members
        };
        let mut dispatches = UnchangedDispatches::between(base, &candidate);
        let unchanged_dispatch_examples = requirements
            .values()
            .filter_map(|row| {
                if row.change != Change::Affected
                    || !row.before.is_some_and(|requirement| {
                        requirement.retained && requirement.native_example
                    })
                {
                    return None;
                }
                let Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(_),
                    substitute: None,
                    ..
                } = &base.nodes[&row.id]
                else {
                    return None;
                };
                let [target] = targets.as_slice() else {
                    return None;
                };
                dispatches.contains(*target, inputs).then_some(row.id)
            })
            .collect();
        let verifier_change = publication::VerifierChange::between(base, &candidate);
        Ok(Self {
            baseline,
            candidate,
            base_members,
            current_members,
            seeds,
            requirements,
            boundaries,
            functions,
            verifier_change,
            pending_checks: current_holes + current_pending.len(),
            file_effect_changes: OnceCell::new(),
            unchanged_dispatch_examples,
            shared_library_examples,
            candidate_read_budgets,
            baseline_observations: Default::default(),
            candidate_observations: Default::default(),
            summary,
        })
    }

    fn replay(
        &self,
        examples: &[(Id, &Node)],
        compare_baseline: bool,
        verified: Option<&VerifiedArtifact>,
        reuse: bool,
        evidence: Option<&evidence::Evidence>,
    ) -> (Vec<prior::ComparedRow>, replay_cache::ReusedExamples) {
        let reuse = reuse && verified.is_none();
        let mut reused = replay_cache::ReusedExamples::default();
        let historic = self.baseline.historical();
        let baseline_rows = compare_baseline.then(|| {
            let mut pending = Vec::new();
            let mut approved = Vec::new();
            for &(id, _) in examples {
                let original = self.baseline.source_id(id);
                let node = &historic.nodes[&original];
                if let Some(evidence) = evidence.filter(|evidence| evidence.contains(original)) {
                    approved.push(prior::recorded(
                        id,
                        node,
                        historic,
                        !evidence.toolchain_changed(),
                    ));
                } else {
                    pending.push((id, node));
                }
            }
            reused.recorded_baseline = approved.len();
            let (mut rows, count) =
                self.baseline_observations
                    .replay(historic, reuse, &pending, |selected| {
                        prior::run(historic, historic, &self.base_members, selected, None, None)
                    });
            reused.baseline = count;
            if !approved.is_empty() {
                rows.extend(approved);
                rows.sort_by_key(|row| row.id);
            }
            rows
        });
        let (candidate, count) =
            self.candidate_observations
                .replay(&self.candidate, reuse, examples, |selected| {
                    prior::run(
                        &self.candidate,
                        &self.baseline.graph,
                        &self.current_members,
                        selected,
                        verified,
                        baseline_rows.as_deref().map(|rows| (historic, rows)),
                    )
                });
        reused.candidate = count;
        reused.shared_functions = candidate.iter().filter(|row| row.shared()).count();
        (prior::compare(candidate, baseline_rows), reused)
    }

    fn historical(&self) -> &Graph {
        self.baseline.historical()
    }

    fn select_revisions(
        &self,
        plan: Option<&plan::PreparedPlan>,
        explicit: &BTreeSet<Id>,
        target: Option<Id>,
    ) -> Outcome<plan::Revisions> {
        plan::select_revisions(
            &self.baseline.graph,
            &self.candidate,
            self.verifier_change,
            plan,
            explicit,
            target,
        )
    }

    fn require_verifier_approval(&self, commit: &str, revisions: &plan::Revisions) -> Outcome<()> {
        let Some(revision) = self
            .verifier_revision(revisions)
            .filter(|revision| !revision.approved)
        else {
            return Ok(());
        };
        let mut diagnostic = Diagnostic::new(
            "release_preservation_needs_review",
            revision.candidate_requirement,
            "approve the output verifier revision before compiling the release",
        );
        diagnostic.release_preservation = Some(Box::new(json!({
            "base_commit":commit,"stage":"plan","checks":{
                "status":"needs_review","output_verifier_revision":revision
            }
        })));
        Err(vec![diagnostic])
    }

    fn verifier_revision(
        &self,
        revisions: &plan::Revisions,
    ) -> Option<preservation::VerifierRevision> {
        self.verifier_change
            .map(|change| preservation::VerifierRevision {
                requirement: self.baseline.source_id(change.requirement),
                candidate_requirement: change.candidate_requirement,
                verifier: change.verifier,
                approved: revisions.publication_verifier == Some(change.candidate_requirement),
            })
    }

    fn require_preservation(
        &self,
        commit: &str,
        verified: &VerifiedArtifact,
        revisions: &plan::Revisions,
        revision_target: Option<Id>,
        evidence: Option<(&str, &evidence::Evidence)>,
    ) -> Outcome<Value> {
        let (assessment, mut items, used) = preservation::summarize(
            self,
            Some(verified),
            false,
            revisions,
            evidence.map(|(_, record)| record),
        );
        let mut receipt = json!({"base_commit":commit,"checks":assessment});
        if let Some((filename, evidence)) = evidence {
            receipt["baseline_evidence"] = evidence.receipt(filename, used.recorded_baseline);
        }
        let approved: BTreeSet<_> = revisions
            .requirements
            .iter()
            .copied()
            .chain(revisions.publication_verifier)
            .collect();
        if let Some(target) = revision_target {
            let samples: Vec<_> = approved.iter().take(4).collect();
            receipt["approved_revision_scope"] =
                json!({"target":target,"count":approved.len(),"sample_ids":samples});
        } else if !approved.is_empty() {
            receipt["approved_revisions"] = json!(approved);
        }
        if assessment.status == preservation::Status::Passed {
            return Ok(receipt);
        }
        self.baseline.annotate(&mut items);
        let (code, message) = if assessment.status == preservation::Status::Failed {
            (
                "release_preservation_failed",
                "the proposed release violates a baseline contract",
            )
        } else {
            (
                "release_preservation_needs_review",
                "the proposed release has baseline obligations that need review",
            )
        };
        let mut diagnostic = Diagnostic::new(code, None, message);
        receipt["items"] = json!(items);
        diagnostic.release_preservation = Some(Box::new(receipt));
        Err(vec![diagnostic])
    }

    pub(crate) fn render_snapshot(&self, projection: Projection) -> Outcome<Value> {
        self.render(projection, None)
    }

    fn render(
        &self,
        projection: Projection,
        evidence_file: Option<(&str, &evidence::Evidence)>,
    ) -> Outcome<Value> {
        let evidence = evidence_file.map(|(_, evidence)| evidence);
        let toolchain_changed = evidence.is_some_and(evidence::Evidence::toolchain_changed);
        let Projection {
            section,
            after,
            target,
            base_predicate,
            domain,
            compare_baseline,
            reuse,
            example_scope,
        } = projection;
        let is_native = matches!(section, Section::PriorExamples | Section::PriorSummary);
        if evidence.is_some() && (!is_native || !compare_baseline || reuse) {
            return Err(evidence::invalid(
                "recorded evidence needs paired native review without session reuse",
            ));
        }
        if reuse && !is_native && !matches!(section, Section::Preservation) {
            return Err(failure(
                "invalid_arguments",
                None,
                "reuse applies to sections that execute historical examples",
            ));
        }
        if (compare_baseline || example_scope != ExampleScope::Superseded) && !is_native {
            return Err(failure(
                "invalid_arguments",
                None,
                "compare_baseline and example_scope apply to prior_examples and prior_summary",
            ));
        }
        if matches!(section, Section::PriorSummary | Section::Preservation) && after.is_some() {
            return Err(failure(
                "invalid_arguments",
                None,
                match section {
                    Section::PriorSummary => {
                        "prior_summary checks all matching examples in one request"
                    }
                    _ => "preservation does not take a page cursor",
                },
            ));
        }
        let needs_target = matches!(
            section,
            Section::ImpactPath | Section::Equivalence | Section::Postcondition
        );
        if needs_target != target.is_some() || needs_target && after.is_some() {
            return Err(failure(
                "invalid_arguments",
                None,
                "impact_path, equivalence and postcondition require target without a page cursor",
            ));
        }
        if matches!(section, Section::Postcondition) != base_predicate.is_some() {
            return Err(failure(
                "invalid_arguments",
                None,
                "base_predicate is required for postcondition review",
            ));
        }
        if domain.is_some() && !matches!(section, Section::Equivalence) {
            return Err(failure(
                "invalid_arguments",
                None,
                "domain applies to equivalence review",
            ));
        }
        let Self {
            baseline,
            candidate,
            seeds,
            requirements,
            boundaries,
            functions,
            summary,
            ..
        } = self;
        let base = &baseline.graph;
        let mut prior_summary = None;
        let mut comparison_summary = None;
        let mut retained_scope = None;
        let mut c_abi_summary = None;
        let mut preservation_summary = None;
        let mut file_effect_summary = None;
        let mut reused_examples = None;
        let mut shared_function_examples = 0;
        let mut recorded_baseline = 0;
        let requirement_row =
            |id, row: &Item<Requirement>| declaration_row(base, candidate, id, row.change, row);
        let (mut items, next_after) = match section {
            Section::Requirements => page(requirements, after, |_| true, requirement_row),
            Section::RequirementChanges => page(
                requirements,
                after,
                |row| row.change != Change::Affected,
                requirement_row,
            ),
            Section::PriorExamples | Section::PriorSummary => {
                let retained_example = |row: &Item<Requirement>| {
                    retained_example(row, example_scope)
                        && (toolchain_changed
                            || !self.unchanged_dispatch_examples.contains(&row.id))
                };
                if example_scope == ExampleScope::Affected {
                    let selected = requirements
                        .values()
                        .filter(|row| retained_example(row))
                        .count();
                    let retained = base
                        .nodes
                        .values()
                        .filter(|node| {
                            matches!(
                                node,
                                Node::Requirement {
                                    retained: true,
                                    expected_result: Some(_),
                                    ..
                                } | Node::Requirement {
                                    retained: true,
                                    exit_code: Some(_),
                                    ..
                                }
                            )
                        })
                        .count();
                    let mut scope = json!({
                        "kind":example_scope,
                        "selected":selected,
                        "outside_impact":retained - selected,
                    });
                    if !toolchain_changed && !self.unchanged_dispatch_examples.is_empty() {
                        scope["unchanged_dispatch_examples"] =
                            json!(self.unchanged_dispatch_examples.len());
                    }
                    if self.shared_library_examples != 0 {
                        scope["shared_library_examples"] = json!(self.shared_library_examples);
                    }
                    retained_scope = Some(scope);
                }
                let example = |id, _: &Item<Requirement>| (id, &base.nodes[&id]);
                let (examples, next) = if matches!(section, Section::PriorSummary) {
                    let examples = requirements
                        .values()
                        .filter(|row| retained_example(row))
                        .map(|row| example(row.id, row))
                        .collect::<Vec<_>>();
                    (examples, None)
                } else {
                    page(requirements, after, retained_example, example)
                };
                let (rows, reused) =
                    self.replay(&examples, compare_baseline, None, reuse, evidence);
                shared_function_examples = reused.shared_functions;
                recorded_baseline = reused.recorded_baseline;
                reused_examples = reuse.then_some(reused);
                let rows = if matches!(section, Section::PriorSummary) {
                    let (counts, compared, rows) = prior::summarize(rows, compare_baseline);
                    prior_summary = Some(counts);
                    comparison_summary = compared;
                    rows
                } else {
                    rows
                };
                (rows.iter().map(|row| row.report(candidate)).collect(), next)
            }
            Section::PriorRules => {
                let (requirements, next) = page(requirements, after, prior_rule, |id, _| {
                    (id, &base.nodes[&id])
                });
                let rows = rules::run(
                    base,
                    candidate,
                    &self.current_members,
                    &self.candidate_read_budgets,
                    requirements,
                    None,
                );
                (rows.into_iter().map(|row| json!(row)).collect(), next)
            }
            Section::PriorCAbi => {
                let (summary, rows) = c_abi::compare(baseline, candidate);
                c_abi_summary = Some(summary);
                page(&rows, after, |_| true, |_, row| json!(row))
            }
            Section::Preservation => {
                let (summary, cases, reused) =
                    preservation::summarize(self, None, reuse, &plan::Revisions::default(), None);
                preservation_summary = Some(summary);
                reused_examples = reuse.then_some(reused);
                (cases, None)
            }
            Section::ImpactPath => {
                let id = target.expect("impact path has a target");
                if !base.nodes.contains_key(&id) && !candidate.nodes.contains_key(&id) {
                    return Err(failure(
                        "unknown_review_target",
                        id,
                        "select a node from either compared snapshot",
                    ));
                }
                let before = impact::route(id, baseline, candidate, seeds, true);
                let after = impact::route(id, baseline, candidate, seeds, false);
                (vec![json!({"id":id,"before":before,"after":after})], None)
            }
            Section::Equivalence => {
                let target = target.expect("equivalence has a target");
                let prior = baseline.historical();
                if let Some(spec) = domain {
                    let result =
                        crate::native::equivalence::compare_domain(base, candidate, target, &spec)?;
                    return Ok(
                        json!({"section":section,"target":target,"revision":candidate.revision,
                        "base_revision":prior.revision,"base_target":baseline.source_id(target),
                        "domain_compatibility":result}),
                    );
                }
                let (prior_target, result) = baseline.equivalence(candidate, target)?;
                return Ok(
                    json!({"section":section,"target":target,"revision":candidate.revision,
                                 "base_revision":prior.revision,"base_target":prior_target,"equivalence":result}),
                );
            }
            Section::Postcondition => {
                let target = target.expect("postcondition has a target");
                let predicate = base_predicate.expect("postcondition has a predicate");
                let result = baseline.postcondition(candidate, target, predicate)?;
                return Ok(
                    json!({"section":section,"target":target,"revision":candidate.revision,
                                 "base_revision":base.revision,"base_predicate":predicate,"postcondition":result}),
                );
            }
            Section::Boundaries => page(
                boundaries,
                after,
                |_| true,
                |id, row| declaration_row(base, candidate, id, row.change, row),
            ),
            Section::FileEffectChanges => {
                let changes = self
                    .file_effect_changes
                    .get_or_init(|| file_effects::compare(baseline, candidate, boundaries));
                file_effect_summary = Some(&changes.summary);
                page(
                    &changes.items,
                    after,
                    |_| true,
                    |id, row| {
                        let mut item = json!(row);
                        item["id"] = json!(id);
                        item
                    },
                )
            }
            Section::Functions => page(
                functions,
                after,
                |_| true,
                |id, change| json!({"id":id,"change":change}),
            ),
        };
        baseline.annotate(&mut items);
        let mut response = summary.clone();
        response["section"] = json!(section);
        response["items"] = json!(items);
        response["next_after"] = json!(next_after);
        if is_native {
            response["checked"]["native"] = if compare_baseline {
                json!("prior_examples_on_both_versions")
            } else {
                json!("prior_examples_only")
            };
        }
        if let Some(summary) = prior_summary {
            response["prior_summary"] = json!(summary);
        }
        if let Some(summary) = comparison_summary {
            response["baseline_comparison"] = json!(summary);
        }
        if let Some(reused) = reused_examples {
            response["reused_native_examples"] = json!(reused);
        }
        if shared_function_examples != 0 {
            response["shared_function_examples"] = json!(shared_function_examples);
        }
        if let Some((filename, evidence)) = evidence_file {
            response["baseline_evidence"] = evidence.receipt(filename, recorded_baseline);
        }
        if let Some(scope) = retained_scope {
            response["example_scope"] = scope;
        }
        if let Some(summary) = file_effect_summary {
            response["file_effect_changes"] = json!(summary);
        }
        if let Some(summary) = c_abi_summary {
            response["prior_c_abi"] = json!(summary);
        }
        if let Some(summary) = preservation_summary {
            response["checked"]["native"] = json!("prior_examples_on_both_versions");
            response["preservation"] = json!(summary);
        }
        Ok(response)
    }
}

fn retained_example(row: &Item<Requirement>, scope: ExampleScope) -> bool {
    (scope == ExampleScope::Affected || row.change != Change::Affected)
        && row
            .before
            .is_some_and(|before| before.retained && before.native_example)
}

fn prior_rule(row: &Item<Requirement>) -> bool {
    row.before.is_some_and(|before| {
        before.retained
            && (before.runtime_output_commit
                || before.runtime_read_limit
                || row.change != Change::Affected && before.static_condition.is_some())
    })
}

fn declaration_row(
    base: &Graph,
    candidate: &Graph,
    id: Id,
    change: Change,
    row: &impl Serialize,
) -> Value {
    let mut response = json!(row);
    if change == Change::Revised
        && let (Some(before), Some(after)) = (base.nodes.get(&id), candidate.nodes.get(&id))
    {
        let fields = fields::changed(before, after);
        if !fields.is_empty() {
            response["changed_fields"] = json!(fields);
        }
    }
    response
}

fn pending_requirements(analysis: &Analysis) -> BTreeSet<Id> {
    analysis
        .pending_delegations
        .iter()
        .map(|item| item.requirement)
        .chain(
            analysis
                .pending_file_effects
                .iter()
                .map(|item| item.requirement),
        )
        .collect()
}

pub(crate) fn affected(graph: &Graph, seeds: &BTreeSet<Id>) -> BTreeSet<Id> {
    let incoming = graph.incoming();
    let mut affected: BTreeSet<_> = seeds
        .iter()
        .copied()
        .filter(|id| graph.nodes.contains_key(id))
        .collect();
    let mut pending: Vec<_> = affected.iter().copied().collect();
    while let Some(id) = pending.pop() {
        for consumer in incoming.to(id).iter().map(|edge| edge.source) {
            if affected.insert(consumer) {
                pending.push(consumer);
            }
        }
    }
    affected
}

fn boundary_requirements(graph: &Graph) -> BTreeMap<Id, DirectRequirements> {
    let mut links = BTreeMap::<_, DirectRequirements>::new();
    for node in graph.nodes.values() {
        if let Node::Requirement {
            exit_code,
            expected_result,
            ..
        } = node
        {
            for &target in node.requirement_targets(graph).expect("requirement node") {
                let entry = links.entry(target).or_default();
                entry.linked += 1;
                entry.native_examples +=
                    usize::from(exit_code.is_some() || expected_result.is_some());
            }
        }
    }
    links
}

fn read_limits(node: Option<&Node>) -> Option<&[crate::model::FileReadLimit]> {
    match node {
        Some(Node::Requirement {
            file_read_limits, ..
        }) => file_read_limits.as_deref(),
        _ => None,
    }
}

fn output_commit(graph: &Graph, requirement: Id) -> Option<crate::model::OutputPaths> {
    graph.declared_publication(requirement)?.paths.ok()
}

fn boundary(
    id: Id,
    graph: &Graph,
    membership: Option<&crate::model::Membership>,
    links: &BTreeMap<Id, DirectRequirements>,
) -> Option<BoundaryEvidence> {
    let (boundary, target) = match graph.nodes.get(&id)? {
        Node::CExport { function, .. } => (
            Boundary::CExport {
                function: *function,
            },
            *function,
        ),
        Node::Function { .. } => {
            let entry = graph.entry == Some(id);
            let module = membership.filter(|m| m.exported).map(|m| m.module);
            if !entry && module.is_none() {
                return None;
            }
            (Boundary::Function { entry, module }, id)
        }
        _ => return None,
    };
    let direct_requirements = links.get(&target).copied().unwrap_or_default();
    Some(BoundaryEvidence {
        boundary,
        direct_requirements,
    })
}

fn page<T, U>(
    rows: &BTreeMap<Id, T>,
    after: Option<Id>,
    mut include: impl FnMut(&T) -> bool,
    mut item: impl FnMut(Id, &T) -> U,
) -> (Vec<U>, Option<Id>) {
    let mut remaining = rows
        .range((after.map_or(Unbounded, Excluded), Unbounded))
        .filter(|(_, row)| include(row));
    let mut items = Vec::new();
    let mut last = None;
    for (&id, row) in remaining.by_ref().take(PAGE) {
        items.push(item(id, row));
        last = Some(id);
    }
    let next = remaining.next().and(last);
    (items, next)
}
