use super::{Session, diagnostic, empty_block, initialize, insert, native_process_guard, tool};
use serde_json::{Value, json};
use std::{fs, process::Command};

#[test]
fn library_delivery_refuses_an_unresolved_retained_boundary_outside_its_native_examples() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("project.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");

    let seed = vec![
        insert(
            json!({"kind":"c_import","symbol":"external_probe","signature":{"params":[],"returns":"i32"}}),
        ),
        insert(json!({"kind":"unsafe_c_call","import":1,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"prepare","params":[],"body":3,"result":2,"returns":"i32"}),
        ),
        insert(json!({"kind":"module","name":"future","functions":[4],"exports":[4]})),
        insert(
            json!({"kind":"requirement","statement":"No file I/O in the future module",
                     "retained":true,"targets":[5],"allowed_file_effects":[]}),
        ),
        insert(json!({"kind":"i32","value":0})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"run","params":[],"body":8,"result":7,"returns":"i32"}),
        ),
        insert(json!({"kind":"module","name":"public","functions":[9],"exports":[9]})),
        insert(json!({"kind":"c_export","symbol":"run","arity":0,"function":9})),
        insert(
            json!({"kind":"requirement","statement":"The published symbol returns zero",
                     "retained":true,"targets":[11],"expected_result":0}),
        ),
    ];
    let (error, committed) = tool(&mut session, "apply", json!({"revision":0,"edits":seed}));
    assert!(!error && committed["revision"] == 1, "{committed}");
    let before = fs::read(&path).unwrap();
    let expected = json!({"code":"pending_verification_conditions","node":6,
        "message":"a required structural condition is unresolved",
        "pending_condition":{"kind":"file_effect","target":4,"witness":{"function":4,"operation":2}}});
    let (error, verified) = tool(&mut session, "verify", json!({"strict":true}));
    assert!(
        error && verified["diagnostics"] == json!([expected]),
        "{verified}"
    );
    let ext = if cfg!(target_os = "macos") {
        "dylib"
    } else {
        "so"
    };
    for dry_run in [false, true] {
        let name = format!("blocked.{ext}");
        let (error, blocked) = tool(
            &mut session,
            "deliver",
            json!({"artifact":"dylib","revision":1,
            "output":name,"edits":[],"dry_run":dry_run}),
        );
        assert!(
            error && blocked["diagnostics"] == json!([expected]),
            "{blocked}"
        );
        assert_eq!(fs::read(&path).unwrap(), before);
        assert!(!temp.path().join(name).exists());
    }

    let (error, optional) = tool(
        &mut session,
        "deliver",
        json!({"artifact":"dylib","revision":1,
        "output":format!("optional.{ext}"),"edits":[{"op":"set_requirement_retained","id":6,"retained":false}]}),
    );
    assert!(
        !error && optional["artifact"]["status"] == "published",
        "{optional}"
    );
    assert_eq!(optional["verified_requirements"], json!([12]));

    let (error, completed) = tool(
        &mut session,
        "deliver",
        json!({"artifact":"dylib","revision":2,
        "output":format!("complete.{ext}"),"edits":[
            {"op":"replace","id":2,"node":{"kind":"i32","value":0}},
            {"op":"set_requirement_retained","id":6,"retained":true}
        ]}),
    );
    assert!(
        !error && completed["artifact"]["status"] == "published",
        "{completed}"
    );
    assert_eq!(completed["verified_requirements"], json!([12]));
    let (error, verified) = tool(&mut session, "verify", json!({"strict":true}));
    assert!(!error && verified["structural"] == json!([6]), "{verified}");
}

#[test]
fn a_build_of_a_saved_regression_cannot_be_reported_as_a_release() {
    use super::sha256;

    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().canonicalize().unwrap();
    let snapshot = root.join("app.spg.json");
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env_remove("MIZUME_RELEASE_POLICY");
    let mut session = Session::start(&mut process, &["mcp"], &snapshot);
    initialize(&mut session, "2025-11-25");
    let seed = json!([
        insert(json!({"kind":"i32","value":9})),
        insert(json!({"kind":"byte_buffer","name":"message"})),
        insert(json!({"kind":"i32","value":65})),
        insert(json!({"kind":"append_byte","buffer":2,"value":3})),
        insert(json!({"kind":"write_stream","buffer":2,"stream":"stdout"})),
        insert(json!({"kind":"i32","value":66})),
        insert(json!({"kind":"append_byte","buffer":2,"value":6})),
        insert(json!({"kind":"write_stream","buffer":2,"stream":"stderr"})),
        insert(json!({"kind":"block","statements":[2,4,5,7,8]})),
        insert(
            json!({"kind":"function","name":"main","params":[],"body":9,"returns":"i32","result":1})
        ),
        json!({"op":"set_entry","entry":10}),
        insert(
            json!({"kind":"requirement","statement":"Keep status, output and diagnostic","targets":[10],
            "retained":true,"exit_code":7,"streams":{"stdout":"A","stderr":"AB"}})
        ),
    ]);
    let (error, saved) = tool(&mut session, "apply", json!({"revision":0,"edits":seed}));
    assert!(!error && saved["revision"] == 1, "{saved}");
    let (error, built) = tool(&mut session, "build", json!({"output":"debug-app"}));
    assert!(!error, "{built}");
    assert_eq!(
        built,
        json!({"status":"built","revision":1,"output":root.join("debug-app")})
    );
    assert_eq!(
        Command::new(root.join("debug-app"))
            .output()
            .unwrap()
            .status
            .code(),
        Some(9)
    );
    let (error, verified) = tool(&mut session, "verify", json!({"strict":true}));
    assert!(
        error && diagnostic(&verified, "acceptance_failed"),
        "{verified}"
    );
    let deliver = |session: &mut Session, edits, dry_run| {
        tool(
            session,
            "deliver",
            json!({"revision":1,"output":"release-app","edits":edits,"dry_run":dry_run}),
        )
    };
    let (error, rejected) = deliver(&mut session, json!([]), false);
    assert!(
        error && diagnostic(&rejected, "acceptance_failed"),
        "{rejected}"
    );
    assert!(!root.join("release-app").exists());

    let original = fs::read(&snapshot).unwrap();
    let fix_exit = json!({"op":"replace","id":1,"node":{"kind":"i32","value":7}});
    for statements in [[2, 4, 7, 5, 8], [2, 4, 5, 8, 7]] {
        let (error, rejected) = deliver(
            &mut session,
            json!([fix_exit,{"op":"replace","id":9,"node":{"kind":"block","statements":statements}}]),
            false,
        );
        assert!(
            error && diagnostic(&rejected, "acceptance_failed"),
            "{rejected}"
        );
        assert_eq!(fs::read(&snapshot).unwrap(), original);
        assert!(!root.join("release-app").exists());
    }

    let fix = json!([fix_exit]);
    let (error, preview) = deliver(&mut session, fix.clone(), true);
    assert!(
        !error && preview["artifact"]["status"] == "verified",
        "{preview}"
    );
    assert_eq!(preview["revision"], 1);
    assert_eq!(preview["candidate_revision"], 2);
    assert_eq!(fs::read(&snapshot).unwrap(), original);
    assert!(!root.join("release-app").exists());
    let (error, published) = deliver(&mut session, fix, false);
    assert!(
        !error && published["artifact"]["status"] == "published",
        "{published}"
    );
    assert_eq!(published["revision"], 2);
    let output = root.join("release-app");
    let digest = sha256(&fs::read(&output).unwrap());
    assert_eq!(published["artifact"]["sha256"], digest);
    assert_eq!(preview["artifact"]["sha256"], digest);
    let execution = Command::new(output).output().unwrap();
    assert_eq!(execution.status.code(), Some(7));
    assert_eq!(execution.stdout, b"A");
    assert_eq!(execution.stderr, b"AB");
    session.close();

    let mut session = Session::open(&snapshot);
    let output = root.join("session-app");
    let compiled = session.ok(json!({"op":"compile","output":output}));
    assert_eq!(
        compiled,
        json!({"status":"built","revision":2,"output":output})
    );
}

#[test]
fn delivery_commits_tested_binary_once_and_reports_publication_conflicts() {
    use std::os::unix::fs::PermissionsExt;

    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let snapshot = root.join("app.spg.json");
    let compiler = root.join("clang");
    fs::write(
        &compiler,
        r#"#!/bin/sh
echo build >> "$DELIVERY_TEST_DIR/compiles"
if test -f "$DELIVERY_TEST_DIR/trigger"; then
    echo contender > "$DELIVERY_TEST_DIR/racing-output"
fi
PATH="$DELIVERY_TEST_CLANG_PATH"
exec clang "$@"
"#,
    )
    .unwrap();
    fs::set_permissions(&compiler, fs::Permissions::from_mode(0o755)).unwrap();
    let compiler_path = std::env::var_os("PATH").unwrap();
    let mut paths = vec![root.to_owned()];
    paths.extend(std::env::split_paths(&compiler_path));
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process
        .env("PATH", std::env::join_paths(paths).unwrap())
        .env("DELIVERY_TEST_CLANG_PATH", compiler_path)
        .env("DELIVERY_TEST_DIR", root);
    let mut session = Session::start(&mut process, &["mcp"], &snapshot);
    initialize(&mut session, "2025-11-25");
    let mut edits = vec![
        insert(json!({"kind":"i32","value":42})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"main","params":[],"body":2,"returns":"i32","result":1}),
        ),
        json!({"op":"set_entry","entry":3}),
    ];
    let deliver = |session: &mut Session, revision, edits: &[Value], output: &str| {
        tool(
            session,
            "deliver",
            json!({"revision":revision,"edits":edits,"output":output}),
        )
    };
    let count_builds = || {
        fs::read_to_string(root.join("compiles"))
            .unwrap_or_default()
            .lines()
            .count()
    };
    let (failed, result) = deliver(&mut session, 0, &edits, "program");
    assert!(
        failed && diagnostic(&result, "no_executable_requirements"),
        "{result}"
    );
    assert!(!snapshot.exists() && !root.join("program").exists());
    let requirement = |code| json!({"kind":"requirement","statement":"Return the required code","targets":[3],"exit_code":code});
    edits.push(insert(requirement(41)));
    let (failed, result) = deliver(&mut session, 0, &edits, "program");
    assert!(
        failed && diagnostic(&result, "acceptance_failed"),
        "{result}"
    );
    assert!(!snapshot.exists() && !root.join("program").exists());
    edits[4] = insert(requirement(42));
    fs::create_dir(&snapshot).unwrap();
    let (failed, result) = deliver(&mut session, 0, &edits, "program");
    assert!(failed && diagnostic(&result, "save_failed"), "{result}");
    assert!(!root.join("program").exists());
    fs::remove_dir(&snapshot).unwrap();
    let before = count_builds();
    let (failed, result) = deliver(&mut session, 0, &edits, "../invalid");
    assert!(failed && diagnostic(&result, "invalid_output"), "{result}");
    let (failed, result) = deliver(&mut session, 0, &edits, "program");
    assert!(!failed, "{result}");
    assert_eq!(count_builds(), before + 1);
    assert_eq!(result["revision"], 1);
    assert_eq!(result["changes"]["added"], json!([1, 2, 3, 4]));
    assert_eq!(result["verified_requirements"], json!([4]));
    assert_eq!(result["artifact"]["status"], "published");
    assert_eq!(
        Command::new(root.join("program")).status().unwrap().code(),
        Some(42)
    );
    let changes = [
        json!({"op":"replace","id":1,"node":{"kind":"i32","value":43}}),
        json!({"op":"replace","id":4,"node":requirement(43)}),
    ];
    let (failed, result) = deliver(&mut session, 1, &changes, "program");
    assert!(failed && diagnostic(&result, "output_exists"), "{result}");
    let (failed, result) = deliver(&mut session, 0, &changes, "racing-output");
    assert!(failed && diagnostic(&result, "stale_revision"), "{result}");
    assert_eq!(
        result["diagnostics"][0]["revision"],
        json!({"requested":0,"current":1})
    );
    assert!(!root.join("racing-output").exists());
    fs::write(root.join("trigger"), b"").unwrap();
    let (failed, result) = deliver(&mut session, 1, &changes, "racing-output");
    assert!(!failed, "{result}");
    assert_eq!(result["revision"], 2);
    assert_eq!(result["changes"]["updated"], json!([1, 4]));
    assert_eq!(result["artifact"]["status"], "failed");
    assert_eq!(
        result["artifact"]["diagnostics"][0]["code"],
        "output_exists"
    );
    assert_eq!(
        fs::read(root.join("racing-output")).unwrap(),
        b"contender\n"
    );
    session.close();
    let mut session = Session::open_as("mcp", &snapshot);
    initialize(&mut session, "2025-11-25");
    let saved = fs::read(&snapshot).unwrap();
    let (failed, result) = deliver(&mut session, 1, &[], "recovered");
    assert!(failed && diagnostic(&result, "stale_revision"), "{result}");
    assert!(!root.join("recovered").exists());
    let (failed, result) = deliver(&mut session, 2, &[], "recovered");
    assert!(!failed && result["revision"] == 2, "{result}");
    assert_eq!(result["verified_requirements"], json!([4]));
    assert_eq!(result["artifact"]["status"], "published");
    assert_eq!(fs::read(&snapshot).unwrap(), saved);
    assert_eq!(
        Command::new(root.join("recovered"))
            .status()
            .unwrap()
            .code(),
        Some(43)
    );
    session.close();
}

#[test]
fn delivery_checks_the_approved_git_baseline_before_commit() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let snapshot = root.join("app.spg.json");
    let requirement = |statement, code| {
        json!({"kind":"requirement","statement":statement,
        "targets":[3],"exit_code":code,"retained":true})
    };
    let mut seed = Session::open(&snapshot);
    seed.ok(json!({"op":"begin","revision":0}));
    seed.insert(json!({"kind":"i32","value":42}));
    empty_block(&mut seed);
    seed.insert(
        json!({"kind":"function","name":"run","params":[],"body":2,"returns":"i32","result":1}),
    );
    seed.ok(json!({"op":"set_entry","entry":3}));
    assert_eq!(seed.insert(requirement("Return the approved code", 42)), 4);
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let tracking = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .args(["track-ids", snapshot.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(tracking.status.success(), "{tracking:?}");
    let original = fs::read(&snapshot).unwrap();
    let git = |args: &[&str]| super::git(root, args);
    git(&["init", "--quiet"]);
    git(&["add", "--", "app.spg.json"]);
    git(&["commit", "--quiet", "-m", "Approve exit 42"]);
    let baseline = git(&["rev-parse", "HEAD"]);

    let mut session = Session::open_as("mcp", &snapshot);
    initialize(&mut session, "2025-06-18");
    let deliver = |session: &mut Session, edits: &[Value], reference: &str| {
        tool(
            session,
            "deliver",
            json!({"revision":2,"edits":edits,"output":"release","preserve_from":reference}),
        )
    };
    let changed_receipt = |code| {
        [
            json!({"op":"replace","id":1,"node":{"kind":"i32","value":code}}),
            json!({"op":"set_requirement_retained","id":4,"retained":false}),
            json!({"op":"replace","id":4,"node":requirement("Revise the stored exit code",code)}),
        ]
    };
    for (code, expected, status) in [
        (43, "release_preservation_failed", "failed"),
        (42, "release_preservation_needs_review", "needs_review"),
    ] {
        let (error, result) = deliver(&mut session, &changed_receipt(code), &baseline);
        assert!(error && diagnostic(&result, expected), "{result}");
        let evidence = &result["diagnostics"][0]["release_preservation"];
        assert_eq!(evidence["base_commit"], baseline);
        assert_eq!(evidence["checks"]["status"], status);
        assert_eq!(
            evidence["checks"]["baseline_comparison"]["regression"],
            usize::from(code != 42)
        );
        assert_eq!(fs::read(&snapshot).unwrap(), original);
        assert!(!root.join("release").exists());
    }
    let edits = [
        insert(json!({"kind":"i32","value":40})),
        insert(json!({"kind":"i32","value":2})),
        json!({"op":"replace","id":1,"node":{"kind":"binary","op":"add","left":5,"right":6}}),
    ];
    let (error, result) = deliver(&mut session, &edits, "HEAD");
    assert!(
        error && diagnostic(&result, "invalid_review_base"),
        "{result}"
    );
    assert!(!root.join("release").exists());
    let (error, result) = deliver(&mut session, &edits, &baseline);
    assert!(!error, "{result}");
    assert_eq!(result["revision"], 3);
    assert_eq!(result["preservation"]["base_commit"], baseline);
    assert_eq!(
        result["preservation"]["checks"]["baseline_comparison"]["passes_in_both"],
        1
    );
    assert_eq!(result["artifact"]["status"], "published");
    assert_eq!(
        Command::new(root.join("release")).status().unwrap().code(),
        Some(42)
    );
}

#[test]
fn retained_file_intent_survives_a_hole_and_separate_implementation_session() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("copy.spg.json");
    let mut author = Session::open_as("mcp", &snapshot);
    initialize(&mut author, "2025-11-25");
    let requirement = json!({"kind":"requirement","statement":"Copy both bytes to the destination",
        "retained":true,"targets":[5],"exit_code":0,"inputs":["in","out"],
        "files":{"setup":{"in":[0,255]},"expect":{"out":[0,255],"in":[0,255]}}});
    let seed = [
        insert(json!({"kind":"parameter","name":"input","ty":"path"})),
        insert(json!({"kind":"parameter","name":"output","ty":"path"})),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"hole","ty":"i32"})),
        insert(
            json!({"kind":"function","name":"copy","params":[1,2],"body":3,"returns":"i32","result":4}),
        ),
        json!({"op":"set_entry","entry":5}),
        insert(requirement.clone()),
    ];
    let (failed, result) = tool(&mut author, "apply", json!({"revision":0,"edits":seed}));
    assert!(!failed && result["revision"] == 1, "{result}");
    let (failed, _) = tool(&mut author, "build", json!({"output":"unfinished"}));
    assert!(failed);
    author.close();

    let saved = fs::read(&snapshot).unwrap();
    let mut implementer = Session::open_as("mcp", &snapshot);
    initialize(&mut implementer, "2025-11-25");
    let (_, overview) = tool(&mut implementer, "overview", json!({}));
    assert!(
        overview["roots"]
            .as_array()
            .unwrap()
            .iter()
            .any(|r| r["id"] == 6 && r["retained"] == true)
    );
    let (_, view) = tool(
        &mut implementer,
        "nodes",
        json!({"ids":[6],"file_sizes_only":true}),
    );
    assert_eq!(view["nodes"][0]["node"]["retained"], true);
    let mut weakened = requirement.clone();
    weakened["files"]["expect"] = json!({});
    for (edit, code) in [
        (
            json!({"op":"replace","id":6,"node":weakened}),
            "retained_requirement",
        ),
        (json!({"op":"remove","id":6}), "retained_requirement"),
        (
            json!({"op":"set_entry","entry":null}),
            "retained_entry_required",
        ),
        (
            json!({"op":"set_requirement_retained","id":5,"retained":false}),
            "expected_requirement",
        ),
    ] {
        let (failed, result) = tool(
            &mut implementer,
            "apply",
            json!({"revision":1,"edits":[edit]}),
        );
        assert!(failed && diagnostic(&result, code), "{result}");
        assert_eq!(fs::read(&snapshot).unwrap(), saved);
    }
    let (failed, result) = tool(
        &mut implementer,
        "deliver",
        json!({"revision":1,"output":"copy","edits":[
            {"op":"replace","id":4,"node":{"kind":"i32","value":0}},
            {"op":"insert","node":{"kind":"read","binding":1}},
            {"op":"insert","node":{"kind":"byte_buffer","name":"data","source":7}},
            {"op":"insert","node":{"kind":"read","binding":2}},
            {"op":"insert","node":{"kind":"save_bytes","buffer":8,"path":9}},
            {"op":"replace","id":3,"node":{"kind":"block","statements":[8,10]}}
        ]}),
    );
    assert!(
        !failed && result["artifact"]["status"] == "published",
        "{result}"
    );
    assert_eq!(result["verified_requirements"], json!([6]));
    implementer.close();
    let mut maintainer = Session::open(&snapshot);
    assert_eq!(
        maintainer.ok(json!({"op":"inspect","node":6}))["node"],
        requirement
    );
    maintainer.ok(json!({"op":"begin","revision":2}));
    assert_eq!(
        maintainer.ask(json!({"op":"remove","id":6}))["diagnostics"][0]["code"],
        "retained_requirement"
    );
    maintainer.ok(json!({"op":"set_requirement_retained","id":6,"retained":false}));
    let mut amended = requirement;
    amended["statement"] =
        json!("Copy the input, preserving the previous output on a read failure");
    amended["files"]["setup"] = json!({"out":"previous"});
    amended["files"]["expect"] = json!({"out":"previous","in":null});
    amended["exit_code"] = json!(74);
    maintainer.ok(json!({"op":"replace","id":6,"node":amended}));
    maintainer.ok(json!({"op":"commit"}));
    assert_eq!(
        maintainer.ok(json!({"op":"verify"}))["checks"][0]["passed"],
        true
    );
    assert_eq!(
        maintainer.ok(json!({"op":"inspect","node":6}))["node"]["retained"],
        true
    );
    maintainer.close();
}
