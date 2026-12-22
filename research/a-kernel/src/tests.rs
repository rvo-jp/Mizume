use super::*;

const SOURCE: &str = include_str!("../fixtures/report/main.rs");
const POLICY: &str = include_str!("../fixtures/report/policy.rs");

#[test]
fn compiler_discovery_and_explicit_policy_produce_the_same_result_as_rust_edits() {
    let approval = challenge(SOURCE, POLICY);
    assert_eq!(Some(approval.offset), SOURCE.find(NONE));
    assert_eq!(
        plan(SOURCE, POLICY, Some("unknown")).unwrap(),
        Plan::StaleApproval
    );

    let expected = SOURCE
        .replace(
            "::core::option::Option::Some(2)",
            "crate::policy::RowLimit::AtMost(2)",
        )
        .replace(NONE, "crate::policy::RowLimit::All");
    assert_eq!(
        plan(SOURCE, POLICY, Some(&approval.approve_all)).unwrap(),
        Plan::Verified(expected.clone())
    );
    execute(&expected);
}

#[test]
fn old_approval_cannot_follow_a_different_none_at_the_same_offset() {
    let older = SOURCE.replace(
        "fn main() {",
        "fn backup() -> Vec<u32> { policy::rows(policy::RowLimit::AtMost(3)) }\n\nfn main() {",
    );
    let newer = older
        .replace("fn export()", "fn backup()")
        .replace(
            "fn backup() -> Vec<u32> { policy::rows(policy::",
            "fn export() -> Vec<u32> { policy::rows(policy::",
        )
        .replace(
            "assert_eq!(export(), vec![1, 2, 3, 4]);",
            "assert_eq!(backup(), vec![1, 2, 3, 4]);\n    assert_eq!(export(), vec![1, 2, 3]);",
        );

    let old_approval = challenge(&older, POLICY);
    let new_approval = challenge(&newer, POLICY);
    assert_eq!(old_approval.offset, new_approval.offset);
    assert_eq!(
        plan(&newer, POLICY, Some(&old_approval.approve_all)).unwrap(),
        Plan::StaleApproval
    );
    let Plan::Verified(candidate) = plan(&newer, POLICY, Some(&new_approval.approve_all)).unwrap()
    else {
        panic!("current approval must allow the current candidate");
    };
    execute(&candidate);
}

#[test]
fn an_unused_closed_report_declaration_can_reuse_the_existing_approval() {
    let approval = challenge(SOURCE, POLICY);
    let changed_policy = format!("{POLICY}\nconst _REPORT_NOTE_LABEL: &str = \"draft\";\n");
    assert_eq!(challenge(SOURCE, &changed_policy).offset, approval.offset);
    let before = approved_candidate(SOURCE, POLICY);
    let Plan::Verified(after) = plan(SOURCE, &changed_policy, Some(&approval.approve_all)).unwrap()
    else {
        panic!("an unreachable declaration should not invalidate the closed report approval");
    };
    assert_eq!(before, after);
    execute_with_policy(&before, POLICY);
    execute_with_policy(&after, &changed_policy);
}

#[test]
fn an_ordinary_extension_outside_the_closed_rule_requires_a_current_snapshot() {
    let old_approval = challenge(SOURCE, POLICY);
    let changed_policy = format!("{POLICY}\nfn unused_label() -> &'static str {{ \"draft\" }}\n");
    assert_eq!(
        plan(SOURCE, &changed_policy, Some(&old_approval.approve_all)).unwrap(),
        Plan::StaleApproval
    );
    let candidate = approved_candidate(SOURCE, &changed_policy);
    execute_with_policy(&candidate, &changed_policy);
}

#[test]
fn the_same_call_text_can_resolve_to_a_different_same_typed_report() {
    // Keep both imports the same length so even the argument byte position coincides.
    let before_import = "use policy        as report;";
    let after_import = "use policy::other as report;";
    let source = SOURCE
        .replace("mod policy;", &format!("mod policy;\n{before_import}"))
        .replace(
            "policy::rows(::core::option::Option::None)",
            "report::rows(::core::option::Option::None)",
        );
    let policy = format!(
        "{POLICY}\npub mod other {{ pub fn rows(_: super::RowLimit) -> Vec<u32> {{ vec![9] }} }}"
    );
    let after = source.replace(before_import, after_import);
    let approval = challenge(&source, &policy);
    assert_eq!(source.find(NONE), after.find(NONE));
    assert_eq!(
        plan(&after, &policy, Some(&approval.approve_all)).unwrap(),
        Plan::Unsupported
    );

    let candidate = approved_candidate(&source, &policy);
    execute_with_policy(&candidate, &policy);
    // Simulate reusing the old choice based on the unchanged call spelling and argument.
    execute_with_policy(
        &candidate
            .replace(before_import, after_import)
            .replace("export(), vec![1, 2, 3, 4]", "export(), vec![9]"),
        &policy,
    );
}

#[test]
fn even_an_unchanged_resolved_declaration_can_inherit_different_behavior() {
    // The public rows function is identical. Only its internal selector changes.
    let before_policy = format!(
        "{}\nuse self::standard as selected;\nfn standard() -> std::ops::RangeInclusive<u32> {{ 1..=4 }}\nfn extended() -> std::ops::RangeInclusive<u32> {{ 8..=11 }}",
        POLICY.replace("1..=4", "selected()"),
    );
    let after_policy = before_policy.replace("standard as selected", "extended as selected");
    let approval = challenge(SOURCE, &before_policy);
    assert_eq!(
        plan(SOURCE, &after_policy, Some(&approval.approve_all)).unwrap(),
        Plan::StaleApproval
    );
    let candidate = approved_candidate(SOURCE, &before_policy);
    assert_eq!(candidate, approved_candidate(SOURCE, &after_policy));
    execute_with_policy(&candidate, &before_policy);
    execute_with_policy(
        &candidate
            .replace("weekly(), vec![1, 2]", "weekly(), vec![8, 9]")
            .replace("export(), vec![1, 2, 3, 4]", "export(), vec![8, 9, 10, 11]"),
        &after_policy,
    );
}

#[test]
fn finds_a_later_caller_through_a_module_alias_without_a_call_site_list() {
    let source = SOURCE
        .replace(
            "policy::rows(::core::option::Option::None)",
            "policy::rows(policy::RowLimit::All)",
        )
        .replace(
            "fn main() {",
            r#"
use policy as renamed_policy;

fn dashboard() -> Vec<u32> {
    renamed_policy::rows(::core::option::Option::Some(3))
}

fn main() {
    assert_eq!(dashboard(), vec![1, 2, 3]);
"#,
        );

    let Plan::Verified(candidate) = plan(&source, POLICY, None).unwrap() else {
        panic!("the compiler should resolve the new caller");
    };
    assert_eq!(
        candidate.matches("crate::policy::RowLimit::AtMost").count(),
        2
    );
    execute(&candidate);
}

#[test]
fn a_same_typed_argument_to_a_different_function_blocks_the_batch() {
    let source = SOURCE.replace(
        "fn main() {",
        r#"
fn main() {
    policy::other::rows(::core::option::Option::Some(1));
"#,
    );
    let policy = format!("{POLICY}\npub mod other {{ pub fn rows(_: super::RowLimit) {{}} }}");
    assert_eq!(plan(&source, &policy, None).unwrap(), Plan::Unsupported);
}

#[test]
fn arithmetic_and_a_shadowable_constructor_need_a_stronger_rule() {
    for argument in ["::core::option::Option::Some(1 + 1)", "Some(2)"] {
        let source = SOURCE.replace("::core::option::Option::Some(2)", argument);
        assert_eq!(plan(&source, POLICY, None).unwrap(), Plan::Unsupported);
    }
}

const FORWARDING: &str = include_str!("../fixtures/report/forwarding.rs");

#[test]
fn forwards_the_change_to_leaf_callers_and_preserves_the_preview_adapter() {
    let approval = challenge(FORWARDING, POLICY);
    assert_eq!(Some(approval.offset), FORWARDING.find(NONE));
    let expected = FORWARDING
        .replace(
            "fn render(limit: Option<u32>)",
            "fn render(limit: crate::policy::RowLimit)",
        )
        .replace(
            "fn scheduled(limit: Option<u32>)",
            "fn scheduled(limit: crate::policy::RowLimit)",
        )
        .replace(
            "::core::option::Option::Some(3)",
            "crate::policy::RowLimit::AtMost(3)",
        )
        .replacen(NONE, "crate::policy::RowLimit::All", 1);
    assert_eq!(approved_candidate(FORWARDING, POLICY), expected);
    execute(&expected);
}

#[test]
fn an_inferred_function_value_keeps_the_signature_change_pending() {
    let source = FORWARDING.replace(
        "    let export_rows =",
        "    let _render_type = observe_type(render);\n    let export_rows =",
    );
    let source = format!(
        "{source}\nfn observe_type<T>(_: impl Fn(T) -> Vec<u32>) -> &'static str {{ std::any::type_name::<T>() }}\n"
    );
    assert_eq!(plan(&source, POLICY, None).unwrap(), Plan::Unsupported);
}

#[test]
fn a_runtime_selected_input_requires_provenance_before_an_all_rows_choice() {
    let policy = format!(
        "{}\n{}",
        POLICY.replace("1..=4", "selected()"),
        r#"
fn selected() -> std::vec::IntoIter<u32> {
    let path = std::env::var_os("REPORT_INPUT").unwrap();
    let input = std::fs::read_to_string(path).unwrap();
    input.lines().map(|line| line.parse().unwrap()).collect::<Vec<_>>().into_iter()
}
"#,
    );
    let old_approval = challenge(FORWARDING, POLICY);
    for approval in [None, Some(old_approval.approve_all.as_str())] {
        assert_eq!(
            plan(FORWARDING, &policy, approval).unwrap(),
            Plan::MissingProviderEvidence {
                offset: FORWARDING.find(NONE).unwrap()
            }
        );
    }

    let candidate = approved_candidate(FORWARDING, POLICY);
    let report = compile_report(&candidate, &policy);
    for name in ["original-source", "parallel-source"] {
        let path = report.path().join(name);
        fs::write(&path, "1\n2\n3\n4\n").unwrap();
        assert!(
            Command::new(report.path().join("report"))
                .env("REPORT_INPUT", path)
                .status()
                .unwrap()
                .success()
        );
    }
}

fn challenge(source: &str, policy: &str) -> Challenge {
    let Plan::Pending(mut challenges) = plan(source, policy, None).unwrap() else {
        panic!("the product choice should be pending");
    };
    assert_eq!(challenges.len(), 1);
    challenges.pop().unwrap()
}

fn approved_candidate(source: &str, policy: &str) -> String {
    let approval = challenge(source, policy);
    let Plan::Verified(candidate) = plan(source, policy, Some(&approval.approve_all)).unwrap()
    else {
        panic!("current approval should produce a candidate");
    };
    candidate
}

fn execute(source: &str) {
    execute_with_policy(source, POLICY);
}

fn execute_with_policy(source: &str, policy: &str) {
    let work = compile_report(source, policy);
    assert!(
        Command::new(work.path().join("report"))
            .status()
            .unwrap()
            .success()
    );
}

fn compile_report(source: &str, policy: &str) -> tempfile::TempDir {
    let work = tempfile::tempdir().unwrap();
    fs::write(work.path().join("policy.rs"), policy).unwrap();
    fs::write(work.path().join("main.rs"), source).unwrap();
    let compile = Command::new("rustc")
        .current_dir(work.path())
        .args(["--edition=2024", "main.rs", "-o", "report"])
        .output()
        .unwrap();
    assert!(
        compile.status.success(),
        "{}",
        String::from_utf8_lossy(&compile.stderr)
    );
    work
}

mod typed_comparison {
    use super::{check, execute_with_policy};

    const REPORT: &str = r#"
mod policy;

fn main() {
    assert_eq!(policy::at_most(2), vec![1, 2]);
    assert_eq!(policy::export(), vec![1, 2, 3, 4]);
}
"#;

    const POLICY: &str = r#"
use std::marker::PhantomData;

struct Archive;
struct Refreshed;
struct AlternateArchive;

struct Provider<Source, const FIRST: u32, const LAST: u32>(PhantomData<Source>);
struct ExportApproval<P>(PhantomData<P>);

type Selected = Provider<Archive, 1, 4>;
type Changed = Provider<Refreshed, 8, 11>;
type SameRows = Provider<AlternateArchive, 1, 4>;
type MovedArchive = Provider<Archive, 8, 11>;

const EXPORT: ExportApproval<Provider<Archive, 1, 4>> = ExportApproval(PhantomData);

pub fn at_most(maximum: usize) -> Vec<u32> {
    Selected::at_most(maximum)
}

pub fn export() -> Vec<u32> {
    Selected::all(EXPORT)
}

impl<Source, const FIRST: u32, const LAST: u32> Provider<Source, FIRST, LAST> {
    fn at_most(maximum: usize) -> Vec<u32> {
        (FIRST..=LAST).take(maximum).collect()
    }

    fn all(_: ExportApproval<Self>) -> Vec<u32> {
        (FIRST..=LAST).collect()
    }
}
"#;

    #[test]
    fn old_export_approval_cannot_follow_a_changed_identity_or_range() {
        for provider in ["Changed", "SameRows", "MovedArchive"] {
            let changed = select(provider);
            let work = tempfile::tempdir().unwrap();
            std::fs::write(work.path().join("policy.rs"), &changed).unwrap();
            let (passed, errors) = check(work.path(), REPORT).unwrap();
            assert!(!passed, "the old approval must not authorize {provider}");
            assert_eq!(errors.len(), 1, "{provider}: {errors:?}");
            assert_eq!(errors[0]["code"]["code"], "E0308");
        }
    }

    #[test]
    fn adding_an_unused_declaration_needs_no_new_typed_approval() {
        execute_with_policy(REPORT, POLICY);
        let extended = format!("{POLICY}\nfn unused_label() -> &'static str {{ \"draft\" }}\n");
        execute_with_policy(REPORT, &extended);
    }

    #[test]
    fn the_policy_owner_can_express_a_new_approved_provider_in_one_place() {
        let policy = select("Changed").replace(
            "const EXPORT: ExportApproval<Provider<Archive, 1, 4>>",
            "const EXPORT: ExportApproval<Changed>",
        );
        let expected = REPORT
            .replace("vec![1, 2]", "vec![8, 9]")
            .replace("vec![1, 2, 3, 4]", "vec![8, 9, 10, 11]");
        execute_with_policy(&expected, &policy);
    }

    #[test]
    fn an_unchanged_approval_type_does_not_prove_the_rows_implementation() {
        let changed = POLICY.replace(
            "        (FIRST..=LAST).collect()",
            "        ((FIRST + 7)..=(LAST + 7)).collect()",
        );
        let work = tempfile::tempdir().unwrap();
        std::fs::write(work.path().join("policy.rs"), &changed).unwrap();
        assert!(check(work.path(), REPORT).unwrap().0);
        let changed_output = REPORT.replace("vec![1, 2, 3, 4]", "vec![8, 9, 10, 11]");
        execute_with_policy(&changed_output, &changed);
    }

    fn select(provider: &str) -> String {
        POLICY.replace(
            "type Selected = Provider<Archive, 1, 4>;",
            &format!("type Selected = {provider};"),
        )
    }
}
