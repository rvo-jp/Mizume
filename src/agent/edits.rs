//! Execute edits and handle the response for one active draft.
use super::{Apply, DraftMode, ResponseDetail, request_shape::EditBatch};
use crate::{
    diagnostic::{DraftReceipt, summarize_native_failures},
    kernel::{EditChecks, Kernel, Outcome},
    native::RetargetedCExamples,
    protocol::{Reply, Request, execute},
    refactor::PublicMigration,
    review::verification::add_proof_reuse_counts,
    store::ApplyIdentity,
};
use serde_json::{Value, json};

pub(super) fn apply(
    args: Apply,
    kernel: &mut Kernel,
    operation: Option<&ApplyIdentity>,
) -> Outcome<Value> {
    apply_checked(args, kernel, None, operation, |_, _| Ok(()))
}

pub(super) fn apply_checked(
    args: Apply,
    kernel: &mut Kernel,
    retargeted: Option<&RetargetedCExamples>,
    operation: Option<&ApplyIdentity>,
    check: impl FnOnce(&Kernel, &mut Value) -> Outcome<()>,
) -> Outcome<Value> {
    let mode = args.draft;
    let mut checks = EditChecks {
        verify: args.verify,
        reuse: args.reuse,
        repair_from_base: args.repair_from_base,
        policy: args.call_policy,
        migration: args.public_migration,
    };
    let verification = EditBatch::Apply(mode).validate(&args.edits, &checks)?;
    if mode == DraftMode::Discard {
        kernel.discard_held(args.revision)?;
        return Ok(json!({"revision":args.revision,"discarded":true}));
    }
    if mode == DraftMode::Resume {
        checks = kernel.resume_checks(args.revision)?;
    } else {
        checks.migration = public_migration(checks.migration, &args.edits);
        if mode == DraftMode::Keep {
            kernel.begin_held(args.revision, checks.clone())?;
        } else {
            kernel.begin(args.revision)?;
        }
    }
    run_edit_batch(
        kernel,
        args.edits,
        mode,
        args.diagnostics,
        |kernel, mut response| {
            let (commit, examples) =
                kernel.finish_edit(&checks, verification, retargeted, operation, |kernel| {
                    check(kernel, &mut response)
                })?;
            if let Some(examples) = examples {
                merge_receipt(&mut response, &examples);
            }
            merge_receipt(&mut response, &commit);
            if checks.reuse {
                add_proof_reuse_counts(
                    &mut response,
                    commit.proofs.reused_result_equivalence,
                    commit.proofs.reused_postconditions,
                );
            }
            summarize_edit_receipt(args.receipt, &mut response);
            Ok(response)
        },
    )
}

pub(super) fn public_migration(
    supplied: Option<PublicMigration>,
    edits: &[Request],
) -> Option<PublicMigration> {
    supplied.or_else(|| match edits {
        [Request::IntroduceVariant(spec)] => Some(spec.clone()),
        _ => None,
    })
}

pub(super) fn execute_indexed(kernel: &mut Kernel, edit: Request, index: usize) -> Outcome<Reply> {
    execute(edit, kernel).map_err(|mut diagnostics| {
        for diagnostic in &mut diagnostics {
            diagnostic.edit = Some(index);
        }
        diagnostics
    })
}

pub(super) fn run_edit_batch(
    kernel: &mut Kernel,
    edits: Vec<Request>,
    mode: DraftMode,
    detail: ResponseDetail,
    finish: impl FnOnce(&mut Kernel, Value) -> Outcome<Value>,
) -> Outcome<Value> {
    let revision = kernel.draft()?.revision;
    let mut applied = 0;
    let mut result = (|| {
        let mut response = json!({});
        let mut inserted = Vec::new();
        let mut refactorings = Vec::new();
        for (index, edit) in edits.into_iter().enumerate() {
            let result = execute_indexed(kernel, edit, index)?;
            applied += 1;
            let summary = match result {
                Reply::Inserted { id } => {
                    inserted.push(json!({"edit":index,"id":id}));
                    None
                }
                Reply::BoundArgument(report) => {
                    inserted.push(json!({"edit":index,"id":report.id}));
                    (report.inherited_examples.is_some() || report.delegation_requirement.is_some())
                        .then(|| json!(report))
                }
                Reply::Refactoring(report) => Some(report),
                Reply::VerifiedEdit(report) => {
                    response = report;
                    None
                }
                Reply::Empty {} => None,
                Reply::Query(_) => unreachable!("edit batch only executes edits"),
            };
            if let Some(mut summary) = summary {
                summary["edit"] = json!(index);
                refactorings.push(summary);
            }
        }
        response["inserted"] = json!(inserted);
        if !refactorings.is_empty() {
            response["refactorings"] = json!(refactorings);
        }
        finish(kernel, response)
    })();
    if let Err(diagnostics) = &mut result {
        if mode == DraftMode::Atomic {
            kernel
                .rollback()
                .expect("failed edit batch retains its draft");
        } else if let Some(first) = diagnostics.first_mut() {
            let draft = kernel.draft().expect("failed edit batch retains its draft");
            first.draft = Some(DraftReceipt {
                revision,
                next_id: draft.next_id,
                applied_edits: applied,
            });
        }
        if matches!(detail, ResponseDetail::Summary) {
            summarize_native_failures(diagnostics);
        }
    }
    result
}

pub(super) fn merge_receipt(response: &mut Value, receipt: &impl serde::Serialize) {
    let Value::Object(fields) = json!(receipt) else {
        unreachable!("receipt serializes as an object");
    };
    response
        .as_object_mut()
        .expect("response is an object")
        .extend(fields);
}

pub(super) fn summarize_edit_receipt(detail: ResponseDetail, response: &mut Value) {
    if matches!(detail, ResponseDetail::Summary) {
        for (requirements, count) in [
            ("verified_requirements", "verified_requirements_count"),
            (
                "verified_result_equivalence",
                "verified_result_equivalence_count",
            ),
            ("verified_postconditions", "verified_postconditions_count"),
        ] {
            if let Some(confirmed) = response.as_object_mut().unwrap().remove(requirements) {
                response[count] = json!(
                    confirmed
                        .as_array()
                        .expect("verified requirements are IDs")
                        .len()
                );
            }
        }
    }
}
