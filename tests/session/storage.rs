#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
use super::native_process_guard;
use super::{Session, diagnostic, empty_block, entry, initialize, insert, tool};
use serde_json::json;
use std::{fs, process::Command};

#[test]
fn preserved_component_ids_survive_removal_and_require_an_empty_graph() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("program.component.json");
    let mut component = json!({"format":1,"entry":10,"nodes":{
        "10":{"kind":"function","name":"entry","params":[],"returns":"i32","body":20,"result":50},
        "20":{"kind":"block","statements":[30]},
        "30":{"kind":"let","name":"unused","ty":"i32","value":40},
        "40":{"kind":"i32","value":0},
        "50":{"kind":"i32","value":7},
        "60":{"kind":"requirement","retained":true,"targets":[10],"statement":"Report seven","exit_code":7}
    }});
    let assemble =
        json!({"op":"assemble_component","component":"program.component.json","preserve_ids":true});
    for snapshot in ["before.spg.json", "after.spg.json"] {
        fs::write(&source, serde_json::to_vec(&component).unwrap()).unwrap();
        let path = temp.path().join(snapshot);
        let mut session = Session::open(&path);
        session.ok(json!({"op":"begin","revision":0}));
        session.ok(assemble.clone());
        session.ok(json!({"op":"commit"}));
        let state = session.ok(json!({"op":"inspect"}));
        assert_eq!(state["entry"], 10);
        assert_eq!(state["nodes"]["60"], component["nodes"]["60"]);
        let saved = fs::read(&path).unwrap();
        session.ok(json!({"op":"begin","revision":1}));
        assert!(diagnostic(
            &session.ask(assemble.clone()),
            "component_history_requires_empty_graph"
        ));
        assert_eq!(fs::read(&path).unwrap(), saved);
        session.ok(json!({"op":"rollback"}));
        session.close();
        component["nodes"]["20"]["statements"] = json!([]);
        let nodes = component["nodes"].as_object_mut().unwrap();
        nodes.remove("30");
        nodes.remove("40");
    }
}

#[test]
fn transaction_recovers_and_preserves_ids_across_reload() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open(&path);
    assert!(diagnostic(&session.raw(b"{\xff}"), "malformed_request"));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","unexpected":1})),
        "malformed_request"
    ));
    let stale = session.ask(json!({"op":"begin","revision":u32::MAX}));
    assert!(diagnostic(&stale, "stale_revision"));
    assert_eq!(
        stale["diagnostics"][0]["revision"],
        json!({"requested":u32::MAX, "current":0})
    );
    session.ok(json!({"op":"begin","revision":0}));
    assert!(diagnostic(
        &session.ask(json!({"op":"set_entry"})),
        "malformed_request"
    ));
    let result = session.insert(json!({"kind":"bool","value":true}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body, result.clone());

    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "type_mismatch"));
    assert_eq!(rejected["diagnostics"][0]["node"], result);
    assert_eq!(
        rejected["diagnostics"][0]["mismatch"],
        json!({"expected":"i32","actual":"bool"})
    );
    assert!(!path.exists());
    assert_eq!(session.ok(json!({"op":"inspect"}))["nodes"], json!({}));
    assert!(diagnostic(
        &session.ask(json!({"op":"replace","id":result,"node":{"kind":"block","statements":[]}})),
        "wrong_replacement_kind"
    ));
    session.ok(json!({"op":"replace","id":result,"node":{"kind":"hole","ty":"i32"}}));

    let analysis = session.ok(json!({"op":"check","view":"draft"}));
    assert_eq!(
        analysis["holes"],
        json!([{"node":result,"ty":"i32","bindings":[],"functions":[main]}])
    );
    assert_eq!(session.ok(json!({"op":"commit"}))["revision"], 1);
    let snapshot = fs::read(&path).unwrap();
    session.close();

    let mut session = Session::open(&path);
    let inspected = session.ok(json!({"op":"inspect","node":result}));
    assert_eq!(inspected["node"], json!({"kind":"hole","ty":"i32"}));
    let rejected = session.ask(json!({"op":"compile","output":temp.path().join("out")}));
    assert!(diagnostic(&rejected, "unfilled_hole"));

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"remove","id":result}));
    assert_eq!(session.ok(json!({"op":"diff"}))["removed"], json!([result]));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "missing_child"
    ));
    assert_eq!(fs::read(&path).unwrap(), snapshot);
    session.ok(json!({"op":"rollback"}));
    assert_eq!(session.ok(json!({"op":"inspect","node":result})), inspected);
    session.close();
}

#[test]
fn lock_prevents_concurrent_sessions_and_save_failure_retains_the_draft() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let mut competitor = Session::open(&path);
    assert!(diagnostic(&competitor.response(), "project_busy"));
    assert!(!competitor.child.wait().unwrap().success());

    let result = session.insert(json!({"kind":"i32","value":19}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body, result);
    fs::create_dir(&path).unwrap();
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "save_failed"
    ));
    assert_eq!(session.ok(json!({"op":"inspect"}))["revision"], 0);
    assert_eq!(
        session.ok(json!({"op":"inspect","view":"draft"}))["revision"],
        0
    );
    assert_eq!(
        session.ok(json!({"op":"diff"}))["entry"],
        json!({"before":null,"after":main})
    );
    fs::remove_dir(&path).unwrap();

    assert_eq!(session.ok(json!({"op":"commit"}))["revision"], 1);
    session.close();
    let mut reader = Session::open(&path);
    assert_eq!(reader.ok(json!({"op":"inspect"}))["entry"], main);
    reader.close();
}

#[test]
fn scope_and_containment_are_checked_independently() {
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let local = session.insert(json!({"kind":"let","name":"inner","ty":"i32","value":zero}));
    let nested = session.insert(json!({"kind":"block","statements":[local]}));
    let false_expr = session.insert(json!({"kind":"bool","value":false}));
    let branch = session.insert(json!({
        "kind":"if","condition":false_expr,"then_block":nested,"else_block":nested
    }));
    let body = session.insert(json!({"kind":"block","statements":[branch]}));
    let result = session.insert(json!({"kind":"read","binding":local}));
    entry(&mut session, body, result.clone());
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "shared_or_cyclic_child"
    ));

    let otherwise = empty_block(&mut session);
    session.ok(json!({"op":"replace","id":branch,"node":{
        "kind":"if","condition":false_expr,"then_block":nested,"else_block":otherwise
    }}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "binding_out_of_scope"));
    assert_eq!(rejected["diagnostics"][0]["node"], result);
    session.close();
}

#[test]
fn containment_error_reports_the_broken_edge_before_detached_descendants() {
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let original_result = session.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body.clone(), original_result.clone());
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":main,"node":{
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":body
    }}));
    let result = session.ask(json!({"op":"commit"}));
    let diagnostics = result["diagnostics"].as_array().unwrap();
    assert_eq!(diagnostics.len(), 1);
    assert_eq!(diagnostics[0]["code"], "wrong_child_kind");
    assert_eq!(diagnostics[0]["node"], main);

    let new_result = session.insert(json!({"kind":"i32","value":1}));
    session.ok(json!({"op":"replace","id":main,"node":{
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":new_result
    }}));
    let result = session.ask(json!({"op":"commit"}));
    let diagnostics = result["diagnostics"].as_array().unwrap();
    assert_eq!(diagnostics.len(), 1);
    assert_eq!(diagnostics[0]["code"], "detached_node");
    assert_eq!(diagnostics[0]["node"], original_result);
    assert_eq!(session.ok(json!({"op":"inspect"}))["revision"], 1);
    session.close();
}

#[test]
fn load_rejects_duplicate_ids_and_inconsistent_metadata() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    fs::write(
        &path,
        br#"{"format":1,"revision":1,"next_id":2,"entry":null,"nodes":{
        "1":{"kind":"i32","value":0},"1":{"kind":"i32","value":1}
    }}"#,
    )
    .unwrap();
    let mut invalid = Session::open(&path);
    assert!(diagnostic(&invalid.response(), "load_failed"));
    assert!(!invalid.child.wait().unwrap().success());

    fs::write(
        &path,
        br#"{"format":99,"revision":1,"next_id":0,"entry":null,"nodes":{}}"#,
    )
    .unwrap();
    let mut invalid = Session::open(&path);
    let response = invalid.response();
    assert!(diagnostic(&response, "unsupported_format"));
    assert!(diagnostic(&response, "invalid_id_sequence"));
    assert!(!invalid.child.wait().unwrap().success());
}

#[test]
fn module_visibility_is_persisted_and_enforced_at_the_call_site() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("modules.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = vec![
        insert(json!({"kind":"i32","value":42})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"helper","params":[],"body":2,"returns":"i32","result":1}),
        ),
        insert(json!({"kind":"call","function":3,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"api","params":[],"body":5,"returns":"i32","result":4}),
        ),
        insert(json!({"kind":"call","function":3,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"entry","params":[],"body":8,"returns":"i32","result":7}),
        ),
        insert(json!({"kind":"module","name":"library","functions":[3,6],"exports":[6]})),
        insert(json!({"kind":"module","name":"client","functions":[9],"exports":[]})),
        json!({"op":"set_entry","entry":9}),
    ];
    let (failed, denied) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(failed && diagnostic(&denied, "private_callee"));
    assert_eq!(denied["diagnostics"][0]["node"], 7);
    assert!(!path.exists());

    edits[6] = insert(json!({"kind":"call","function":6,"args":[]}));
    let (failed, accepted) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{accepted}");
    assert_eq!(accepted["revision"], 1);

    for (id, node, expected) in [
        (
            10,
            json!({"kind":"module","name":"library","functions":[3,6],"exports":[6,9]}),
            "invalid_module_export",
        ),
        (
            10,
            json!({"kind":"module","name":"library","functions":[3,6],"exports":[6,6]}),
            "duplicate_module_export",
        ),
        (
            11,
            json!({"kind":"module","name":"client","functions":[9,3],"exports":[]}),
            "shared_or_cyclic_child",
        ),
        (
            11,
            json!({"kind":"module","name":"client","functions":[9,10],"exports":[]}),
            "wrong_child_kind",
        ),
    ] {
        let (failed, rejected) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[
                {"op":"replace","id":id,"node":node}
            ]}),
        );
        assert!(failed && diagnostic(&rejected, expected), "{rejected}");
    }

    let (_, overview) = tool(&mut session, "overview", json!({}));
    assert_eq!(
        overview["roots"],
        json!([
            {"id":10,"kind":"module","name":"library","function_count":2,"export_count":1},
            {"id":11,"kind":"module","name":"client","function_count":1,"export_count":0}
        ])
    );
    let (_, members) = tool(&mut session, "overview", json!({"module":10}));
    assert_eq!(members["roots"][0]["id"], 3);
    assert_eq!(members["roots"][0]["exported"], false);
    assert_eq!(members["roots"][1]["id"], 6);
    assert_eq!(members["roots"][1]["exported"], true);
    let (_, selected) = tool(
        &mut session,
        "overview",
        json!({"names":["api","entry"],"module":11}),
    );
    assert_eq!(selected["roots"].as_array().unwrap().len(), 1);
    assert_eq!(selected["roots"][0]["id"], 9);
    let (_, named) = tool(&mut session, "overview", json!({"names":["api"]}));
    assert_eq!(named["roots"][0]["module"], 10);
    assert!(tool(&mut session, "overview", json!({"module":9})).0);

    #[cfg(any(
        all(
            target_os = "macos",
            any(target_arch = "aarch64", target_arch = "x86_64")
        ),
        all(
            target_os = "linux",
            any(target_arch = "aarch64", target_arch = "x86_64"),
            target_env = "gnu"
        )
    ))]
    {
        let _native = native_process_guard();
        let (failed, built) = tool(&mut session, "build", json!({"output":"program"}));
        assert!(!failed, "{built}");
        assert_eq!(
            Command::new(temp.path().join("program"))
                .status()
                .unwrap()
                .code(),
            Some(42)
        );
    }
    session.close();

    let mut raw = Session::open(&path);
    let reopened = raw.ok(json!({"op":"inspect"}));
    assert_eq!(reopened["revision"], 1);
    assert_eq!(reopened["nodes"]["10"]["exports"], json!([6]));
    raw.ok(json!({"op":"begin","revision":1}));
    raw.ok(json!({"op":"replace","id":7,"node":{"kind":"hole","ty":"i32"}}));
    let checked = raw.ok(json!({"op":"check","view":"draft"}));
    assert_eq!(checked["holes"][0]["functions"], json!([6, 9]));
    raw.ok(json!({"op":"rollback"}));
    raw.close();
}
