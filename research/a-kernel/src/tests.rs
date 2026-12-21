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
fn changing_only_the_policy_file_invalidates_its_approval() {
    let approval = challenge(SOURCE, POLICY);
    let changed_policy =
        format!("{POLICY}\n// Even an unrelated comment changes this exact snapshot.\n");
    assert_eq!(challenge(SOURCE, &changed_policy).offset, approval.offset);
    assert_eq!(
        plan(SOURCE, &changed_policy, Some(&approval.approve_all)).unwrap(),
        Plan::StaleApproval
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

fn challenge(source: &str, policy: &str) -> Challenge {
    let Plan::Pending(mut challenges) = plan(source, policy, None).unwrap() else {
        panic!("the product choice should be pending");
    };
    assert_eq!(challenges.len(), 1);
    challenges.pop().unwrap()
}

fn execute(source: &str) {
    let work = tempfile::tempdir().unwrap();
    fs::write(work.path().join("policy.rs"), POLICY).unwrap();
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
    assert!(
        Command::new(work.path().join("report"))
            .status()
            .unwrap()
            .success()
    );
}
