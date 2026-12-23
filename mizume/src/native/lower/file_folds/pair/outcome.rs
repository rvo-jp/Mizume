//! Convert the native result and its optional input observation to a graph sum.
use super::order::{IssueValue, KEY_REJECTIONS};
use crate::{
    model::{Id, PairedLineOutcome, Type},
    native::lower::{Function, llvm_type, sums},
};
use std::fmt::Write;

pub(super) fn emit(
    code: &mut Function<'_>,
    id: Id,
    outcome: &PairedLineOutcome,
    status: &str,
    issue: Option<IssueValue>,
) {
    let sum = outcome.sum;
    let ty = llvm_type(Type::Sum(sum));
    let complete = format!("%complete_fold_{id}");
    let failed = format!("%failed_fold_{id}");
    sums::emit_variant(
        code.graph,
        &mut code.body,
        sum,
        outcome.complete,
        Some(&format!("%fold_result_{id}")),
        &complete,
    );
    sums::emit_variant(
        code.graph,
        &mut code.body,
        sum,
        outcome.failed,
        Some(status),
        &failed,
    );
    let Some(issue) = issue else {
        writeln!(
            code.body,
            "  %v_{id} = select i1 %file_ok_{id}, {ty} {complete}, {ty} {failed}"
        )
        .unwrap();
        return;
    };

    let error = outcome
        .key_error
        .as_ref()
        .expect("checked key issue mapping");
    let record = Type::Record(
        error
            .record(code.graph, sum)
            .expect("checked key issue record"),
    );
    let sourced = format!("%sourced_key_issue_{id}");
    let location = format!("%located_key_issue_{id}");
    code.insert_field(
        record,
        "zeroinitializer",
        error.right,
        &issue.right,
        &sourced,
    );
    code.insert_field(record, &sourced, error.ordinal, &issue.ordinal, &location);
    let mut result = format!("%ordinary_fold_{id}");
    writeln!(
        code.body,
        "  {result} = select i1 %file_ok_{id}, {ty} {complete}, {ty} {failed}"
    )
    .unwrap();
    let alternatives = KEY_REJECTIONS.into_iter().zip(error.variants());
    for (index, (reason, variant)) in alternatives.enumerate() {
        let fault = format!("%key_issue_variant_{id}_{reason}");
        let matches = format!("%key_issue_matches_{id}_{reason}");
        let chosen = if index + 1 == KEY_REJECTIONS.len() {
            format!("%v_{id}")
        } else {
            format!("%key_outcome_{id}_{reason}")
        };
        sums::emit_variant(
            code.graph,
            &mut code.body,
            sum,
            variant,
            Some(&location),
            &fault,
        );
        writeln!(
            code.body,
            "  {matches} = icmp eq i32 {}, {reason}\n  {chosen} = select i1 {matches}, {ty} {fault}, {ty} {result}",
            issue.reason
        )
        .unwrap();
        result = chosen;
    }
}
