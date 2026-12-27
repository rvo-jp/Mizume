use super::{
    Session, diagnostic, empty_block, entry, failure_codes, git, initialize, insert,
    native_process_guard, replay, sha256, tool,
};
use serde_json::{Value, json};
use std::{fs, process::Command};

mod binary_layouts;
mod file_observation;
mod framed_input;
mod input_capture;
mod ordered_lines;
mod owned_bytes;
mod owned_outcomes;
mod record_projections;
mod returned_output;
mod scoped_artifacts;
mod streamed_output;

#[test]
fn a_file_policy_completes_missing_paths_before_native_verification() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let project = temp.path().join("report.spg.json");
    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");

    let edits: Vec<_> = [
        json!({"kind":"parameter","name":"file","ty":"path"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"byte_buffer","name":"input_bytes","source":2}),
        json!({"kind":"block","statements":[3]}),
        json!({"kind":"byte_len","buffer":3}),
        json!({"kind":"function","name":"file_length","params":[1],"body":4,"result":5,"returns":"i32"}),
        json!({"kind":"parameter","name":"input","ty":"path"}),
        json!({"kind":"parameter","name":"output","ty":"path"}),
        json!({"kind":"parameter","name":"alternate","ty":"path"}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"call","function":6,"args":[10]}),
        json!({"kind":"byte_buffer","name":"report"}),
        json!({"kind":"append_i32","buffer":12,"value":11}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"save_bytes","buffer":12,"path":14}),
        json!({"kind":"block","statements":[12,13,15]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"report_length","params":[7,8,9],"body":16,"result":17,"returns":"i32"}),
        json!({"kind":"requirement","statement":"Use the input and output roles","targets":[18],"retained":true,
            "allowed_file_effects":[{"effect":"read","parameter":7},{"effect":"read","parameter":9},"write"]}),
        json!({"kind":"requirement","statement":"Report the selected input length","targets":[18],
            "inputs":["source.csv","report.txt","alternate.csv"],"exit_code":0,"retained":true,
            "files":{"setup":{"source.csv":"a,b\n","report.txt":"old","alternate.csv":"longer input"},
                     "expect":{"source.csv":"a,b\n","report.txt":"4","alternate.csv":"longer input"}}}),
        json!({"kind":"requirement","statement":"Publish the report only on success",
            "targets":[18],"retained":true,"publish_output_on_success":8}),
        json!({"kind":"requirement","statement":"Use the approved input for this report",
            "targets":[18],"retained":true,"allowed_file_effects":[{"effect":"read","parameter":7},"write"]}),
    ]
    .into_iter()
    .map(insert)
    .chain([
        json!({"op":"set_entry","entry":18}),
        json!({"op":"enforce_file_policy","requirement":19}),
    ])
    .collect();

    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([20]));
    assert_eq!(applied["refactorings"][0]["routed_call_arguments"], 1);
    assert_eq!(applied["refactorings"][0]["routed_file_operations"], 1);
    session.close();

    let alternate = temp.path().join("ambiguous.spg.json");
    let mut session = Session::open_as("mcp", &alternate);
    initialize(&mut session, "2025-11-25");
    let mut ambiguous = edits.clone();
    ambiguous.remove(21);
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":ambiguous}),
    );
    assert!(
        failed && diagnostic(&refused, "ambiguous_file_destination"),
        "{refused}"
    );
    let choice = &refused["diagnostics"][0]["file_routing"];
    assert_eq!(
        choice,
        &json!({"function":18,"path":10,"effects":["read"],"candidate_count":2,
        "candidates":[{"parameter":7,"name":"input"},{"parameter":9,"name":"alternate"}]})
    );
    assert!(!alternate.exists());
    let mut explicit = edits.clone();
    explicit[9]["node"] = json!({"kind":"read","binding":9});
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":explicit}),
    );
    assert!(
        failed && diagnostic(&refused, "file_path_not_allowed"),
        "{refused}"
    );
    assert!(!alternate.exists());

    let mut conflicting = edits.clone();
    conflicting[21]["node"]["allowed_file_effects"] = json!([
        {"effect":"read","parameter":7},{"effect":"write","parameter":9}
    ]);
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":conflicting}),
    );
    assert!(
        failed && diagnostic(&refused, "conflicting_file_destination"),
        "{refused}"
    );
    assert!(!alternate.exists());

    let mut unresolved = edits.clone();
    unresolved[18]["node"]["allowed_file_effects"] = json!(["read", "write"]);
    unresolved[9]["node"] = json!({"kind":"read","binding":7});
    unresolved[13]["node"] = json!({"kind":"read","binding":8});
    unresolved[1]["node"] = json!({"kind":"call","function":27,"args":[28]});
    unresolved.splice(22..22, [
        json!({"kind":"parameter","name":"file","ty":"path"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"read","binding":23}),
        json!({"kind":"call","function":27,"args":[25]}),
        json!({"kind":"function","name":"defer_path","params":[23],"body":24,"result":26,"returns":"path"}),
        json!({"kind":"read","binding":1}),
    ].into_iter().map(insert));
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":unresolved}),
    );
    assert!(
        failed && diagnostic(&refused, "file_policy_pending"),
        "{refused}"
    );
    assert!(!alternate.exists());

    let path = choice["path"].as_u64().unwrap() as usize;
    let input = choice["candidates"]
        .as_array()
        .unwrap()
        .iter()
        .find(|candidate| candidate["name"] == "input")
        .unwrap();
    ambiguous[path - 1]["node"] = json!({
        "kind":"read","binding":input["parameter"]
    });
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":ambiguous}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([20]));
    session.close();

    let mut session = Session::open_as("mcp", &temp.path().join("checked-save.spg.json"));
    initialize(&mut session, "2025-11-25");
    let mut checked_save = edits;
    checked_save.drain(20..22);
    checked_save[9]["node"] = json!({"kind":"read","binding":7});
    checked_save[14]["node"]["regular_destination"] = json!(true);
    checked_save[18]["node"]["allowed_file_effects"] = json!([
        {"effect":"read","parameter":7},{"effect":"read","parameter":8},
        {"effect":"write","parameter":8},{"effect":"write","parameter":9},
    ]);
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":checked_save}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([20]));
    assert_eq!(applied["refactorings"][0]["routed_file_operations"], 1);
}

#[test]
fn a_missing_path_can_satisfy_several_effects_at_the_same_call() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let project = temp.path().join("normalizer.spg.json");
    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");
    let edits: Vec<_> = [
        json!({"kind":"parameter","name":"file","ty":"path"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"byte_buffer","name":"bytes","source":2}),
        json!({"kind":"append_text","buffer":3,"text":"!"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"save_bytes","buffer":3,"path":5}),
        json!({"kind":"block","statements":[3,4,6]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"normalize","params":[1],"body":7,"result":8,"returns":"i32"}),
        json!({"kind":"parameter","name":"source","ty":"path"}),
        json!({"kind":"parameter","name":"current","ty":"path"}),
        json!({"kind":"parameter","name":"archive","ty":"path"}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"call","function":9,"args":[13]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"refresh","params":[10,11,12],"body":15,"result":14,"returns":"i32"}),
        json!({"kind":"requirement","statement":"Refresh the current report","targets":[16],"retained":true,
            "allowed_file_effects":[{"effect":"read","parameter":10},{"effect":"read","parameter":11},
                                    {"effect":"write","parameter":11},{"effect":"write","parameter":12}]}),
        json!({"kind":"requirement","statement":"Only the current report changes","targets":[16],"exit_code":0,
            "inputs":["source","current","archive"],
            "files":{"setup":{"source":"incoming","current":"report","archive":"kept"},
                     "expect":{"source":"incoming","current":"report!","archive":"kept"}}}),
    ]
    .into_iter()
    .map(insert)
    .chain([
        json!({"op":"set_entry","entry":16}),
        json!({"op":"enforce_file_policy","requirement":17}),
    ])
    .collect();
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([18]));
    assert_eq!(applied["refactorings"][0]["routed_call_arguments"], 1);
    session.close();

    let conflicting = temp.path().join("conflicting.spg.json");
    let mut session = Session::open_as("mcp", &conflicting);
    initialize(&mut session, "2025-11-25");
    let mut conflicting_edits = edits;
    conflicting_edits[16]["node"]["allowed_file_effects"]
        .as_array_mut()
        .unwrap()
        .remove(1);
    let (failed, denied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":conflicting_edits}),
    );
    assert!(
        failed && diagnostic(&denied, "conflicting_file_destination"),
        "{denied}"
    );
    assert!(!conflicting.exists());
}

#[test]
fn module_file_roles_complete_paths_through_several_exported_functions() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let project = temp.path().join("transfer.spg.json");
    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");
    let path = |name: &str| json!({"kind":"parameter","name":name,"ty":"path"});
    let hole = || json!({"kind":"hole","ty":"path"});
    let mut edits: Vec<_> = [
        path("source"),
        path("destination"),
        hole(),
        json!({"kind":"byte_buffer","name":"bytes","source":3}),
        hole(),
        json!({"kind":"save_bytes","buffer":4,"path":5}),
        json!({"kind":"block","statements":[4,6]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"copy_file","params":[1,2],"body":7,"result":8,"returns":"i32"}),
    ]
    .into_iter()
    .map(insert)
    .collect();
    let mut callee = 9;
    for name in ["export_report", "run"] {
        let first = edits.len() + 1;
        edits.extend(
            [
                path("source"),
                path("destination"),
                hole(),
                hole(),
                json!({"kind":"call","function":callee,"args":[first+2,first+3]}),
                json!({"kind":"block","statements":[]}),
                json!({"kind":"function","name":name,"params":[first,first+1],"body":first+5,
                "result":first+4,"returns":"i32"}),
            ]
            .into_iter()
            .map(insert),
        );
        callee = edits.len();
    }
    edits.extend([
        insert(json!({"kind":"module","name":"transfer","functions":[9,16,23],"exports":[9,16,23]})),
        insert(json!({"kind":"requirement","statement":"Keep input and output roles on every export",
                      "targets":[24],"retained":true,"allowed_file_effects":[
                          {"effect":"read","argument":0},{"effect":"write","argument":1}]})),
        insert(json!({"kind":"requirement","statement":"Copy the report with both paths bound","targets":[23],
                      "inputs":["input","output"],"exit_code":0,
                      "files":{"setup":{"input":"2027 report\n","output":"old"},
                               "expect":{"input":"2027 report\n","output":"2027 report\n"}}})),
        json!({"op":"set_entry","entry":23}),
        json!({"op":"enforce_file_policy","requirement":25}),
    ]);
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([26]));
    assert_eq!(applied["refactorings"][0]["routed_file_operations"], 2);
    assert_eq!(applied["refactorings"][0]["routed_call_arguments"], 4);
    session.close();

    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");
    let mut revise = Vec::new();
    // The two new wrappers each occupy 14 nodes and call each other.
    let (left, right) = (40, 54);
    for (name, peer, again) in [("check_report", right, true), ("retry_report", left, false)] {
        let first = 27 + revise.len();
        revise.extend([
            path("source"),
            path("destination"),
            json!({"kind":"parameter","name":"again","ty":"bool"}),
            json!({"kind":"read","binding":first+2}),
            hole(),
            hole(),
            json!({"kind":"bool","value":again}),
            json!({"kind":"call","function":peer,"args":[first+4,first+5,first+6]}),
            hole(),
            hole(),
            json!({"kind":"call","function":9,"args":[first+8,first+9]}),
            json!({"kind":"if_value","condition":first+3,"when_true":first+7,
                "when_false":first+10,"returns":"i32"}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"function","name":name,"params":[first,first+1,first+2],"body":first+12,
                "result":first+11,"returns":"i32"}),
        ].into_iter().map(insert));
    }
    revise.extend([
        insert(json!({"kind":"bool","value":true})),
        json!({"op":"replace","id":19,"node":hole()}),
        json!({"op":"replace","id":20,"node":hole()}),
        json!({"op":"replace","id":21,"node":{"kind":"call","function":left,"args":[19,20,55]}}),
        json!({"op":"replace","id":24,"node":{"kind":"module","name":"transfer",
            "functions":[9,16,23,left,right],"exports":[9,16,23,left,right]}}),
        json!({"op":"enforce_file_policy","requirement":25}),
    ]);
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":revise}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([26]));
    assert_eq!(applied["refactorings"][0]["routed_file_operations"], 0);
    assert_eq!(applied["refactorings"][0]["routed_call_arguments"], 10);
}

#[test]
fn native_exit_reports_wrapping_and_preserves_existing_output() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let left = session.insert(json!({"kind":"i32","value":i32::MAX}));
    let right = session.insert(json!({"kind":"i32","value":3}));
    let sum = session.insert(json!({"kind":"binary","op":"add","left":left,"right":right}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let overflowed =
        session.insert(json!({"kind":"binary","op":"less_than","left":sum,"right":zero}));
    let default_result = session.insert(json!({"kind":"i32","value":7}));
    let outcome =
        session.insert(json!({"kind":"let","name":"outcome","ty":"i32","value":default_result}));
    let overflow_result = session.insert(json!({"kind":"i32","value":2}));
    let update = session.insert(json!({"kind":"set","binding":outcome,"value":overflow_result}));
    let then_block = session.insert(json!({"kind":"block","statements":[update]}));
    let else_block = empty_block(&mut session);
    let branch = session.insert(json!({
        "kind":"if","condition":overflowed,"then_block":then_block,"else_block":else_block
    }));
    let body = session.insert(json!({"kind":"block","statements":[outcome,branch]}));
    let result = session.insert(json!({"kind":"read","binding":outcome}));
    let main = entry(&mut session, body, result);
    let requirement = session.insert(json!({
        "kind":"requirement","statement":"The wrapped sum is negative","targets":[main],"exit_code":2
    }));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("program");
    session.ok(json!({"op":"compile","output":binary}));
    assert_eq!(Command::new(&binary).status().unwrap().code(), Some(2));
    assert!(diagnostic(
        &session.ask(json!({"op":"compile","output":binary})),
        "output_exists"
    ));
    assert_eq!(Command::new(&binary).status().unwrap().code(), Some(2));
    let report = session.ok(json!({"op":"verify"}));
    assert_eq!(
        report["checks"],
        json!([{"requirement":requirement,"expected":2,"passed":true}])
    );

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":right,"node":{"kind":"i32","value":0}}));
    session.ok(json!({"op":"commit"}));
    let report = session.ok(json!({"op":"verify"}));
    assert_eq!(report["revision"], 2);
    assert_eq!(report["execution"], json!({"status":"exited","code":7}));
    assert_eq!(report["checks"][0]["passed"], false);
    session.close();
}

#[test]
fn executable_builds_only_the_dependencies_of_its_entry() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let unfinished = session.insert(json!({"kind":"hole","ty":"i32"}));
    let body = empty_block(&mut session);
    let optional = session.insert(json!({
        "kind":"function","name":"optional","params":[],"returns":"i32",
        "body":body,"result":unfinished
    }));
    let import = session.insert(json!({
        "kind":"c_import","symbol":"eventual_dependency","signature":{"params":[],"returns":"i32"}
    }));
    let unlinked = session.insert(json!({"kind":"unsafe_c_call","import":import,"args":[]}));
    let body = empty_block(&mut session);
    let optional_foreign = session.insert(json!({
        "kind":"function","name":"optional_foreign","params":[],"returns":"i32",
        "body":body,"result":unlinked
    }));
    let result = session.insert(json!({"kind":"i32","value":6}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body, result.clone());
    session.insert(json!({
        "kind":"requirement","statement":"The executable returns its approved result",
        "targets":[main],"retained":true,"exit_code":6
    }));
    session.ok(json!({"op":"commit"}));

    let output = temp.path().join("scoped");
    session.ok(json!({"op":"compile","output":output}));
    assert_eq!(Command::new(&output).status().unwrap().code(), Some(6));
    let verification = session.ok(json!({"op":"verify"}));
    assert_eq!(verification["checks"][0]["passed"], true);

    for (revision, function, expected) in [
        (1, optional, "unfilled_hole"),
        (2, optional_foreign, "external_link_required"),
    ] {
        session.ok(json!({"op":"begin","revision":revision}));
        session.ok(json!({
            "op":"replace","id":result,"node":{"kind":"call","function":function,"args":[]}
        }));
        session.ok(json!({"op":"commit"}));
        let refused = temp.path().join(expected);
        let report = session.ask(json!({"op":"compile","output":refused}));
        assert!(diagnostic(&report, expected), "{report}");
        assert!(!refused.exists());
    }
    session.close();
}

#[test]
fn executable_observations_depend_on_reachable_record_layouts() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("sample.spg.json"));
    initialize(&mut session, "2025-11-25");
    let edits = vec![
        insert(json!({"kind":"record_field","name":"code","ty":"i32"})),
        insert(json!({"kind":"record_field","name":"ok","ty":"bool"})),
        insert(json!({"kind":"record_type","name":"Result","fields":[1,2]})),
        insert(json!({"kind":"i32","value":6})),
        insert(json!({"kind":"bool","value":true})),
        insert(json!({"kind":"record_value","record":3,
            "fields":[{"field":1,"value":4},{"field":2,"value":5}]})),
        insert(json!({"kind":"record_get","value":6,"field":1})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"entry","params":[],"body":8,"result":7,"returns":"i32"}),
        ),
        json!({"op":"set_entry","entry":9}),
        insert(
            json!({"kind":"requirement","statement":"The executable keeps its result.",
            "targets":[9],"exit_code":6,"retained":true}),
        ),
    ];
    let (error, report) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!error, "{report}");
    let (error, report) = tool(&mut session, "verify", json!({"strict":true,"reuse":true}));
    assert!(!error, "{report}");
    assert_eq!(report["reused_executable_checks"], 0);
    assert_eq!(report["checks"][0]["passed"], true);

    let edits = vec![
        insert(json!({"kind":"record_field","name":"count","ty":"size"})),
        insert(json!({"kind":"record_type","name":"Draft","fields":[11]})),
    ];
    let (error, report) = tool(&mut session, "apply", json!({"revision":1,"edits":edits}));
    assert!(!error, "{report}");
    let (error, report) = tool(&mut session, "verify", json!({"strict":true,"reuse":true}));
    assert!(!error, "{report}");
    assert_eq!(report["reused_executable_checks"], 1);
    assert_eq!(report["checks"][0]["passed"], true);

    let edits = vec![json!({"op":"replace","id":3,
        "node":{"kind":"record_type","name":"Result","fields":[2,1]}})];
    let (error, report) = tool(&mut session, "apply", json!({"revision":2,"edits":edits}));
    assert!(!error, "{report}");
    let (error, report) = tool(&mut session, "verify", json!({"strict":true,"reuse":true}));
    assert!(!error, "{report}");
    assert_eq!(report["reused_executable_checks"], 0);
    assert_eq!(report["checks"][0]["passed"], true);
    session.close();
}

#[test]
fn native_verification_bounds_nonterminating_programs() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let condition = session.insert(json!({"kind":"bool","value":true}));
    let loop_body = empty_block(&mut session);
    let loop_stmt = session.insert(json!({"kind":"while","condition":condition,"body":loop_body}));
    let body = session.insert(json!({"kind":"block","statements":[loop_stmt]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let main = entry(&mut session, body, result);
    session.insert(
        json!({"kind":"requirement","statement":"Terminates","targets":[main],"exit_code":0}),
    );
    session.ok(json!({"op":"commit"}));
    let report = session.ok(json!({"op":"verify"}));
    assert_eq!(report["execution"], json!({"status":"timed_out"}));
    assert_eq!(report["checks"][0]["passed"], false);
    session.close();
}

#[test]
fn llm_operations_replay_across_sessions() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("demo.spg.json");
    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("../../../examples/create.jsonl"));
    assert_eq!(failure_codes(&report), ["type_mismatch", "unfilled_hole"]);
    assert_eq!(
        report.last().unwrap()["result"]["checks"][0]["passed"],
        true,
        "{:?}",
        report.last()
    );
    session.close();
    fs::copy(&path, temp.path().join("before.spg.json")).unwrap();

    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("../../../examples/update.jsonl"));
    assert_eq!(
        failure_codes(&report),
        ["wrong_replacement_kind", "invalid_target", "missing_child"]
    );
    assert_eq!(
        report.last().unwrap()["result"]["checks"][0]["passed"],
        true,
        "{:?}",
        report.last()
    );
    let diff = session.ok(json!({"op":"diff","base":"before.spg.json"}));
    assert_eq!(diff, json!({"added":[],"removed":[],"updated":[21,38]}));
    assert_eq!(session.ok(json!({"op":"inspect"}))["revision"], 3);
    session.close();

    for (name, expected) in [("demo-v1", 30), ("demo-v2", 56)] {
        let status = Command::new(temp.path().join(name)).status().unwrap();
        assert_eq!(status.code(), Some(expected));
    }
}

#[test]
fn typed_entry_and_stored_inputs_use_the_native_argument_boundary() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("inputs.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits = vec![
        insert(json!({"kind":"parameter","name":"left","ty":"i32"})),
        insert(json!({"kind":"parameter","name":"subtract","ty":"bool"})),
        insert(json!({"kind":"parameter","name":"right","ty":"i32"})),
        insert(json!({"kind":"read","binding":1})),
        insert(json!({"kind":"let","name":"result","ty":"i32","value":4})),
        insert(json!({"kind":"read","binding":2})),
        insert(json!({"kind":"read","binding":1})),
        insert(json!({"kind":"read","binding":3})),
        insert(json!({"kind":"binary","op":"subtract","left":7,"right":8})),
        insert(json!({"kind":"set","binding":5,"value":9})),
        insert(json!({"kind":"block","statements":[10]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"if","condition":6,"then_block":11,"else_block":12})),
        insert(json!({"kind":"block","statements":[5,13]})),
        insert(json!({"kind":"read","binding":5})),
        insert(
            json!({"kind":"function","name":"entry","params":[1,2,3],"body":14,"returns":"i32","result":15}),
        ),
        json!({"op":"set_entry","entry":16}),
        insert(
            json!({"kind":"requirement","statement":"subtract","targets":[16],"exit_code":5,"inputs":[7,true,2]}),
        ),
        insert(
            json!({"kind":"requirement","statement":"keep","targets":[16],"exit_code":7,"inputs":[7,false,2]}),
        ),
        insert(
            json!({"kind":"requirement","statement":"same run","targets":[9],"exit_code":5,"inputs":[7,true,2]}),
        ),
        insert(
            json!({"kind":"requirement","statement":"wrap","targets":[16],"exit_code":255,"inputs":[i32::MIN,true,1]}),
        ),
    ];
    let (failed, result) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{result}");
    assert_eq!(result["revision"], 1);
    for (invalid, code) in [
        (
            json!({"kind":"requirement","statement":"short","targets":[16],"exit_code":0,"inputs":[7,true]}),
            "requirement_input_mismatch",
        ),
        (
            json!({"kind":"requirement","statement":"wrong type","targets":[16],"exit_code":0,"inputs":[7,1,2]}),
            "requirement_input_mismatch",
        ),
        (
            json!({"kind":"requirement","statement":"manual","targets":[16],"inputs":[7,true,2]}),
            "unused_requirement_inputs",
        ),
    ] {
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[insert(invalid)]}),
        );
        assert!(failed && diagnostic(&result, code), "{result}");
    }
    let (failed, result) = tool(&mut session, "build", json!({"output":"run"}));
    assert!(!failed, "{result}");
    let binary = temp.path().join("run");
    for (args, expected) in [
        (vec!["7", "true", "2"], 5),
        (vec!["7", "false", "2"], 7),
        (vec!["-2147483648", "true", "1"], 255),
        (vec!["2147483647", "false", "0"], 255),
        (vec!["+0007", "true", "-0"], 7),
        (vec!["7", "true"], 64),
        (vec!["7", "true", "2", "0"], 64),
        (vec!["2147483648", "false", "0"], 64),
        (vec!["-2147483649", "false", "0"], 64),
        (vec!["999999999999999999999999", "false", "0"], 64),
        (vec!["7", "true", "+"], 64),
        (vec!["7", "false", "-"], 64),
        (vec!["0x7", "true", "2"], 64),
        (vec![" 7", "false", "2"], 64),
        (vec!["7", "true", "2 "], 64),
        (vec!["７", "true", "2"], 64),
        (vec!["7", "False", "2"], 64),
        (vec!["7", "truex", "2"], 64),
        (vec!["7", "", "2"], 64),
        (vec!["7", "true", ""], 64),
    ] {
        assert_eq!(
            Command::new(&binary).args(&args).status().unwrap().code(),
            Some(expected),
            "{args:?}"
        );
    }
    session.close();

    let mut reopened = Session::open(&path);
    let report = reopened.ok(json!({"op":"verify"}));
    assert_eq!(report["revision"], 1);
    assert!(report["execution"].is_null());
    assert_eq!(
        report["runs"],
        json!([
            {"inputs":[7,true,2],"execution":{"status":"exited","code":5}},
            {"inputs":[7,false,2],"execution":{"status":"exited","code":7}},
            {"inputs":[i32::MIN,true,1],"execution":{"status":"exited","code":255}}
        ])
    );
    assert_eq!(
        report["checks"],
        json!([
            {"requirement":17,"expected":5,"passed":true,"run":0},
            {"requirement":18,"expected":7,"passed":true,"run":1},
            {"requirement":19,"expected":5,"passed":true,"run":0},
            {"requirement":20,"expected":255,"passed":true,"run":2}
        ])
    );
    reopened.close();
}

#[test]
fn native_file_checks_isolate_fixtures_and_preserve_output_on_failure() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("files.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = vec![
        insert(json!({"kind":"parameter","name":"input","ty":"path"})),
        insert(json!({"kind":"parameter","name":"output","ty":"path"})),
        insert(json!({"kind":"read","binding":1})),
        insert(json!({"kind":"byte_buffer","name":"payload","source":3})),
        insert(json!({"kind":"byte_buffer","name":"report"})),
        insert(json!({"kind":"i32","value":0})),
        insert(json!({"kind":"byte_at","buffer":4,"index":6})),
        insert(json!({"kind":"append_byte","buffer":5,"value":7})),
        insert(json!({"kind":"byte_len","buffer":4})),
        insert(json!({"kind":"append_i32","buffer":5,"value":9})),
        insert(json!({"kind":"read","binding":2})),
        insert(json!({"kind":"save_bytes","buffer":5,"path":11})),
        insert(json!({"kind":"block","statements":[4,5,8,10,12]})),
        insert(json!({"kind":"i32","value":0})),
        insert(
            json!({"kind":"function","name":"report","params":[1,2],"body":13,"result":14,"returns":"i32"}),
        ),
        json!({"op":"set_entry","entry":15}),
    ];
    for (label, exit, setup, expect) in [
        (
            "success",
            0,
            json!({"in":"abc"}),
            json!({"out":"a3","in":"abc"}),
        ),
        ("wrong bytes", 0, json!({"in":"abc"}), json!({"out":"a4"})),
        ("other fixture", 0, json!({"in":"xy"}), json!({"out":"x2"})),
        (
            "bounds failure",
            65,
            json!({"in":[],"out":"previous"}),
            json!({"in":[],"out":"previous"}),
        ),
        ("read failure", 74, json!({}), json!({"out":null})),
    ] {
        edits.push(insert(json!({
            "kind":"requirement","statement":label,"targets":[15],"exit_code":exit,
            "inputs":["in","out"],"files":{"setup":setup,"expect":expect}
        })));
    }
    edits.extend([
        insert(json!({"kind":"requirement","statement":"no arguments","targets":[15],"exit_code":64})),
        insert(json!({"kind":"requirement","statement":"extra argument","targets":[15],"exit_code":64,
            "inputs":["in","out","extra"],"files":{"setup":{"in":"abc","out":"previous"},"expect":{"out":"previous"}}})),
    ]);
    for (label, setup, expect) in [
        ("binary report", json!([255, 0]), json!([255, 50])),
        ("binary mismatch", json!([255, 0]), json!([254, 50])),
        (
            "equivalent text fixture",
            json!([97, 98, 99]),
            json!([97, 51]),
        ),
    ] {
        edits.push(insert(json!({
            "kind":"requirement","statement":label,"targets":[15],"exit_code":0,
            "inputs":["in","out"],"files":{"setup":{"in":setup},"expect":{"out":expect}}
        })));
    }
    let (failed, committed) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{committed}");
    let (failed, views) = tool(
        &mut session,
        "nodes",
        json!({
            "ids":[19,20,21,23],"subtrees":[{"root":23}],"incoming_to":15,"incoming_context":true,"file_sizes_only":true
        }),
    );
    assert!(!failed, "{views}");
    let selected = &views["nodes"];
    assert_eq!(selected[0]["node"]["file_sizes"]["setup"]["in"], 0);
    assert_eq!(
        selected[1]["node"]["file_sizes"]["expect"],
        json!({"out":null})
    );
    assert!(selected[2]["node"].get("file_sizes").is_none());
    let binary_requirement = &selected[3]["node"];
    assert!(binary_requirement.get("files").is_none());
    assert_eq!(
        binary_requirement["file_sizes"],
        json!({"setup":{"in":2},"expect":{"out":2}})
    );
    assert_eq!(
        views["subtrees"][0]["nodes"][0]["node"],
        *binary_requirement
    );
    let source = views["incoming"]["sources"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == 23)
        .unwrap();
    assert_eq!(source["node"], *binary_requirement);
    let (failed, full) = tool(&mut session, "nodes", json!({"subtree":23}));
    assert!(!failed, "{full}");
    assert_eq!(
        full["subtree"]["nodes"][0]["node"]["files"]["setup"]["in"],
        json!([255, 0])
    );
    for (id, node, code) in [
        (
            7,
            json!({"kind":"byte_at","buffer":1,"index":6}),
            "expected_byte_buffer",
        ),
        (
            16,
            json!({"kind":"requirement","statement":"wrong type","targets":[15],"exit_code":64,"inputs":[1,"out"]}),
            "requirement_input_mismatch",
        ),
    ] {
        let (failed, rejected) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[
                {"op":"replace","id":id,"node":node}
            ]}),
        );
        assert!(failed && diagnostic(&rejected, code), "{rejected}");
    }
    let mut requirement = json!({"kind":"requirement","statement":"fixture names","targets":[15],
        "exit_code":0,"inputs":["ok","dir/out"],"files":{"setup":{"../in":"x"},"expect":{}}});
    let long_name = "界".repeat(64);
    requirement["files"]["expect"][&long_name] = json!(null);
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":16,"node":requirement}
        ]}),
    );
    assert!(failed, "{rejected}");
    let errors = rejected["diagnostics"].as_array().unwrap();
    assert_eq!(errors.len(), 3);
    let locations: Vec<_> = errors
        .iter()
        .map(|error| {
            assert_eq!(error["code"], "invalid_fixture_name");
            assert_eq!(error["node"], 16);
            &error["fixture"]
        })
        .collect();
    assert_eq!(
        json!(locations),
        json!([
            {"field":"inputs","index":1,"name_prefix":"dir/out","byte_length":7},
            {"field":"files.setup","name_prefix":"../in","byte_length":5},
            {"field":"files.expect","name_prefix":"界".repeat(32),"byte_length":192}
        ])
    );
    let (failed, report) = tool(&mut session, "verify", json!({}));
    assert!(!failed, "{report}");
    assert_eq!(report["revision"], 1);
    assert_eq!(report["runs"].as_array().unwrap().len(), 7);
    let checks = report["checks"].as_array().unwrap();
    assert_eq!(
        checks
            .iter()
            .map(|check| check["passed"].as_bool().unwrap())
            .collect::<Vec<_>>(),
        [true, false, true, true, true, true, true, true, false, true]
    );
    assert_eq!(checks[5]["run"], 4);
    assert_eq!(report["runs"][4]["inputs"], json!([]));
    assert_eq!(report["runs"][4]["execution"]["code"], 64);
    assert_eq!(checks[0]["run"], checks[1]["run"]);
    assert_ne!(checks[0]["run"], checks[2]["run"]);
    assert_eq!(checks[1]["files"], json!([{"name":"out","passed":false}]));
    assert_eq!(checks[7]["run"], checks[8]["run"]);
    assert_eq!(checks[9]["run"], checks[0]["run"]);

    for invalid in [json!([-1]), json!([256]), json!([1.5]), json!(null)] {
        let (failed, rejected) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[
                {"op":"replace","id":23,"node":{"kind":"requirement","statement":"invalid byte",
                 "targets":[15],"exit_code":0,"inputs":["in","out"],"files":{"setup":{"in":invalid}}}}
            ]}),
        );
        assert!(
            failed && diagnostic(&rejected, "invalid_arguments"),
            "{rejected}"
        );
    }
    session.close();
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, reopened) = tool(&mut session, "verify", json!({}));
    assert!(!failed && reopened == report, "{reopened}");

    let fix = |id, source, expected| {
        json!({"op":"replace","id":id,"node":{
            "kind":"requirement","statement":"report first byte and length","targets":[15],"exit_code":0,
            "inputs":["in","out"],"files":{"setup":{"in":source},"expect":{"out":expected}}
        }})
    };
    let text_fix = fix(17, json!("abc"), json!("a3"));
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[text_fix]}),
    );
    assert!(
        failed && diagnostic(&rejected, "acceptance_failed"),
        "{rejected}"
    );
    assert_eq!(rejected["diagnostics"].as_array().unwrap().len(), 1);
    let diagnostic = &rejected["diagnostics"][0];
    assert_eq!(diagnostic["node"], 24);
    assert_eq!(
        diagnostic["acceptance"],
        json!({
            "expected_exit_code":0, "actual":{"status":"exited","code":0}, "failed_files":["out"]
        })
    );
    let binary_fix = fix(24, json!([255, 0]), json!([255, 50]));
    let (failed, corrected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[text_fix,binary_fix]}),
    );
    assert!(!failed && corrected["revision"] == 2, "{corrected}");
    assert_eq!(
        corrected["verified_requirements"].as_array().unwrap().len(),
        10
    );

    let (failed, built) = tool(&mut session, "build", json!({"output":"program"}));
    assert!(!failed, "{built}");
    let directory = temp.path().join("work");
    fs::create_dir(&directory).unwrap();
    fs::write(directory.join("input with spaces"), "xy").unwrap();
    fs::create_dir(directory.join("destination")).unwrap();
    fs::write(directory.join("destination/sentinel"), "keep").unwrap();
    for (input, output, code) in [
        ("input with spaces", "output with spaces", 0),
        ("input with spaces", "destination", 74),
        ("destination", "output with spaces", 74),
    ] {
        assert_eq!(
            Command::new(temp.path().join("program"))
                .args([input, output])
                .current_dir(&directory)
                .status()
                .unwrap()
                .code(),
            Some(code)
        );
    }
    assert_eq!(
        fs::read(directory.join("output with spaces")).unwrap(),
        b"x2"
    );
    assert_eq!(
        fs::read(directory.join("destination/sentinel")).unwrap(),
        b"keep"
    );
    assert_eq!(fs::read_dir(&directory).unwrap().count(), 3);
    session.close();
}

#[test]
fn native_tally_initializes_arrays_and_checks_element_access() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("tally.spg.json");
    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("fixtures/tally.jsonl"));
    assert!(failure_codes(&report).is_empty(), "{report:?}");
    let verification = &report.last().unwrap()["result"];
    let codes: Vec<_> = verification["runs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|run| run["execution"]["code"].as_i64())
        .collect();
    assert_eq!(codes, [15, 14, 21, 16, 65, 65].map(Some), "{verification}");
    assert!(
        verification["checks"]
            .as_array()
            .unwrap()
            .iter()
            .all(|check| check["passed"] == true)
    );

    for (id, node, expected) in [
        (4, json!({"kind":"bool","value":true}), "type_mismatch"),
        (25, json!({"kind":"read","binding":3}), "type_mismatch"),
        (
            32,
            json!({"kind":"read","binding":7}),
            "expected_scalar_binding",
        ),
        (
            32,
            json!({"kind":"array_len","array":1}),
            "expected_array_binding",
        ),
    ] {
        session.ok(json!({"op":"begin","revision":1}));
        session.ok(json!({"op":"replace","id":id,"node":node}));
        let rejected = session.ask(json!({"op":"commit"}));
        assert!(diagnostic(&rejected, expected), "{rejected}");
        session.ok(json!({"op":"rollback"}));
    }

    let tally = temp.path().join("tally");
    for index in [i32::MIN, i32::MAX] {
        let status = Command::new(&tally)
            .args([index.to_string().as_str(), "0", "false"])
            .status()
            .unwrap();
        assert_eq!(status.code(), Some(65));
    }

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":7,"node":{
        "kind":"array","name":"counts","ty":"i32","elements":[]
    }}));
    for id in [4, 5, 6] {
        session.ok(json!({"op":"remove","id":id}));
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"compile","output":"empty"}));
    assert_eq!(
        Command::new(temp.path().join("empty"))
            .args(["0", "7", "false"])
            .status()
            .unwrap()
            .code(),
        Some(65)
    );
    session.close();
}

#[test]
fn repeated_byte_appends_check_the_value_count_and_remaining_capacity() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("repeat.spg.json"));
    initialize(&mut session, "2025-11-25");
    let nodes = [
        json!({"kind":"parameter","name":"input","ty":"path"}),
        json!({"kind":"parameter","name":"output","ty":"path"}),
        json!({"kind":"parameter","name":"value","ty":"i32"}),
        json!({"kind":"parameter","name":"count","ty":"i32"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"byte_buffer","name":"destination","source":5}),
        json!({"kind":"read","binding":3}),
        json!({"kind":"read","binding":4}),
        json!({"kind":"append_repeated_byte","buffer":6,"value":7,"count":8}),
        json!({"kind":"read","binding":2}),
        json!({"kind":"save_bytes","buffer":6,"path":10}),
        json!({"kind":"block","statements":[6,9,11]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"repeat","params":[1,2,3,4],"returns":"i32","body":12,"result":13}),
    ];
    let mut edits: Vec<_> = nodes
        .into_iter()
        .map(|node| json!({"op":"insert","node":node}))
        .collect();
    edits.push(json!({"op":"set_entry","entry":14}));
    let (failed, result) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{result}");
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":8,"node":{"kind":"bool","value":true}}
        ]}),
    );
    assert!(failed && diagnostic(&result, "type_mismatch"), "{result}");
    let (failed, result) = tool(&mut session, "build", json!({"output":"program"}));
    assert!(!failed, "{result}");
    session.close();
    let work = temp.path().join("work");
    fs::create_dir(&work).unwrap();
    let limit = 8 * 1024 * 1024;
    for (prefix, value, count, success) in [
        (&b""[..], 0, 0, true),
        (&b"x"[..], 255, 3, true),
        (b"x", 128, limit - 1, true),
        (b"x", 128, limit, false),
        (b"", 1, -1, false),
        (b"", 1, i32::MAX, false),
        (b"", 256, 0, false),
        (b"", -1, 1, false),
    ] {
        fs::write(work.join("in"), prefix).unwrap();
        fs::write(work.join("out"), b"prior output").unwrap();
        let code = Command::new(temp.path().join("program"))
            .current_dir(&work)
            .args(["in", "out", &value.to_string(), &count.to_string()])
            .status()
            .unwrap()
            .code();
        assert_eq!(code, Some(if success { 0 } else { 65 }));
        let bytes = fs::read(work.join("out")).unwrap();
        if success {
            assert_eq!(bytes.len(), prefix.len() + count as usize);
            assert!(
                bytes.starts_with(prefix)
                    && bytes[prefix.len()..].iter().all(|&b| b == value as u8)
            );
        } else {
            assert_eq!(bytes, b"prior output");
        }
        assert_eq!(fs::read(work.join("in")).unwrap(), prefix);
        assert_eq!(fs::read_dir(&work).unwrap().count(), 2);
    }
}

#[test]
fn repeated_array_initializers_execute_once_and_keep_index_bounds() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("repeat.spg.json"));
    initialize(&mut session, "2025-11-25");
    // Each invocation of the initializer appends one marker to its fixture.
    let nodes = [
        json!({"kind":"parameter","name":"file","ty":"path"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"byte_buffer","name":"log","source":2}),
        json!({"kind":"i32","value":65}),
        json!({"kind":"append_byte","buffer":3,"value":4}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"save_bytes","buffer":3,"path":6}),
        json!({"kind":"block","statements":[3,5,7]}),
        json!({"kind":"i32","value":257}),
        json!({"kind":"function","name":"initialize","params":[1],"body":8,"returns":"i32","result":9}),
        json!({"kind":"parameter","name":"file","ty":"path"}),
        json!({"kind":"read","binding":11}),
        json!({"kind":"call","function":10,"args":[12]}),
        json!({"kind":"array","name":"values","ty":"i32","elements":[13],"repeat":4}),
        json!({"kind":"parameter","name":"index","ty":"i32"}),
        json!({"kind":"read","binding":15}),
        json!({"kind":"load_element","array":14,"index":16}),
        json!({"kind":"i32","value":257}),
        json!({"kind":"binary","op":"equal","left":17,"right":18}),
        json!({"kind":"block","statements":[14,23,28]}),
        json!({"kind":"function","name":"main","params":[11,15],"body":20,"returns":"i32","result":29}),
        json!({"kind":"i32","value":2}),
        json!({"kind":"let","name":"status","ty":"i32","value":22}),
        json!({"kind":"i32","value":1}),
        json!({"kind":"set","binding":23,"value":24}),
        json!({"kind":"block","statements":[25]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"if","condition":19,"then_block":26,"else_block":27}),
        json!({"kind":"read","binding":23}),
    ];
    let mut edits: Vec<_> = nodes.into_iter().map(insert).collect();
    edits.push(json!({"op":"set_entry","entry":21}));
    let requirement = |index, code| {
        json!({"kind":"requirement","statement":"Evaluate once and check index",
        "targets":[21],"inputs":["log",index],"exit_code":code,"files":{"setup":{"log":""},"expect":{"log":"A"}}})
    };
    for (index, code) in [(0, 1), (3, 1), (4, 65), (-1, 65)] {
        edits.push(insert(requirement(index, code)));
    }
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits,"verify":true}),
    );
    assert!(!failed, "{result}");
    let array = |elements: Value, count: u32| json!({"kind":"array","name":"values","ty":"i32","elements":elements,"repeat":count});
    for (bad, code) in [
        (array(json!([13]), 2147483648), "array_too_long"),
        (array(json!([]), 4), "invalid_repeat_initializer"),
    ] {
        let mut edits = vec![json!({"op":"replace","id":14,"node":bad})];
        // Preserve containment integrity so the checker reaches the initializer arity check.
        if bad["elements"] == json!([]) {
            for id in [12, 13] {
                edits.push(json!({"op":"remove","id":id}));
            }
        }
        let (failed, result) = tool(&mut session, "apply", json!({"revision":1,"edits":edits}));
        assert!(failed && diagnostic(&result, code), "{result}");
    }
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":14,"node":array(json!([13]),0)},
            {"op":"replace","id":30,"node":requirement(0,65)},{"op":"replace","id":31,"node":requirement(3,65)}
        ]}),
    );
    assert!(!failed, "{result}");
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"replace","id":9,"node":{"kind":"bool","value":true}},
            {"op":"replace","id":10,"node":{"kind":"function","name":"initialize","params":[1],"body":8,"returns":"bool","result":9}},
            {"op":"replace","id":14,"node":{"kind":"array","name":"values","ty":"bool","elements":[13],"repeat":4}},
            {"op":"replace","id":18,"node":{"kind":"bool","value":true}},
            {"op":"replace","id":19,"node":{"kind":"binary","op":"and","left":17,"right":18}},
            {"op":"replace","id":30,"node":requirement(0,1)},{"op":"replace","id":31,"node":requirement(3,1)}
        ]}),
    );
    assert!(!failed, "{result}");
    session.close();
}

#[test]
fn runtime_array_redeclarations_use_the_current_checked_length() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("bounded-array.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));

    let marker = session.insert(json!({"kind":"byte_buffer","name":"marker"}));
    let mark = session.insert(json!({"kind":"append_text","buffer":marker,"text":"I"}));
    let show = session.insert(json!({"kind":"write_stream","buffer":marker,"stream":"stderr"}));
    let initializer = session.insert(json!({"kind":"block","statements":[marker,mark,show]}));
    let initial = session.insert(json!({"kind":"i64","value":"9007199254740993"}));
    let initialize = session.insert(json!({"kind":"function","name":"initialize","params":[],
        "body":initializer,"returns":"i64","result":initial}));

    let first = session.insert(json!({"kind":"parameter","name":"first","ty":"i32"}));
    let requested = session.insert(json!({"kind":"read","binding":first}));
    let again = session.insert(json!({"kind":"read","binding":first}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let increment = session.insert(json!({"kind":"i32","value":1}));
    let grown = session.insert(json!({"kind":"binary","op":"add","left":again,"right":increment}));
    let end_length = session.insert(json!({"kind":"i32","value":1}));
    let schedule = session.insert(
        json!({"kind":"array","name":"lengths","ty":"i32","inline":true,
        "elements":[requested,zero,grown,end_length]}),
    );
    let index = session.insert(json!({"kind":"parameter","name":"index","ty":"size"}));
    let position = session.insert(json!({"kind":"read","binding":index}));
    let current = session.insert(json!({"kind":"size_low_i32","value":position}));
    let extent = session.insert(json!({"kind":"load_element","array":schedule,"index":current}));
    let fill = session.insert(json!({"kind":"call","function":initialize,"args":[]}));
    let declaration = |inline| {
        json!({"kind":"array","name":"values","ty":"i64",
        "elements":[fill],"repeat":{"length":extent,"max":5},"inline":inline})
    };
    let values = session.insert(declaration(false));

    let shape =
        session.insert(json!({"kind":"array_view_type","name":"count_view","element":"i64"}));
    let view_type = json!({"array_view":shape});
    let borrowed = session.insert(json!({"kind":"parameter","name":"borrowed","ty":view_type}));
    let inspect_body = session.insert(json!({"kind":"block","statements":[]}));
    let length = session.insert(json!({"kind":"array_len","array":borrowed}));
    let head = session.insert(json!({"kind":"i32","value":0}));
    let none = session.insert(json!({"kind":"i64","value":-1}));
    let observed = session
        .insert(json!({"kind":"load_element","array":borrowed,"index":head,"otherwise":none}));
    let length_field = session.insert(json!({"kind":"record_field","name":"length","ty":"i32"}));
    let head_field = session.insert(json!({"kind":"record_field","name":"head","ty":"i64"}));
    let record = session.insert(
        json!({"kind":"record_type","name":"array_view","fields":[length_field,head_field]}),
    );
    let view = session.insert(json!({"kind":"record_value","record":record,"fields":[
        {"field":length_field,"value":length},{"field":head_field,"value":observed}
    ]}));
    let inspect = session.insert(
        json!({"kind":"function","name":"inspect","params":[borrowed],
        "body":inspect_body,"result":view,"returns":{"record":record}}),
    );
    let forwarded = session.insert(json!({"kind":"parameter","name":"forwarded","ty":view_type}));
    let read = session.insert(json!({"kind":"read","binding":forwarded}));
    let observation = session.insert(json!({"kind":"call","function":inspect,"args":[read]}));
    let relay_body = session.insert(json!({"kind":"block","statements":[]}));
    let relay = session.insert(
        json!({"kind":"function","name":"relay","params":[forwarded],
        "body":relay_body,"result":observation,"returns":{"record":record}}),
    );
    let loan = session.insert(json!({"kind":"array_borrow","array":values}));
    let summary = session.insert(json!({"kind":"call","function":relay,"args":[loan]}));
    let output = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let report =
        session.insert(json!({"kind":"append_json_line","buffer":output,"record":summary}));
    let target = session.insert(json!({"kind":"i32","value":0}));
    let changed = session.insert(json!({"kind":"i64","value":42}));
    let write = session.insert(json!({"kind":"store_element","array":values,"index":target,
        "value":changed,"status":null}));
    let empty = session.insert(json!({"kind":"i32","value":0}));
    let actual_length = session.insert(json!({"kind":"array_len","array":values}));
    let has_cell = session
        .insert(json!({"kind":"binary","op":"less_than","left":empty,"right":actual_length}));
    let modify = session.insert(json!({"kind":"block","statements":[write]}));
    let skip = session.insert(json!({"kind":"block","statements":[]}));
    let change_if_nonempty = session.insert(json!({"kind":"if","condition":has_cell,
        "then_block":modify,"else_block":skip}));
    let iteration =
        session.insert(json!({"kind":"block","statements":[values,report,change_if_nonempty]}));
    let start = session.insert(json!({"kind":"size","value":0}));
    let count = session.insert(json!({"kind":"array_len","array":schedule}));
    let end = session.insert(json!({"kind":"size_from_u32","value":count}));
    let iterations = session
        .insert(json!({"kind":"for_range","index":index,"start":start,"end":end,"body":iteration}));
    let publish = session.insert(json!({"kind":"write_stream","buffer":output,"stream":"stdout"}));
    let body =
        session.insert(json!({"kind":"block","statements":[schedule,output,iterations,publish]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(json!({"kind":"function","name":"measure","params":[first],
        "body":body,"returns":"i32","result":success}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));

    for (inline, name) in [(false, "heap"), (true, "inline")] {
        if inline {
            session.ok(json!({"op":"begin","revision":1}));
            session.ok(json!({"op":"replace","id":values,"node":declaration(true)}));
            session.ok(json!({"op":"replace","id":loan,"node":{
                "kind":"array_borrow","array":values,"view":shape
            }}));
            session.ok(json!({"op":"commit"}));
        }
        let binary = temp.path().join(name);
        session.ok(json!({"op":"compile","output":binary}));
        for (count, code, stderr, stdout) in [
            (
                "3",
                0,
                "IIII",
                concat!(
                    "{\"length\":3,\"head\":9007199254740993}\n",
                    "{\"length\":0,\"head\":-1}\n",
                    "{\"length\":4,\"head\":9007199254740993}\n",
                    "{\"length\":1,\"head\":9007199254740993}\n"
                ),
            ),
            ("-1", 65, "", ""),
            ("5", 65, "II", ""),
        ] {
            let output = Command::new(&binary).arg(count).output().unwrap();
            assert_eq!(output.status.code(), Some(code), "{name}: {output:?}");
            assert_eq!(output.stderr, stderr.as_bytes(), "{name} with {count}");
            assert_eq!(output.stdout, stdout.as_bytes(), "{name} with {count}");
        }
    }

    session.ok(json!({"op":"begin","revision":2}));
    let extent = session.insert(json!({"kind":"parameter","name":"length","ty":"i32"}));
    let read = session.insert(json!({"kind":"read","binding":extent}));
    let fill = session.insert(json!({"kind":"i32","value":0}));
    let bounded = session.insert(
        json!({"kind":"array","name":"checked","ty":"i32","inline":true,
        "elements":[fill],"repeat":{"length":read,"max":4}}),
    );
    let body = session.insert(json!({"kind":"block","statements":[bounded]}));
    let length = session.insert(json!({"kind":"array_len","array":bounded}));
    let function = session.insert(
        json!({"kind":"function","name":"checked_extent","params":[extent],
        "body":body,"returns":"i32","result":length}),
    );
    session
        .insert(json!({"kind":"module","name":"ffi","functions":[function],"exports":[function]}));
    session.insert(
        json!({"kind":"c_export","function":function,"symbol":"checked_extent",
        "signature":{"params":["i32"],"returns":"i32"}}),
    );
    session.ok(json!({"op":"commit"}));
    let archive = temp.path().join("unpublished.a");
    let rejected =
        session.ask(json!({"op":"compile","artifact":"static_archive","output":archive}));
    assert!(
        rejected["ok"] == false && diagnostic(&rejected, "unsupported_library_effect"),
        "{rejected}"
    );
    assert!(!archive.exists());

    session.ok(json!({"op":"begin","revision":3}));
    let other =
        session.insert(json!({"kind":"array_view_type","name":"other_view","element":"i64"}));
    session.ok(json!({"op":"replace","id":loan,"node":{
        "kind":"array_borrow","array":values,"view":other
    }}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "type_mismatch"), "{rejected}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":3}));
    let index = session.insert(json!({"kind":"i32","value":0}));
    let value = session.insert(json!({"kind":"i64","value":1}));
    let write = session.insert(json!({"kind":"store_element","array":borrowed,
        "index":index,"value":value}));
    session.ok(json!({"op":"replace","id":inspect_body,
        "node":{"kind":"block","statements":[write]}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "read_only_array_view"), "{rejected}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":3}));
    let incoming = session.insert(json!({"kind":"parameter","name":"incoming","ty":view_type}));
    let returned = session.insert(json!({"kind":"read","binding":incoming}));
    let body = session.insert(json!({"kind":"block","statements":[]}));
    session.insert(
        json!({"kind":"function","name":"escaped","params":[incoming],
        "body":body,"result":returned,"returns":view_type}),
    );
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "escaping_array_view"), "{rejected}");
    session.ok(json!({"op":"rollback"}));
    session.close();
}

#[test]
fn repeated_file_fixtures_round_trip_and_share_native_runs_by_bytes() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("fixture.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let run = |byte: u8, count: u64| json!({"byte":byte,"count":count});
    let fixture = |input: Value, expected: Value| {
        json!({"kind":"requirement","statement":"keep the initial file","targets":[3],
        "exit_code":0,"files":{"setup":{"a":input},"expect":{"a":expected}}})
    };
    let mut edits = vec![
        insert(json!({"kind":"i32","value":0})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"main","params":[],"returns":"i32","body":2,"result":1}),
        ),
        json!({"op":"set_entry","entry":3}),
    ];
    for (input, expected) in [
        (run(255, 2), json!([255, 255])),
        (json!([255, 255]), run(255, 2)),
        (run(5, 0), json!("")),
        (json!(""), run(8, 0)),
        (run(128, 8 * 1024 * 1024), run(128, 8 * 1024 * 1024)),
    ] {
        edits.push(insert(fixture(input, expected)));
    }
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits,"verify":true}),
    );
    assert!(!failed, "{result}");
    assert!(fs::metadata(&path).unwrap().len() < 5000);
    session.close();
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, report) = tool(&mut session, "verify", json!({}));
    assert!(
        !failed && report["runs"].as_array().unwrap().len() == 3,
        "{report}"
    );
    assert!(
        report["checks"]
            .as_array()
            .unwrap()
            .iter()
            .all(|row| row["passed"] == true)
    );
    let (failed, views) = tool(&mut session, "nodes", json!({"ids":[4,5]}));
    assert!(!failed, "{views}");
    assert_eq!(
        views["nodes"][0]["node"]["files"]["setup"]["a"],
        run(255, 2)
    );
    assert_eq!(
        views["nodes"][1]["node"]["files"]["setup"]["a"],
        json!([255, 255])
    );
    for (bad, code) in [
        (run(0, 8388609), "fixture_too_large"),
        (json!({"byte":0,"count":-1}), "invalid_arguments"),
        (json!({"byte":256,"count":1}), "invalid_arguments"),
        (json!({"byte":0,"count":1,"extra":1}), "invalid_arguments"),
    ] {
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[insert(fixture(bad,json!("")))]}),
        );
        assert!(failed && diagnostic(&result, code), "{result}");
    }
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[insert(fixture(run(255,2),run(254,2)))]}),
    );
    assert!(
        failed && diagnostic(&result, "acceptance_failed"),
        "{result}"
    );
    session.close();
}

#[test]
fn immutable_table_reads_full_width_and_evaluates_index_even_when_empty() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("table.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let at = session.insert(json!({"kind":"parameter","name":"at","ty":"i32"}));
    let shift = session.insert(json!({"kind":"parameter","name":"shift","ty":"i32"}));
    let index = session.insert(json!({"kind":"bool","value":true}));
    let table = session.insert(
        json!({"kind":"i32_table","index":index,"values":[i32::MIN,i32::MAX],"default":-71}),
    );
    let bits = session.insert(json!({"kind":"read","binding":shift}));
    let result = session
        .insert(json!({"kind":"binary","op":"logical_shift_right","left":table,"right":bits}));
    let body = empty_block(&mut session);
    let main = session.insert(json!({"kind":"function","name":"probe","params":[at,shift],"body":body,"returns":"i32","result":result}));
    session.ok(json!({"op":"set_entry","entry":main}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "type_mismatch"
    ));
    session.ok(json!({"op":"replace","id":index,"node":{"kind":"read","binding":at}}));
    session.ok(json!({"op":"commit"}));
    let full = temp.path().join("full");
    session.ok(json!({"op":"compile","output":full}));
    for (at, value) in [
        (i32::MIN, -71),
        (-1, -71),
        (0, i32::MIN),
        (1, i32::MAX),
        (2, -71),
        (i32::MAX, -71),
    ] {
        for bits in [0, 8, 16, 24] {
            assert_eq!(
                Command::new(&full)
                    .args([at.to_string(), bits.to_string()])
                    .status()
                    .unwrap()
                    .code(),
                Some((value >> bits) & 255)
            );
        }
    }
    session.ok(json!({"op":"begin","revision":1}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let array = session.insert(json!({"kind":"array","name":"one","ty":"i32","elements":[zero]}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[array]}}));
    let load = session.insert(json!({"kind":"load_element","array":array,"index":index}));
    session.ok(json!({"op":"replace","id":table,"node":{"kind":"i32_table","index":load,"values":[],"default":31}}));
    session.ok(json!({"op":"commit"}));
    let empty = temp.path().join("empty");
    session.ok(json!({"op":"compile","output":empty}));
    for (at, status) in [("0", 31), ("1", 65)] {
        assert_eq!(
            Command::new(&empty)
                .args([at, "0"])
                .status()
                .unwrap()
                .code(),
            Some(status)
        );
    }
}

#[test]
fn native_named_choices_use_signed_variant_codes_and_check_the_default() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("named.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let ordinary = session.insert(json!({"kind":"choice_variant","name":"report","code":-1}));
    let checked = session.insert(json!({"kind":"choice_variant","name":"checked","code":0}));
    let projected = session.insert(json!({"kind":"choice_variant","name":"projected","code":17}));
    let choice = session.insert(
        json!({"kind":"choice_type","name":"output","variants":[ordinary,checked,projected]}),
    );
    let parameter =
        session.insert(json!({"kind":"parameter","name":"mode","ty":{"choice":choice}}));
    let read = session.insert(json!({"kind":"read","binding":parameter}));
    let result = session.insert(json!({"kind":"choice_code","value":read}));
    let body = empty_block(&mut session);
    let entry = session.insert(json!({"kind":"function","name":"main","params":[parameter],"body":body,"returns":"i32","result":result}));
    let command = |default| {
        json!({"kind":"command_line","entry":entry,"help":"Pick an output mode\n",
        "choice":{"parameter":parameter,"option":"--mode","default_variant":default}})
    };
    let cli = session.insert(command(&entry));
    session.ok(json!({"op":"set_entry","entry":entry}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "invalid_command_line"
    ));
    session.ok(json!({"op":"replace","id":cli,"node":command(&ordinary)}));
    session.ok(json!({"op":"commit"}));
    let output = temp.path().join("named");
    session.ok(json!({"op":"compile","output":output}));
    let examples: [(&[&str], i32); 4] = [
        (&[], 255),
        (&["--mode", "checked"], 0),
        (&["--mode", "projected"], 17),
        (&["--mode", "unknown"], 64),
    ];
    for (args, expected) in examples {
        let result = Command::new(&output).args(args).output().unwrap();
        assert_eq!(result.status.code(), Some(expected), "{args:?}");
    }
    drop(session);

    let mut agent = Session::open_as("mcp", &path);
    initialize(&mut agent, "2025-06-18");
    let (error, original) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","option_value":"checked"}),
    );
    assert!(!error, "{original}");
    let selection = &original["effect_scope"]["argument"];
    assert_eq!(selection, &json!({"variant":checked}));
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":checked,"node":{"kind":"choice_variant","name":"strict","code":0}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, revised) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","option_value":selection}),
    );
    assert!(!error, "{revised}");
    assert_eq!(revised["effect_scope"]["option_value"], "strict");
    assert_eq!(&revised["effect_scope"]["argument"], selection);
}

#[test]
fn native_cli_positions_follow_the_declared_bindings_across_entry_edits() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let graph = temp.path().join("positions.spg.json");
    let mut session = Session::open(&graph);
    session.ok(json!({"op":"begin","revision":0}));
    let left = session.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
    let right = session.insert(json!({"kind":"parameter","name":"right","ty":"i32"}));
    let enabled = session.insert(json!({"kind":"parameter","name":"enabled","ty":"bool"}));
    let left_value = session.insert(json!({"kind":"read","binding":left}));
    let right_value = session.insert(json!({"kind":"read","binding":right}));
    let selection = session.insert(json!({"kind":"read","binding":enabled}));
    let difference = session.insert(json!({
        "kind":"binary","op":"subtract","left":left_value,"right":right_value,
    }));
    let disabled = session.insert(json!({"kind":"i32","value":42}));
    let result = session.insert(json!({
        "kind":"if_value","condition":selection,"when_true":difference,
        "when_false":disabled,"returns":"i32",
    }));
    let body = empty_block(&mut session);
    let function = |params: [&Value; 3]| {
        json!({"kind":"function","name":"main","params":params,
        "body":body,"returns":"i32","result":result})
    };
    let entry = session.insert(function([&left, &enabled, &right]));
    let command = |positionals: &[&Value]| {
        json!({"kind":"command_line","entry":entry,"positionals":positionals,
        "choice":{"parameter":enabled,"option":"--mode","when_true":"on",
        "when_false":"off","default":true},"help":"compute LEFT RIGHT\n"})
    };
    let cli = session.insert(command(&[&left, &right]));
    let ordered_example = session.insert(
        json!({"kind":"requirement","statement":"keep public LEFT RIGHT order",
        "targets":[entry],"argv":["7","2"],"exit_code":5,"retained":true}),
    );
    let arguments = json!([
        {"parameter":right,"value":"2"},
        {"parameter":enabled,"value":true},
        {"parameter":left,"value":"7"},
    ]);
    let bound = json!({"kind":"requirement","statement":"subtract right from left when enabled",
        "targets":[entry],"arguments":arguments,"exit_code":5,"retained":true});
    let bound_example = session.insert(bound.clone());
    session.insert(
        json!({"kind":"requirement","statement":"keep named option independent",
        "targets":[entry],"argv":["--mode","off","7","2"],"exit_code":42,"retained":true}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));

    session.ok(json!({"op":"begin","revision":1}));
    let new_order = function([&right, &left, &enabled]);
    session.ok(json!({"op":"replace","id":entry,"node":new_order}));
    for invalid_positions in [
        vec![&left],
        vec![&left, &left],
        vec![&left, &right, &enabled],
    ] {
        session.ok(json!({"op":"replace","id":cli,"node":command(&invalid_positions)}));
        assert!(diagnostic(
            &session.ask(json!({"op":"commit"})),
            "invalid_command_line_positionals"
        ));
    }
    session.ok(json!({"op":"replace","id":cli,"node":command(&[&left, &right])}));
    session.ok(json!({"op":"commit"}));
    drop(session);

    let overview = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .args([
            "call",
            graph.to_str().unwrap(),
            "overview",
            r#"{"view":"entry_contract","include_snapshot_sha256":true,"include_file_paths":true}"#,
        ])
        .output()
        .unwrap();
    assert!(overview.status.success());
    let contract: Value = serde_json::from_slice(&overview.stdout).unwrap();
    assert_eq!(contract["revision"], 2);
    assert_eq!(contract["entry"], entry);
    assert_eq!(
        contract["positionals"],
        json!([
            {"parameter":left,"name":"left","type":"i32"},
            {"parameter":right,"name":"right","type":"i32"},
        ])
    );
    assert_eq!(
        contract["option"],
        json!({
            "parameter":enabled,"name":"--mode","values":["off","on"],"default":"on"
        })
    );
    assert_eq!(contract["file_paths"]["read"]["count"], 0);
    assert!(
        contract["snapshot_sha256"]
            .as_str()
            .is_some_and(|sha| sha.len() == 64)
    );

    let report = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .args([
            "call",
            graph.to_str().unwrap(),
            "verify",
            r#"{"strict":true,"summary":true}"#,
        ])
        .output()
        .unwrap();
    assert!(
        report.status.success(),
        "{}",
        String::from_utf8_lossy(&report.stdout)
    );

    fs::copy(&graph, temp.path().join("base.spg.json")).unwrap();
    let mut agent = Session::open_as("mcp", &graph);
    initialize(&mut agent, "2025-06-18");
    for altered in [
        json!([{"parameter":left,"value":"7"},{"parameter":left,"value":"2"}]),
        json!([{"parameter":left,"value":"7"},{"parameter":right,"value":"../outside"}]),
        json!([{"parameter":left,"value":true},{"parameter":right,"value":"2"}]),
        json!([{"parameter":left,"value":"7"},{"parameter":right,"value":"2"},
               {"parameter":disabled,"value":"unexpected"}]),
    ] {
        let mut bad = bound.clone();
        bad["arguments"] = altered;
        let (error, rejected) = tool(
            &mut agent,
            "apply",
            json!({"revision":2,"edits":[{"op":"insert","node":bad}]}),
        );
        assert!(
            error && diagnostic(&rejected, "invalid_executable_arguments"),
            "{rejected}"
        );
    }
    let mut changed_cli = command(&[&right, &left]);
    changed_cli["choice"]["when_true"] = json!("active");
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":cli,"node":changed_cli}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, summary) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"prior_summary","example_scope":"affected","compare_baseline":true}),
    );
    assert!(!error, "{summary}");
    assert_eq!(summary["example_scope"]["selected"], 3);
    assert_eq!(summary["baseline_comparison"]["regression"], 1);
    assert_eq!(summary["baseline_comparison"]["passes_in_both"], 2);
    assert_eq!(summary["items"][0]["id"], ordered_example);
    let (error, examples) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"prior_examples","example_scope":"affected","compare_baseline":true}),
    );
    assert!(!error, "{examples}");
    assert_eq!(examples["items"][1]["id"], bound_example);
    assert_eq!(examples["items"][1]["comparison"], "passes_in_both");
    let (error, path) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"impact_path","target":ordered_example}),
    );
    assert!(!error, "{path}");
    assert_eq!(
        path["items"][0]["after"]["relation"],
        "executable_command_line"
    );
    assert_eq!(path["items"][0]["after"]["steps"][1]["id"], cli);
}

#[test]
fn native_byte_literals_are_read_only_views_including_empty_and_non_utf8() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("literal.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let at = session.insert(json!({"kind":"parameter","name":"at","ty":"i32"}));
    let literal = session.insert(json!({"kind":"byte_view_literal","bytes":[0,255,34,92]}));
    let view =
        session.insert(json!({"kind":"let","name":"constant","ty":"byte_view","value":literal}));
    let writable = session.insert(json!({"kind":"read","binding":view}));
    let at_value = session.insert(json!({"kind":"read","binding":at}));
    let index = session.insert(json!({"kind":"size_from_u32","value":at_value}));
    let value = session.insert(json!({"kind":"i32","value":42}));
    let write = session
        .insert(json!({"kind":"view_write_byte","view":writable,"index":index,"value":value}));
    let yes = session.insert(json!({"kind":"i32","value":0}));
    let no = session.insert(json!({"kind":"i32","value":1}));
    let result = session.insert(json!({"kind":"if_value","condition":write,"when_true":yes,"when_false":no,"returns":"i32"}));
    let body = session.insert(json!({"kind":"block","statements":[view]}));
    let entry = session.insert(json!({"kind":"function","name":"probe","params":[at],"body":body,"returns":"i32","result":result}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "type_mismatch"
    ));
    session.ok(json!({"op":"replace","id":result,"node":{"kind":"view_byte","view":writable,"index":index}}));
    for unused in [write, value, yes, no] {
        session.ok(json!({"op":"remove","id":unused}));
    }
    session.ok(json!({"op":"commit"}));
    let full = temp.path().join("full");
    session.ok(json!({"op":"compile","output":full}));
    for (at, expected) in [("0", 0), ("1", 255), ("2", 34), ("3", 92)] {
        assert_eq!(
            Command::new(&full).arg(at).status().unwrap().code(),
            Some(expected)
        );
    }
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":literal,"node":{"kind":"byte_view_literal","bytes":[]}}));
    session.ok(json!({"op":"commit"}));
    let empty = temp.path().join("empty");
    session.ok(json!({"op":"compile","output":empty}));
    assert_eq!(
        Command::new(&empty).arg("0").status().unwrap().code(),
        Some(255)
    );
}

#[test]
fn native_size_examples_preserve_large_values_in_mixed_batches_and_review() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let maximal = "18446744073709551615";
    let beyond_exact_json = "9007199254740993";
    let body = empty_block(&mut seed);
    let limit = seed.insert(json!({"kind":"size","value":maximal}));
    let private = seed.insert(json!({"kind":"function","name":"limit","params":[],
        "body":body,"result":limit,"returns":"size"}));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"call","function":private,"args":[]}));
    let exported = seed.insert(
        json!({"kind":"function","name":"published_limit","params":[],
        "body":body,"result":result,"returns":"size"}),
    );
    let param = seed.insert(json!({"kind":"parameter","name":"count","ty":"size"}));
    let body = empty_block(&mut seed);
    let count = seed.insert(json!({"kind":"read","binding":param}));
    let echo = seed.insert(
        json!({"kind":"function","name":"echo_count","params":[param],
        "body":body,"result":count,"returns":"size"}),
    );
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":i32::MIN}));
    let signed = seed.insert(json!({"kind":"function","name":"signed","params":[],
        "body":body,"result":result,"returns":"i32"}));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"bool","value":true}));
    let boolean = seed.insert(json!({"kind":"function","name":"boolean","params":[],
        "body":body,"result":result,"returns":"bool"}));
    seed.insert(
        json!({"kind":"module","name":"test","functions":[private,exported,echo,signed,boolean],
        "exports":[exported,echo,signed,boolean]}),
    );
    let oldest = json!({"kind":"requirement","statement":"Keep the full capacity",
        "targets":[exported],"expected_result":{"size":maximal},"retained":true});
    let requirement = seed.insert(oldest.clone());
    for (target, input, expected) in [
        (
            echo,
            json!([{"size":beyond_exact_json}]),
            json!({"size":beyond_exact_json}),
        ),
        (signed, json!([]), json!(i32::MIN)),
        (boolean, json!([]), json!(true)),
    ] {
        seed.insert(
            json!({"kind":"requirement","statement":"Preserve the typed result",
            "targets":[target],"inputs":input,"expected_result":expected,"retained":true}),
        );
    }
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let baseline = dir.path().join("base.spg.json");
    fs::copy(&path, &baseline).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, verified) = tool(&mut mcp, "verify", json!({}));
    assert!(!error, "{verified}");
    let results = verified["function_checks"].as_array().unwrap();
    let observed: Vec<_> = results.iter().map(|row| row["actual"].clone()).collect();
    assert_eq!(
        observed,
        vec![
            json!({"size":maximal}),
            json!({"size":beyond_exact_json}),
            json!(i32::MIN),
            json!(true)
        ]
    );
    assert!(results.iter().all(|row| row["passed"] == true));

    let (error, lifted) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"extract_parameter","function":private,"literal":limit,"name":"capacity"}
        ]}),
    );
    assert!(!error, "{lifted}");
    let mut new = oldest;
    new["expected_result"] = json!({"size":12});
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"change_call_argument","caller":exported,"callee":private,"parameter":"capacity",
                "from":{"size":maximal},"to":{"size":12}},
            {"op":"set_requirement_retained","id":requirement,"retained":false},
            {"op":"replace","id":requirement,"node":new}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, reviewed) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json",
        "section":"prior_examples","compare_baseline":true}),
    );
    assert!(!error, "{reviewed}");
    let case = &reviewed["items"][0];
    assert_eq!(case["comparison"], "regression");
    assert_eq!(
        case["baseline"]["observation"]["actual"],
        json!({"size":maximal})
    );
    assert_eq!(case["observation"]["actual"], json!({"size":12}));

    let (error, invalid) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"edits":[
            {"op":"insert","node":{"kind":"size","value":"18446744073709551616"}}
        ]}),
    );
    assert!(error && diagnostic(&invalid, "invalid_arguments"));
}

#[test]
fn static_archive_rebuilds_exact_bytes_and_links_with_cxx() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let source = root.join("provider.spg.json");
    let mut session = Session::open_as("mcp", &source);
    initialize(&mut session, "2025-06-18");
    let edits = [
        insert(json!({"kind":"parameter","name":"x","ty":"i32"})),
        insert(json!({"kind":"read","binding":1})),
        insert(json!({"kind":"i32","value":17})),
        insert(json!({"kind":"binary","op":"add","left":2,"right":3})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"shifted","params":[1],"returns":"i32","body":5,"result":4}),
        ),
        insert(json!({"kind":"module","name":"provider","functions":[6],"exports":[6]})),
        insert(json!({"kind":"c_export","symbol":"shifted","function":6,
            "signature":{"params":["i32"],"returns":"i32"}})),
        insert(
            json!({"kind":"requirement","statement":"The C caller sees the approved offset",
            "targets":[8],"retained":true,"inputs":[-3],"expected_result":14}),
        ),
    ];
    let (failed, result) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{result}");
    let (failed, result) = tool(
        &mut session,
        "build",
        json!({"artifact":"static_archive","output":"wrong.o"}),
    );
    assert!(failed && diagnostic(&result, "invalid_output"), "{result}");
    assert!(!root.join("wrong.o").exists());
    let (failed, receipt) = tool(
        &mut session,
        "build",
        json!({"artifact":"static_archive","output":"libprovider.a"}),
    );
    assert!(!failed, "{receipt}");
    let archive = root.join("libprovider.a");
    let contents = fs::read(&archive).unwrap();
    assert!(contents.starts_with(b"!<arch>\n"));
    assert_eq!(receipt["revision"], 1);
    assert_eq!(receipt["archive_sha256"], sha256(&contents));
    let (failed, result) = tool(
        &mut session,
        "build",
        json!({"artifact":"static_archive","output":"libprovider.a"}),
    );
    assert!(failed && diagnostic(&result, "output_exists"), "{result}");
    assert_eq!(fs::read(&archive).unwrap(), contents);
    let publish = |session: &mut Session, edits, dry_run| {
        tool(
            session,
            "deliver",
            json!({"artifact":"static_archive","output":"verified.a",
            "revision":1,"edits":edits,"dry_run":dry_run,"export_library_evidence":true}),
        )
    };
    let before = fs::read(&source).unwrap();
    let error = json!([{"op":"replace","id":3,"node":{"kind":"i32","value":18}}]);
    let (failed, rejected) = publish(&mut session, error, false);
    assert!(
        failed && diagnostic(&rejected, "function_example_failed"),
        "{rejected}"
    );
    assert_eq!(fs::read(&source).unwrap(), before);
    assert!(!root.join("verified.a").exists());
    let (failed, preview) = publish(&mut session, json!([]), true);
    assert!(
        !failed && preview["artifact"]["status"] == "verified",
        "{preview}"
    );
    assert_eq!(preview["verified_requirements"], json!([9]));
    assert_eq!(preview["artifact"]["sha256"], receipt["archive_sha256"]);
    assert!(!root.join("verified.a").exists());
    let (failed, release) = publish(&mut session, json!([]), false);
    assert!(
        !failed && release["artifact"]["status"] == "published",
        "{release}"
    );
    assert_eq!(release["artifact"]["sha256"], receipt["archive_sha256"]);
    assert_eq!(
        release["baseline_evidence"]["library"]["sha256"],
        receipt["archive_sha256"]
    );
    assert_eq!(fs::read(root.join("verified.a")).unwrap(), contents);
    assert_eq!(fs::read(&source).unwrap(), before);
    let (failed, overview) = tool(
        &mut session,
        "overview",
        json!({"include_snapshot_sha256":true}),
    );
    assert!(!failed, "{overview}");
    let revision = overview["revision"].as_u64().unwrap();
    for (revision, fingerprint, diagnostic_code) in [
        (
            Value::Null,
            overview["snapshot_sha256"].clone(),
            "invalid_arguments",
        ),
        (json!(revision + 1), Value::Null, "stale_revision"),
        (json!(revision), json!("0".repeat(64)), "stale_snapshot"),
    ] {
        let (failed, result) = tool(
            &mut session,
            "build",
            json!({
                "artifact":"c_header","output":"provider.h","revision":revision,"snapshot_sha256":fingerprint
            }),
        );
        assert!(failed && diagnostic(&result, diagnostic_code), "{result}");
        assert!(!root.join("provider.h").exists());
    }
    let (failed, result) = tool(
        &mut session,
        "build",
        json!({
            "artifact":"c_header","output":"provider.h",
            "revision":revision,"snapshot_sha256":overview["snapshot_sha256"]
        }),
    );
    assert!(!failed, "{result}");
    session.close();

    let other = root.join("other checkout");
    fs::create_dir(&other).unwrap();
    let copied = other.join("producer.spg.json");
    fs::copy(&source, &copied).unwrap();
    let second_archive = other.join("rebuild.a");
    let mut second = Session::open(&copied);
    let repeated =
        second.ok(json!({"op":"compile","artifact":"static_archive","output":second_archive}));
    assert_eq!(repeated["archive_sha256"], receipt["archive_sha256"]);
    assert_eq!(fs::read(second_archive).unwrap(), contents);
    second.close();

    fs::write(
        root.join("client.cpp"),
        concat!(
            "#include \"provider.h\"\n#include <climits>\n",
            "int main() { return shifted(-3) != 14 || shifted(INT_MAX - 16) != INT_MIN; }\n"
        ),
    )
    .unwrap();
    let mut build = Command::new("clang++");
    if cfg!(target_os = "macos") {
        let arch = if cfg!(target_arch = "x86_64") {
            "x86_64"
        } else {
            "arm64"
        };
        build.args(["-arch", arch]);
    }
    let result = build
        .current_dir(root)
        .args(["-std=c++17", "client.cpp", "verified.a", "-o", "client"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    assert!(
        Command::new(root.join("client"))
            .status()
            .unwrap()
            .success()
    );
}

#[test]
fn shared_library_keeps_the_c_abi_and_links_the_pinned_archive() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let mut compiler = Command::new("clang");
    compiler.current_dir(root);
    if cfg!(target_os = "macos") {
        let arch = if cfg!(target_arch = "x86_64") {
            "x86_64"
        } else {
            "arm64"
        };
        compiler.args(["-arch", arch]);
    }
    fs::write(
        root.join("adapter.c"),
        "#include <stdint.h>\nuint32_t mizume_arg_signed(void) { return 42; }\n",
    )
    .unwrap();
    let object = compiler
        .args(["-c", "-fPIC", "adapter.c", "-o", "adapter.o"])
        .output()
        .unwrap();
    assert!(object.status.success(), "{object:?}");
    let archive = Command::new("ar")
        .current_dir(root)
        .args(["rcs", "adapter.a", "adapter.o"])
        .output()
        .unwrap();
    assert!(archive.status.success(), "{archive:?}");
    let archive = root.join("adapter.a");
    let mut contents = fs::read(&archive).unwrap();
    let digest = sha256(&contents);
    let pinned = root.join(format!("{digest}.a"));
    fs::rename(archive, &pinned).unwrap();

    let process = &mut Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env("MIZUME_NATIVE_ARCHIVES", root.canonicalize().unwrap());
    let graph = root.join("library.spg.json");
    let mut session = Session::start(process, &["mcp"], &graph);
    initialize(&mut session, "2025-11-25");
    let (filename, target, other) = if cfg!(target_os = "linux") {
        let target = if cfg!(target_arch = "x86_64") {
            "x86_64-unknown-linux-gnu"
        } else {
            "aarch64-unknown-linux-gnu"
        };
        ("libanswer.so.1", target, "aarch64-apple-darwin")
    } else {
        let target = if cfg!(target_arch = "x86_64") {
            "x86_64-apple-darwin"
        } else {
            "aarch64-apple-darwin"
        };
        ("libanswer.1.dylib", target, "aarch64-unknown-linux-gnu")
    };
    let mut edits = [
        insert(json!({"kind":"c_import","symbol":"mizume_arg_signed",
                      "signature":{"params":[],"returns":"u32"},"archive":{"dependency":8}})),
        insert(json!({"kind":"unsafe_c_call","import":1,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"answer","params":[],"body":3,"returns":"i32","result":2}),
        ),
        insert(json!({"kind":"module","name":"api","functions":[4],"exports":[4]})),
        insert(json!({"kind":"c_export","symbol":"answer","function":4,
                      "signature":{"params":[],"returns":"u32"}})),
        insert(
            json!({"kind":"requirement","statement":"Public answer","targets":[6],
                      "inputs":[],"expected_result":42}),
        ),
        insert(json!({"kind":"native_archive","name":"Adapter","targets":{}})),
    ];
    let mut invalid = edits[7].clone();
    invalid["node"]["sha256"] = json!(digest);
    for node in [&edits[7], &invalid] {
        let (failed, result) = tool(&mut session, "apply", json!({"revision":0,"edits":[node]}));
        assert!(
            failed && diagnostic(&result, "invalid_native_archive_targets"),
            "{result}"
        );
    }

    let before = fs::read(&graph).ok();
    edits[7]["node"]["targets"] = json!({(other):digest});
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":filename,"artifact":"dylib","edits":edits}),
    );
    assert!(
        failed && diagnostic(&result, "native_archive_target_unavailable"),
        "{result}"
    );
    assert_eq!(fs::read(&graph).ok(), before);
    assert!(!root.join(filename).exists());

    edits[7]["node"]["targets"][target] = json!(digest);
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":filename,"artifact":"dylib","edits":edits}),
    );
    assert!(!failed, "{result}");
    assert_eq!(result["artifact"]["status"], "published");
    let (failed, result) = tool(
        &mut session,
        "build",
        json!({"artifact":"static_archive","output":"librequires_pin.a"}),
    );
    assert!(
        failed && diagnostic(&result, "static_archive_requires_self_contained_library"),
        "{result}"
    );
    assert!(!root.join("librequires_pin.a").exists());

    let (failed, result) = tool(
        &mut session,
        "build",
        json!({"artifact":"c_header","output":"answer.h"}),
    );
    assert!(!failed, "{result}");
    fs::write(
        root.join("client.c"),
        "#include \"answer.h\"\nint main(void) { return answer() != 42; }\n",
    )
    .unwrap();
    let mut link = Command::new("clang");
    link.current_dir(root);
    let rpath = if cfg!(target_os = "linux") {
        "-Wl,-rpath,$ORIGIN"
    } else {
        let arch = if cfg!(target_arch = "x86_64") {
            "x86_64"
        } else {
            "arm64"
        };
        link.args(["-arch", arch]);
        "-Wl,-rpath,@loader_path"
    };
    let client = link
        .args(["-std=c17", "client.c", filename, rpath, "-o", "client"])
        .output()
        .unwrap();
    assert!(client.status.success(), "{client:?}");
    assert!(
        Command::new(root.join("client"))
            .status()
            .unwrap()
            .success()
    );

    let mut symbols = Command::new("nm");
    if cfg!(target_os = "linux") {
        symbols.args(["-Dgj", "--defined-only"]);
    } else {
        symbols.args(["-gjU"]);
    }
    let symbols = symbols.arg(root.join(filename)).output().unwrap();
    let public = if cfg!(target_os = "linux") {
        "answer"
    } else {
        "_answer"
    };
    assert!(symbols.status.success(), "{symbols:?}");
    assert_eq!(std::str::from_utf8(&symbols.stdout).unwrap().trim(), public);

    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":1,"output":"answer-cli","edits":[
            insert(json!({"kind":"parameter","name":"unused","ty":"i64"})),
            insert(json!({"kind":"call","function":4,"args":[]})),
            insert(json!({"kind":"block","statements":[]})),
            insert(json!({"kind":"function","name":"main","params":[9],"body":11,
                "result":10,"returns":"i32"})),
            {"op":"set_entry","entry":12},
            insert(json!({"kind":"requirement","statement":"CLI uses the pinned C adapter",
                "targets":[12],"argv":["-5"],"exit_code":42}))
        ]}),
    );
    assert!(!failed, "{result}");
    let run = Command::new(root.join("answer-cli"))
        .arg("-5")
        .output()
        .unwrap();
    assert_eq!(run.status.code(), Some(42), "{run:?}");

    contents.push(0);
    fs::write(pinned, contents).unwrap();
    fs::remove_file(root.join(filename)).unwrap();
    let (failed, result) = tool(
        &mut session,
        "build",
        json!({"artifact":"dylib","output":filename}),
    );
    assert!(
        failed && diagnostic(&result, "native_archive_digest_mismatch"),
        "{result}"
    );
    assert!(!root.join(filename).exists());
    session.close();
}

#[test]
fn directory_file_scope_reads_a_sparse_range_with_one_shared_budget() {
    use std::io::{Seek, SeekFrom, Write};

    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root_dir = temp.path().join("inputs");
    fs::create_dir(&root_dir).unwrap();
    let file_name = root_dir.join("leaf");
    let offset = (1u64 << 32) + 17;
    let mut file = fs::File::create(&file_name).unwrap();
    file.seek(SeekFrom::Start(offset)).unwrap();
    file.write_all(b"OK").unwrap();
    drop(file);

    let graph = temp.path().join("ranges.spg.json");
    let binary = temp.path().join("reader");
    let mut session = Session::open(&graph);
    session.ok(json!({"op":"begin","revision":0}));
    let root = session.insert(json!({"kind":"parameter","name":"root","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":root}));
    let allow_end = session.insert(json!({"kind":"parameter","name":"allow_end","ty":"bool"}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let status = session.insert(json!({"kind":"let","name":"status","ty":"i32","value":zero}));
    let unavailable_code = session.insert(json!({"kind":"i32","value":74}));
    let unavailable =
        session.insert(json!({"kind":"set","binding":status,"value":unavailable_code}));
    let unavailable = session.insert(json!({"kind":"block","statements":[unavailable]}));
    let output = session.insert(json!({"kind":"byte_buffer","name":"output"}));
    let directory_body = empty_block(&mut session);
    let directory = session.insert(json!({
        "kind":"with_directory_input","path":path,"body":directory_body,"on_unavailable":unavailable
    }));
    let extent = session.insert(json!({"kind":"parameter","name":"extent","ty":"size"}));
    let name = session.insert(json!({"kind":"byte_view_literal","bytes":b"leaf"}));
    let length = session.insert(json!({"kind":"size","value":offset+2}));
    let start = session.insert(json!({"kind":"size","value":offset}));
    let count = session.insert(json!({"kind":"size","value":2}));
    let file_body = empty_block(&mut session);
    let source = json!({"directory":directory,"name":name,"length":length,"status":status});
    let open = session.insert(json!({
        "kind":"with_file_input","path":null,"relative":source,"extent":extent,"body":file_body
    }));
    let window = session.insert(json!({
        "kind":"byte_buffer","name":"window","range":{"input":open,"offset":start,"length":count}
    }));
    let view = session.insert(json!({"kind":"buffer_view","buffer":window}));
    let append = session.insert(json!({"kind":"append_view","buffer":output,"view":view}));
    for (block, statements) in [
        (directory_body.clone(), json!([open])),
        (file_body.clone(), json!([window, append])),
    ] {
        session
            .ok(json!({"op":"replace","id":block,"node":{"kind":"block","statements":statements}}));
    }
    let result = session.insert(json!({"kind":"read","binding":status}));
    let tested_status = session.insert(json!({"kind":"read","binding":status}));
    let success_code = session.insert(json!({"kind":"i32","value":0}));
    let condition = session
        .insert(json!({"kind":"binary","op":"equal","left":tested_status,"right":success_code}));
    let write = session.insert(json!({"kind":"write_stream","buffer":output,"stream":"stdout"}));
    let success = session.insert(json!({"kind":"block","statements":[write]}));
    let failed = empty_block(&mut session);
    let publish = session.insert(
        json!({"kind":"if","condition":condition,"then_block":success,"else_block":failed}),
    );
    let body =
        session.insert(json!({"kind":"block","statements":[status,output,directory,publish]}));
    let main = session.insert(json!({
        "kind":"function","name":"verify_range","params":[root,allow_end],"body":body,"returns":"i32","result":result
    }));
    session.ok(json!({"op":"set_entry","entry":main}));
    let requirement = |budget, shared| {
        json!({
            "kind":"requirement","statement":"Read without leaving the approved root",
            "targets":[main],"retained":true,
            "allowed_file_effects":[{"effect":"read_relative","parameter":root}],
            "file_read_limits":[
                {"parameter":root,"max_bytes":budget,"scope":"per_invocation"},
                {"max_bytes":shared,"scope":"per_invocation"}
            ]
        })
    };
    let limit = session.insert(requirement(3, 8));
    session.ok(json!({"op":"commit"}));
    session.close();
    let mut saved: serde_json::Value = serde_json::from_slice(&fs::read(&graph).unwrap()).unwrap();
    let open_key = open.as_u64().unwrap().to_string();
    saved["nodes"][open_key]["path"] = serde_json::Value::Null;
    fs::write(&graph, serde_json::to_vec(&saved).unwrap()).unwrap();
    let mut session = Session::open(&graph);
    session.ok(json!({"op":"compile","output":binary}));

    let run = |program: &std::path::Path, allowed_end, expected_code, expected_output: &[u8]| {
        let result = Command::new(program)
            .arg(&root_dir)
            .arg(allowed_end)
            .output()
            .unwrap();
        assert_eq!(result.status.code(), Some(expected_code), "{result:?}");
        assert_eq!(result.stdout, expected_output);
    };
    run(&binary, "true", 0, b"OK");
    fs::rename(&file_name, root_dir.join("saved")).unwrap();
    run(&binary, "true", 65, b"");
    fs::rename(root_dir.join("saved"), &file_name).unwrap();
    let different_extent = fs::OpenOptions::new().write(true).open(&file_name).unwrap();
    different_extent.set_len(offset + 3).unwrap();
    run(&binary, "true", 65, b"");
    different_extent.set_len(offset + 2).unwrap();
    drop(different_extent);

    session.ok(json!({"op":"begin","revision":1}));
    let allowed = session.insert(json!({"kind":"read","binding":allow_end}));
    let enough = session.insert(json!({"kind":"size","value":3}));
    let too_little = session.insert(json!({"kind":"size","value":2}));
    let scope_limit = session.insert(json!({
        "kind":"if_value","condition":allowed,"when_true":enough,"when_false":too_little,"returns":"size"
    }));
    session.ok(json!({"op":"replace","id":directory,"node":{
        "kind":"with_directory_input","path":path,"max_read_bytes":scope_limit,
        "body":directory_body,"on_unavailable":unavailable
    }}));
    session.ok(json!({"op":"commit"}));
    let scoped = temp.path().join("scoped");
    session.ok(json!({"op":"compile","output":scoped}));
    run(&scoped, "false", 65, b"");
    run(&scoped, "true", 0, b"OK");

    for (revision, root, shared) in [(2, 2, 8), (3, 8, 2)] {
        session.ok(json!({"op":"begin","revision":revision}));
        session.ok(json!({"op":"set_requirement_retained","id":limit,"retained":false}));
        session.ok(json!({"op":"replace","id":limit,"node":requirement(root, shared)}));
        session.ok(json!({"op":"commit"}));
        let short = temp.path().join(format!("short-{revision}"));
        session.ok(json!({"op":"compile","output":short}));
        run(&short, "true", 65, b"");
    }

    session.ok(json!({"op":"begin","revision":4}));
    let extra_path = session.insert(json!({"kind":"read","binding":root}));
    session.ok(json!({"op":"replace","id":open,"node":{
        "kind":"with_file_input","path":extra_path,"relative":source,"extent":extent,"body":file_body
    }}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "conflicting_file_inputs"
    ));
    session.ok(json!({"op":"replace","id":open,"node":{
        "kind":"with_file_input","path":null,"extent":extent,"body":file_body
    }}));
    for id in [extra_path, name, length] {
        session.ok(json!({"op":"remove","id":id}));
    }
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "conflicting_file_inputs"
    ));
    session.close();
}

#[test]
fn late_line_selection_discards_written_bytes_without_refunding_the_output_budget() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("selection.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":source}));
    let sink = session.insert(json!({"kind":"read","binding":destination}));
    let row = session.insert(json!({"kind":"parameter","name":"row","ty":"byte_view"}));
    let state = session.insert(json!({"kind":"parameter","name":"state","ty":"bool"}));
    let initial = session.insert(json!({"kind":"bool","value":false}));
    let update = session.insert(json!({"kind":"read","binding":state}));
    let data = session.insert(json!({"kind":"read","binding":row}));
    let start = session.insert(json!({"kind":"size","value":0}));
    let octet = session.insert(json!({"kind":"view_byte","view":data,"index":start}));
    let marker = session.insert(json!({"kind":"i32","value":33}));
    let observed =
        session.insert(json!({"kind":"binary","op":"equal","left":octet,"right":marker}));
    let preferred = session.insert(json!({"kind":"bool","value":true}));
    let fallback = session.insert(json!({"kind":"bool","value":true}));
    let mut fold = json!({
        "kind":"fold_file","path":path,"initial":initial,"state":state,"update":update,
        "line":{"binding":row,"max_bytes":32768},"max_buffer_bytes":4096,
        "output":{"path":sink,"max_bytes":32768,"keep_line":preferred,
                  "line_fallback":{"prefix_lines":1,"disabled_by":observed,"keep":fallback}}
    });
    let operation = session.insert(fold.clone());
    let discard = session.insert(json!({"kind":"discard","value":operation}));
    let body = session.insert(json!({"kind":"block","statements":[discard]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let main = session.insert(
        json!({"kind":"function","name":"entry","params":[source,destination],
        "returns":"i32","body":body,"result":success}),
    );
    let cli = session.insert(
        json!({"kind":"command_line","entry":main,"positionals":[source,destination],
        "help":"Usage: selection SOURCE DESTINATION\n"}),
    );
    session.ok(json!({"op":"set_entry","entry":main}));
    session.ok(json!({"op":"commit"}));

    let input = temp.path().join("input");
    let output = temp.path().join("output");
    let mut data = b"header\n".to_vec();
    data.extend(std::iter::repeat_n(b'x', 20480));
    data.extend_from_slice(b"\n!\n");
    fs::write(&input, data).unwrap();
    let run = |binary: &std::path::Path| {
        Command::new(binary)
            .args([&input, &output])
            .output()
            .unwrap()
            .status
            .code()
    };
    let allowed = temp.path().join("allowed");
    session.ok(json!({"op":"compile","output":allowed}));
    assert_eq!(run(&allowed), Some(0));
    assert_eq!(fs::read(&output).unwrap(), b"header\n!\n");

    // Enough space for the final file, with insufficient space for speculative work.
    session.ok(json!({"op":"begin","revision":1}));
    fold["output"]["max_bytes"] = json!(4096);
    session.ok(json!({"op":"replace","id":operation,"node":fold}));
    session.ok(json!({"op":"commit"}));
    let bounded = temp.path().join("bounded");
    session.ok(json!({"op":"compile","output":bounded}));
    fs::write(&output, b"previous").unwrap();
    assert_eq!(run(&bounded), Some(65));
    assert_eq!(fs::read(&output).unwrap(), b"previous");
    assert!(fs::read_dir(temp.path()).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".mizume-output.")
    }));

    session.ok(json!({"op":"begin","revision":2}));
    fold["output"].as_object_mut().unwrap().remove("path");
    fold["output"]["candidate"] = json!(true);
    session.ok(json!({"op":"replace","id":operation,"node":fold}));
    session.ok(json!({"op":"remove","id":sink}));
    session.ok(
        json!({"op":"replace","id":main,"node":{"kind":"function","name":"entry",
        "params":[source],"returns":"i32","body":body,"result":success}}),
    );
    session.ok(
        json!({"op":"replace","id":cli,"node":{"kind":"command_line","entry":main,
        "output":destination,"help":"Usage: selection SOURCE DESTINATION\n"}}),
    );
    session.insert(json!({"kind":"requirement","targets":[main],"retained":true,
        "statement":"Publish only the completed selection",
        "publish_output_on_success":{"destination":destination,"protect_completed_input_reads":true}}));
    session.ok(json!({"op":"commit"}));
    let candidate = temp.path().join("candidate");
    session.ok(json!({"op":"compile","output":candidate}));
    assert_eq!(run(&candidate), Some(65));
    assert_eq!(fs::read(&output).unwrap(), b"previous");

    session.ok(json!({"op":"begin","revision":3}));
    fold["output"]["max_bytes"] = json!(32768);
    session.ok(json!({"op":"replace","id":operation,"node":fold}));
    session.ok(json!({"op":"commit"}));
    let completed = temp.path().join("completed");
    session.ok(json!({"op":"compile","output":completed}));
    assert_eq!(run(&completed), Some(0));
    assert_eq!(fs::read(&output).unwrap(), b"header\n!\n");
    session.close();
}

#[test]
fn a_publication_verifier_reads_the_closed_candidate_and_remains_required() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let graph = temp.path().join("publication.spg.json");
    let mut session = Session::open_as("mcp", &graph);
    initialize(&mut session, "2025-11-25");
    let mut rule = json!({
        "kind":"requirement","statement":"Inspect the final file before replacing the output",
        "retained":true,"targets":[15],
        "file_read_limits":[{"parameter":1,"max_bytes":8}],
        "publish_output_on_success":{"destination":1,"verify_candidate":{"function":23}}
    });
    let mut edits: Vec<_> = [
        json!({"kind":"parameter","name":"output","ty":"path"}),
        json!({"kind":"parameter","name":"save","ty":"bool"}),
        json!({"kind":"parameter","name":"nonempty","ty":"bool"}),
        json!({"kind":"byte_buffer","name":"output_bytes"}),
        json!({"kind":"append_text","buffer":4,"text":"x"}),
        json!({"kind":"block","statements":[5]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"read","binding":3}),
        json!({"kind":"if","condition":8,"then_block":6,"else_block":7}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"save_bytes","buffer":4,"path":10,"regular_destination":true}),
        json!({"kind":"read","binding":2}),
        json!({"kind":"if","condition":12,
               "then_block":26,"else_block":27}),
        json!({"kind":"block","statements":[4,9,13]}),
        json!({"kind":"function","name":"produce","params":[1,2,3],"body":14,"result":28,"returns":"i32"}),
        json!({"kind":"parameter","name":"candidate","ty":"path"}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"byte_buffer","name":"candidate_bytes","source":17}),
        json!({"kind":"byte_len","buffer":18}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"binary","op":"equal","left":19,"right":20}),
        json!({"kind":"block","statements":[18]}),
        json!({"kind":"function","name":"accept_empty","params":[16],"body":22,"result":21,"returns":"bool"}),
        rule.clone(),
        json!({"kind":"requirement","statement":"Accept real empty files","retained":true,
               "targets":[15],"argv":["out","true","false"],"exit_code":0,
               "files":{"setup":{"out":"prior"},"expect":{"out":""}}}),
        json!({"kind":"block","statements":[11]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"requirement","statement":"Read only the candidate","retained":true,
               "targets":[23],"allowed_file_effects":[{"effect":"read","parameter":16}]}),
    ].into_iter().map(insert).collect();
    edits.push(json!({"op":"set_entry","entry":15}));
    edits.push(json!({"op":"enforce_file_policy","requirement":29}));
    let (error, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits,"verify":true}),
    );
    assert!(!error, "{report}");
    assert_eq!(report["refactorings"][0]["routed_file_operations"], 1);
    fs::copy(&graph, temp.path().join("base.spg.json")).unwrap();
    git(temp.path(), &["init", "--quiet"]);
    let checkpoint = |message: &str| {
        git(temp.path(), &["add", "--", "publication.spg.json"]);
        git(temp.path(), &["commit", "--quiet", "-m", message]);
        git(temp.path(), &["rev-parse", "HEAD"])
    };
    let baseline = checkpoint("Store the baseline verifier");
    let binary = temp.path().join("candidate");
    let (error, report) = tool(
        &mut session,
        "deliver",
        json!({"revision":1,"output":"candidate","edits":[]}),
    );
    assert!(!error, "{report}");

    let output = temp.path().join("out");
    for (save, nonempty, prior, status, preserved) in [
        ("true", "false", "unapproved", 0, ""),
        ("true", "true", "", 65, ""),
        ("false", "false", "old", 65, "old"),
    ] {
        fs::write(&output, prior).unwrap();
        let result = Command::new(&binary)
            .current_dir(temp.path())
            .args(["out", save, nonempty])
            .output()
            .unwrap();
        assert_eq!(result.status.code(), Some(status), "{result:?}");
        assert_eq!(fs::read_to_string(&output).unwrap(), preserved);
        if save == "false" {
            assert_eq!(result.stderr, b"{\"error\":\"output_candidate_missing\"}\n");
        }
    }
    let directory = temp.path().join("directory");
    fs::create_dir(&directory).unwrap();
    for (fill, expected) in [
        ("true", ""),
        ("false", "{\"error\":\"output_not_regular\"}\n"),
    ] {
        let result = Command::new(&binary)
            .current_dir(temp.path())
            .args(["directory", "true", fill])
            .output()
            .unwrap();
        assert_eq!(result.status.code(), Some(65), "{result:?}");
        assert_eq!(result.stderr, expected.as_bytes());
        assert!(directory.is_dir());
    }

    let changes = [
        json!({"op":"replace","id":20,"node":{"kind":"i32","value":1}}),
        json!({"op":"replace","id":21,"node":{"kind":"binary","op":"less_than","left":19,"right":20}}),
    ];
    let (error, report) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":changes,"verify":true}),
    );
    assert!(!error, "{report}");
    let (error, evidence) = tool(
        &mut session,
        "review",
        json!({"base":"base.spg.json","section":"impact_path","target":25}),
    );
    assert!(!error, "{evidence}");
    assert_eq!(
        evidence["items"][0]["after"]["relation"], "executable_output_policy",
        "{evidence}"
    );

    let approved = checkpoint("Approve the revised empty-file verifier");
    let (error, reviewed) = tool(
        &mut session,
        "review",
        json!({"base":"base.spg.json","section":"preservation"}),
    );
    assert!(!error, "{reviewed}");
    assert_eq!(
        reviewed["preservation"]["baseline_comparison"]["passes_in_both"],
        1
    );
    assert_eq!(reviewed["preservation"]["status"], "needs_review");
    let release = json!({"revision":2,"edits":[],"output":"changed","preserve_from":baseline});
    let (error, blocked) = tool(&mut session, "deliver", release.clone());
    assert!(
        error && diagnostic(&blocked, "release_preservation_needs_review"),
        "{blocked}"
    );
    let refusal = &blocked["diagnostics"][0]["release_preservation"];
    assert_eq!(refusal["stage"], "plan");
    assert_eq!(
        refusal["checks"]["output_verifier_revision"]["approved"],
        false
    );
    assert!(!temp.path().join("changed").exists());

    let mut release = release;
    release["plan_from"] = json!(baseline);
    release["revise_requirements"] = json!([24]);
    let (error, stale) = tool(&mut session, "deliver", release.clone());
    assert!(
        error && diagnostic(&stale, "unapproved_output_verifier"),
        "{stale}"
    );
    assert!(!temp.path().join("changed").exists());
    release["plan_from"] = json!(approved);
    let (error, result) = tool(&mut session, "deliver", release);
    assert!(!error, "{result}");
    let checks = &result["preservation"]["checks"];
    assert_eq!(checks["output_verifier_revision"]["approved"], true);
    assert_eq!(checks["old_rules"]["passed"], 1);

    let policy = temp.path().join("policy.json");
    fs::write(
        &policy,
        json!({"format":1,"artifact":"executable",
        "preserve_from":baseline,"plan_from":approved,"revise_requirements":[24]})
        .to_string(),
    )
    .unwrap();
    let mut compiler = Command::new(env!("CARGO_BIN_EXE_mizume"));
    compiler.env("MIZUME_RELEASE_POLICY", policy);
    let mut selector = Session::start(&mut compiler, &["mcp"], &graph);
    initialize(&mut selector, "2025-11-25");
    let (error, selected) = tool(
        &mut selector,
        "deliver",
        json!({"revision":2,"edits":[],"output":"selected",
        "selection":{"candidates":[
            {"name":"unapproved","edits":[{"op":"replace","id":23,"node":{
                "kind":"function","name":"other_validator","params":[16],"body":22,"result":21,"returns":"bool"
            }}]},
            {"name":"approved","edits":[]}
        ]}}),
    );
    assert!(!error, "{selected}");
    assert_eq!(
        selected["release_selection"]["selected"], "approved",
        "{selected}"
    );
    assert_eq!(
        selected["release_selection"]["candidates"][0]["diagnostics"][0]["code"],
        "unapproved_output_verifier",
        "{selected}"
    );
    selector.close();

    let mut widened = rule.clone();
    widened["file_read_limits"][0]["max_bytes"] = json!(16);
    let (error, revised) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"set_requirement_retained","id":24,"retained":false},
            {"op":"replace","id":24,"node":widened}
        ]}),
    );
    assert!(!error, "{revised}");
    let plan_with_wider_budget = checkpoint("Record the verifier with a wider budget");
    let (error, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":3,"edits":[],
        "output":"widened","preserve_from":baseline,"plan_from":plan_with_wider_budget,"revise_requirements":[24]}),
    );
    assert!(
        error && diagnostic(&result, "release_preservation_failed"),
        "{result}"
    );
    let evidence = &result["diagnostics"][0]["release_preservation"];
    assert_eq!(evidence["checks"]["old_rules"]["failed"], 1);
    assert!(!temp.path().join("widened").exists());

    rule["publish_output_on_success"]
        .as_object_mut()
        .unwrap()
        .remove("verify_candidate");
    rule["publish_output_on_success"]["regular_destination"] = json!(true);
    let (error, report) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":[
            {"op":"set_requirement_retained","id":24,"retained":false},
            {"op":"replace","id":24,"node":rule}
        ]}),
    );
    assert!(!error, "{report}");
    let (error, evidence) = tool(
        &mut session,
        "review",
        json!({"base":"base.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{evidence}");
    assert!(
        evidence["items"].as_array().unwrap().iter().any(|row| {
            row["id"] == 24 && row["diagnostics"][0]["code"] == "output_verification_changed"
        }),
        "{evidence}"
    );
    session.close();
}

#[test]
fn signed_64_bit_values_keep_their_precision_in_native_execution_and_examples() {
    let _native = native_process_guard();
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("project.spg.json");
    let component = json!({"format":1,"entry":20,"nodes":{
        "1":{"kind":"module","name":"ledger","functions":[2],"exports":[2]},
        "2":{"kind":"function","name":"adjust","params":[3,4],"body":5,"result":6,"returns":"i64"},
        "3":{"kind":"parameter","name":"balance","ty":"i64"},
        "4":{"kind":"parameter","name":"delta","ty":"i64"},
        "5":{"kind":"block","statements":[]},
        "6":{"kind":"binary","op":"i64_add","left":7,"right":8},
        "7":{"kind":"read","binding":3},
        "8":{"kind":"read","binding":4},
        "9":{"kind":"requirement","targets":[2],"retained":true,"statement":"Full signed width is preserved",
            "inputs":[{"i64":"9223372036854775807"},{"i64":1}],"expected_result":{"i64":"-9223372036854775808"}},
        "10":{"kind":"record_type","name":"balance_report","fields":[11]},
        "11":{"kind":"record_field","name":"balance","ty":"i64"},
        "20":{"kind":"function","name":"entry","params":[21,22],"body":23,"result":24,"returns":"i32"},
        "21":{"kind":"parameter","name":"balance","ty":"i64"},
        "22":{"kind":"parameter","name":"delta","ty":"i64"},
        "23":{"kind":"block","statements":[25,31,32]},
        "24":{"kind":"i32","value":0},
        "25":{"kind":"byte_buffer","name":"report"},
        "26":{"kind":"record_value","record":10,"fields":[{"field":11,"value":27}]},
        "27":{"kind":"call","function":2,"args":[28,29]},
        "28":{"kind":"read","binding":21},
        "29":{"kind":"read","binding":22},
        "31":{"kind":"append_json_line","buffer":25,"record":26},
        "32":{"kind":"write_stream","buffer":25,"stream":"stdout"},
        "33":{"kind":"requirement","targets":[20],"retained":true,"statement":"Report a signed adjustment",
            "argv":["-9223372036854775808","9223372036854775807"],"exit_code":0,"streams":{"stdout":{"json":{"balance":-1}}}}
    }});
    std::fs::write(
        root.path().join("ledger.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let published = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(&path)
        .args([
            "deliver",
            &json!({"revision":0,"output":"ledger","edits":[
                {"op":"assemble_component","component":"ledger.component.json"}
            ]})
            .to_string(),
        ])
        .output()
        .unwrap();
    assert!(
        published.status.success(),
        "{}",
        String::from_utf8_lossy(&published.stdout)
    );
    let receipt: Value = serde_json::from_slice(&published.stdout).unwrap();
    assert_eq!(
        receipt["verified_requirements"].as_array().unwrap().len(),
        2
    );
    let binary = root.path().join("ledger");
    for (balance, delta) in [
        (i64::MIN, i64::MAX),
        (i64::MAX, 1),
        (9_007_199_254_740_993, -2),
        (-9_007_199_254_740_993, -1),
    ] {
        let run = Command::new(&binary)
            .args([balance.to_string(), delta.to_string()])
            .output()
            .unwrap();
        assert!(run.status.success(), "{run:?}");
        let result: Value = serde_json::from_slice(&run.stdout).unwrap();
        assert_eq!(result["balance"], balance.wrapping_add(delta));
    }
    for invalid in ["9223372036854775808", "-9223372036854775809", "1s", "-", ""] {
        let run = Command::new(&binary).args([invalid, "0"]).output().unwrap();
        assert_eq!(run.status.code(), Some(64), "{run:?}");
        assert!(run.stdout.is_empty());
    }
}

#[test]
fn constructed_dispatch_returns_the_selected_branch_without_a_scalar_default() {
    let _native = native_process_guard();
    for (ty, values) in [
        (
            "i64",
            [json!("-9223372036854775808"), json!("9223372036854775807")],
        ),
        (
            "f64",
            [json!({"bits":"9223372036854775808"}), json!({"bits":0})],
        ),
    ] {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("dispatch.spg.json");
        let mut session = Session::open_as("mcp", &path);
        initialize(&mut session, "2025-11-25");
        let expected = values.each_ref().map(|value| json!({(ty):value}));
        let edits = [
            json!({"kind":"parameter","name":"choose_second","ty":"bool"}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"hole","ty":ty}),
            json!({"kind":"function","name":"select","params":[1],"body":2,"result":3,"returns":ty}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":ty,"value":values[0]}),
            json!({"kind":"function","name":"first","params":[],"body":5,"result":6,"returns":ty}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":ty,"value":values[1]}),
            json!({"kind":"function","name":"second","params":[],"body":8,"result":9,"returns":ty}),
            json!({"kind":"module","name":"branches","functions":[7,10],"exports":[7,10]}),
            json!({"kind":"module","name":"selection","functions":[4],"exports":[4]}),
            json!({"kind":"requirement","statement":"Select first when false","targets":[4],
                "retained":true,"inputs":[false],"expected_result":expected[0]}),
            json!({"kind":"requirement","statement":"Select second when true","targets":[4],
                "retained":true,"inputs":[true],"expected_result":expected[1]}),
        ].map(insert);
        let (failed, initial) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
        assert!(!failed, "{initial}");
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[
                {"op":"complete_dispatch","function":4,"library":11,"flag":1,
                    "retain_delegation":"Return the selected branch's value"}
            ]}),
        );
        assert!(!failed, "{result}");
        assert_eq!(result["completed_dispatch"]["when_false"], 7);
        assert_eq!(result["completed_dispatch"]["when_true"], 10);
        let graph: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(graph["nodes"]["2"]["statements"], json!([]));
        assert_eq!(graph["nodes"]["3"]["kind"], "if_value");
        session.close();
    }
}

#[test]
fn numeric_library_examples_hold_for_the_canonical_snapshot() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("numeric.spg.json");
    fs::write(&snapshot, include_bytes!("../../stdlib/numeric.spg.json")).unwrap();
    let result = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(snapshot)
        .args(["verify", "{}"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let report: Value = serde_json::from_slice(&result.stdout).unwrap();
    let cases = report["function_checks"].as_array().unwrap();
    assert!(!cases.is_empty());
    assert!(cases.iter().all(|case| case["passed"] == true), "{report}");
}

#[test]
fn independently_accumulated_signed_totals_keep_exact_cancellation() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = include_bytes!("../../stdlib/numeric.spg.json");
    fs::write(temp.path().join("numeric.spg.json"), snapshot).unwrap();
    let mut component = json!({"format":1,"nodes":{
        "39":{"kind":"module","name":"check","functions":[15,33],"exports":[15,33]},
        "1":{"kind":"parameter","name":"first","ty":"i64"},
        "2":{"kind":"parameter","name":"second","ty":"i64"},
        "3":{"kind":"parameter","name":"last","ty":"i64"},
        "4":{"kind":"read","binding":1},
        "5":{"kind":"read","binding":2},
        "6":{"kind":"read","binding":3},
        "7":{"kind":"call","function":100,"args":[]},
        "8":{"kind":"call","function":101,"args":[7,4]},
        "9":{"kind":"call","function":101,"args":[8,5]},
        "10":{"kind":"call","function":100,"args":[]},
        "11":{"kind":"call","function":101,"args":[10,6]},
        "12":{"kind":"call","function":102,"args":[9,11]},
        "13":{"kind":"call","function":103,"args":[12]},
        "14":{"kind":"block","statements":[]},
        "15":{"kind":"function","name":"combine","params":[1,2,3],"body":14,"result":13,"returns":{"sum":105}}
    },"dependencies":[{"module":"signed_total","source":{
        "snapshot":"numeric.spg.json","sha256":sha256(snapshot)
    },"bindings":{
        "100":{"kind":"function","name":"empty"},
        "101":{"kind":"function","name":"add"},
        "102":{"kind":"function","name":"merge"},
        "103":{"kind":"function","name":"finish"},
        "104":{"kind":"return_record","function":"empty"},
        "105":{"kind":"return_sum","function":"finish"},
        "106":{"kind":"return_variant","function":"finish","name":"represented"},
        "107":{"kind":"return_variant","function":"finish","name":"out_of_range"},
        "108":{"kind":"return_variant","function":"finish","name":"too_many_inputs"}
    }}]});
    // Each iteration replaces the count with twice its value plus one.
    let mut count_nodes = json!({
        "16":{"kind":"parameter","name":"doublings","ty":"size"},
        "17":{"kind":"call","function":100,"args":[]},
        "20":{"kind":"let","name":"total","ty":{"record":104},"value":17},
        "21":{"kind":"read","binding":20},
        "22":{"kind":"read","binding":20},
        "23":{"kind":"call","function":102,"args":[21,22]},
        "18":{"kind":"i64","value":0},
        "19":{"kind":"call","function":101,"args":[23,18]},
        "24":{"kind":"set","binding":20,"value":19},
        "25":{"kind":"block","statements":[24]},
        "26":{"kind":"parameter","name":"step","ty":"size"},
        "27":{"kind":"size","value":0},
        "28":{"kind":"read","binding":16},
        "29":{"kind":"for_range","index":26,"start":27,"end":28,"body":25},
        "30":{"kind":"block","statements":[20,29]},
        "31":{"kind":"read","binding":20},
        "32":{"kind":"call","function":103,"args":[31]},
        "33":{"kind":"function","name":"check_count","params":[16],"body":30,"result":32,"returns":{"sum":105}}
    });
    component["nodes"]
        .as_object_mut()
        .unwrap()
        .append(count_nodes.as_object_mut().unwrap());
    let max = json!({"i64":i64::MAX.to_string()});
    let min = json!({"i64":i64::MIN.to_string()});
    let cases = [
        (
            15,
            json!([max,{"i64":1},{"i64":-1}]),
            json!({"sum":105,"variant":106,"payload":max}),
        ),
        (
            15,
            json!([min,{"i64":-1},{"i64":1}]),
            json!({"sum":105,"variant":106,"payload":min}),
        ),
        (
            15,
            json!([max, max, min]),
            json!({"sum":105,"variant":106,"payload":{"i64":(i64::MAX-1).to_string()}}),
        ),
        (
            15,
            json!([max,{"i64":1},{"i64":0}]),
            json!({"sum":105,"variant":107}),
        ),
        (
            15,
            json!([min,{"i64":-1},{"i64":0}]),
            json!({"sum":105,"variant":107}),
        ),
        (
            33,
            json!([{"size":64}]),
            json!({"sum":105,"variant":106,"payload":{"i64":0}}),
        ),
        (33, json!([{"size":65}]), json!({"sum":105,"variant":108})),
    ];
    for (offset, (target, inputs, expected_result)) in cases.iter().enumerate() {
        component["nodes"][(40 + offset).to_string()] = json!({
            "kind":"requirement","retained":true,"targets":[target],
            "statement":"Observe the exact final sum and the admitted input count",
            "inputs":inputs,"expected_result":expected_result
        });
    }
    fs::write(
        temp.path().join("checks.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":[
            {"op":"assemble_component","component":"checks.component.json"}
        ]}),
    );
    assert!(!failed, "{report}");
    assert_eq!(
        report["verified_requirements"].as_array().unwrap().len(),
        cases.len()
    );
    session.close();
}

#[test]
fn a_c_header_round_trips_signed_64_bit_values_on_the_native_target() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let header = "#include <stdint.h>\ntypedef int64_t amount_t;\ntypedef struct { int member; } mizume_abi_probe_scalar_0;\n#ifdef __cplusplus\nextern \"C\" {\n#endif\namount_t read_amount(const volatile amount_t);\namount_t roundtrip_amount(amount_t);\n#ifdef __cplusplus\n}\n#endif\n";
    fs::write(root.join("external.h"), header).unwrap();
    fs::write(
        root.join("external.c"),
        "#include \"external.h\"\namount_t read_amount(amount_t value) { return value; }\n",
    )
    .unwrap();
    let native = |tool: &str, args: &[&str]| {
        let output = Command::new(tool)
            .current_dir(root)
            .args(args)
            .output()
            .unwrap();
        assert!(output.status.success(), "{output:?}");
    };
    native("clang", &["-c", "-fPIC", "external.c", "-o", "external.o"]);
    native("ar", &["rcs", "external.a", "external.o"]);
    let digest = sha256(&fs::read(root.join("external.a")).unwrap());
    fs::rename(root.join("external.a"), root.join(format!("{digest}.a"))).unwrap();
    let target = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("macos", "aarch64") => "aarch64-apple-darwin",
        ("macos", "x86_64") => "x86_64-apple-darwin",
        ("linux", "aarch64") => "aarch64-unknown-linux-gnu",
        ("linux", "x86_64") => "x86_64-unknown-linux-gnu",
        _ => unreachable!("test requires a native target"),
    };
    let mut compiler = Command::new(env!("CARGO_BIN_EXE_mizume"));
    compiler.env("MIZUME_NATIVE_ARCHIVES", root.canonicalize().unwrap());
    let mut session = Session::start(&mut compiler, &["mcp"], &root.join("graph.spg.json"));
    initialize(&mut session, "2025-11-25");
    fs::write(
        root.join("policy.h"),
        "#include <stdint.h>\nint32_t count(int32_t);\n#pragma GCC poison int64_t\n",
    )
    .unwrap();
    let (failed, inspected) = tool(
        &mut session,
        "inspect_c_header",
        json!({"header":"policy.h","symbols":["count"]}),
    );
    assert!(!failed, "{inspected}");
    fs::write(
        root.join("context.h"),
        "#ifdef INT64_MAX\ntypedef int64_t project_amount;\n#else\ntypedef int project_amount;\n#endif\nproject_amount context_amount(project_amount);\n",
    )
    .unwrap();
    let (failed, context) = tool(
        &mut session,
        "inspect_c_header",
        json!({"header":"context.h","symbols":["context_amount"]}),
    );
    assert!(!failed, "{context}");
    assert_eq!(context["prototypes"][0]["result"]["canonical"], "int");
    let (failed, imported) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
            insert(json!({"kind":"module","name":"amounts","functions":[],"exports":[]})),
            insert(json!({"kind":"native_archive","name":"adapter","targets":{(target):digest}})),
            {"op":"import_c_header","header":"external.h","imports":[{
                "symbol":"read_amount","arguments":[{"kind":"value","parameter":0}],
                "archive":{"dependency":2},"wrapper":{"module":"amounts","name":"roundtrip","parameters":["value"]}
            }]}
        ]}),
    );
    assert!(!failed, "{imported}");
    let wrapper = imported["refactorings"][0]["declared_imports"][0]["wrapper"]
        .as_u64()
        .unwrap();
    let (filename, rpath) = if cfg!(target_os = "linux") {
        ("libamounts.so", "-Wl,-rpath,$ORIGIN")
    } else {
        ("libamounts.dylib", "-Wl,-rpath,@loader_path")
    };
    let (failed, exported) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"export_c_header","header":"external.h","exports":[
                {"symbol":"roundtrip_amount","function":wrapper}
            ]}
        ]}),
    );
    assert!(!failed, "{exported}");
    let export = exported["refactorings"][0]["declared_exports"][0]["id"]
        .as_u64()
        .unwrap();
    let (failed, published) = tool(
        &mut session,
        "deliver",
        json!({"revision":2,"output":filename,"artifact":"dylib","edits":[
            insert(json!({"kind":"requirement","statement":"Return a complete signed value across both boundaries",
                "targets":[export],"retained":true,"inputs":[{"i64":i64::MIN.to_string()}],
                "expected_result":{"i64":i64::MIN.to_string()}}))
        ]}),
    );
    assert!(!failed, "{published}");
    let (failed, generated) = tool(
        &mut session,
        "build",
        json!({"artifact":"c_header","output":"generated.h"}),
    );
    assert!(!failed, "{generated}");
    fs::write(root.join("client.c"),
        "#include \"external.h\"\n#include \"generated.h\"\nint main(void) { return roundtrip_amount(INT64_MIN) != INT64_MIN || roundtrip_amount(INT64_MAX) != INT64_MAX || roundtrip_amount(INT64_C(9007199254740993)) != INT64_C(9007199254740993); }\n"
    ).unwrap();
    for language in ["c", "c++"] {
        let standard = if language == "c" {
            "-std=c17"
        } else {
            "-std=c++17"
        };
        native(
            "clang",
            &[
                standard, "-x", language, "client.c", "-x", "none", filename, rpath, "-o", "client",
            ],
        );
        native("./client", &[]);
    }
    session.close();
}
