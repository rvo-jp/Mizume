use super::*;

const SOURCE: &str = include_str!("../fixtures/report/main.rs");
const POLICY: &str = include_str!("../fixtures/report/policy.rs");

#[test]
fn compiler_discovery_and_explicit_policy_produce_the_same_result_as_rust_edits() {
    let unrestricted = SOURCE.find(NONE).unwrap();
    assert_eq!(
        plan(SOURCE, POLICY, None).unwrap(),
        Plan::Pending(vec![unrestricted])
    );
    assert_eq!(
        plan(SOURCE, POLICY, Some(unrestricted + 1)).unwrap(),
        Plan::Unsupported
    );

    let expected = SOURCE
        .replace(
            "::core::option::Option::Some(2)",
            "crate::policy::RowLimit::AtMost(2)",
        )
        .replace(NONE, "crate::policy::RowLimit::All");
    assert_eq!(
        plan(SOURCE, POLICY, Some(unrestricted)).unwrap(),
        Plan::Verified(expected.clone())
    );
    execute(&expected);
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
    assert_eq!(
        plan(&source, &policy, source.find(NONE)).unwrap(),
        Plan::Unsupported
    );
}

#[test]
fn arithmetic_and_a_shadowable_constructor_need_a_stronger_rule() {
    for argument in ["::core::option::Option::Some(1 + 1)", "Some(2)"] {
        let source = SOURCE.replace("::core::option::Option::Some(2)", argument);
        assert_eq!(
            plan(&source, POLICY, source.find(NONE)).unwrap(),
            Plan::Unsupported
        );
    }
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
