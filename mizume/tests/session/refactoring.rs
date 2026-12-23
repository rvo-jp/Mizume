use super::{Session, diagnostic, empty_block, entry, initialize, insert, tool};
use serde_json::{Value, json};
use std::fs;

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
mod wire_formats;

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
struct ReportFlows {
    entry: Value,
    entry_node: Value,
    limit_arg: Value,
    offset_arg: Value,
    limit_target: Value,
    offset_target: Value,
    requirements: Vec<Value>,
    acceptance: Value,
}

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
fn seed_report_flows(path: &std::path::Path) -> ReportFlows {
    struct Flow {
        name: &'static str,
        source: Value,
        parameter: Value,
        target: Value,
        argument: Value,
        call: Value,
        previous: i32,
    }

    let mut seed = Session::open(path);
    seed.ok(json!({"op":"begin","revision":0}));

    let mut flow = |name: &'static str, previous: i32| {
        let source = seed.insert(json!({"kind":"parameter","name":name,"ty":"i32"}));
        let parameter = seed.insert(json!({"kind":"parameter","name":name,"ty":"i32"}));
        let read = seed.insert(json!({"kind":"read","binding":parameter}));
        let body = empty_block(&mut seed);
        let target = seed.insert(json!({"kind":"function","name":format!("record_{name}"),
            "params":[parameter],"returns":"i32","body":body,"result":read}));
        let argument = seed.insert(json!({"kind":"i32","value":previous}));
        let call = seed.insert(json!({"kind":"call","function":target,"args":[argument]}));
        Flow {
            name,
            source,
            parameter,
            target,
            argument,
            call,
            previous,
        }
    };
    let limit = flow("limit", 7);
    let offset = flow("offset", 11);
    let result =
        seed.insert(json!({"kind":"binary","op":"add","left":limit.call,"right":offset.call}));
    let body = empty_block(&mut seed);
    let entry_node = json!({"kind":"function","name":"report","params":[limit.source,offset.source],
        "returns":"i32","body":body,"result":result});
    let entry = seed.insert(entry_node.clone());
    seed.ok(json!({"op":"set_entry","entry":entry}));
    let mut requirements = Vec::new();
    for flow in [&limit, &offset] {
        let saved = seed.ok(json!({"op":"propagate_parameter",
            "sources":[{"function":entry,"parameter":flow.source}],"target":flow.target,
            "target_parameter":flow.parameter,"previous":flow.previous,"name":flow.name,
            "retain_parameter_flow":format!("Forward the requested {} to the report",flow.name)}));
        requirements.push(saved["propagated_parameter"]["requirement"].clone());
    }
    let acceptance = seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"The report adds the requested limit and offset","targets":[entry],
        "inputs":[20,17],"exit_code":37}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    ReportFlows {
        entry,
        entry_node,
        limit_arg: limit.argument,
        offset_arg: offset.argument,
        limit_target: limit.target,
        offset_target: offset.target,
        requirements,
        acceptance,
    }
}

#[test]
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
fn saved_parameter_flows_are_found_and_replayed_on_later_edits() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("report.spg.json");
    let ReportFlows {
        entry,
        mut entry_node,
        limit_arg,
        offset_arg,
        requirements,
        acceptance,
        ..
    } = seed_report_flows(&path);
    let result = entry_node["result"].clone();
    let saved = fs::read(&path).unwrap();
    let before: Value = serde_json::from_slice(&saved).unwrap();
    let first = before["next_id"].as_u64().unwrap();

    // A new relay groups both operations. The older constant arguments are
    // intentionally supplied here so the Kernel can resolve each policy.
    entry_node["result"] = json!(first + 2);
    let mut edits = vec![
        json!({"op":"replace","id":limit_arg,"node":{"kind":"i32","value":7}}),
        json!({"op":"replace","id":offset_arg,"node":{"kind":"i32","value":11}}),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"summarize","params":[],"returns":"i32",
            "body":first,"result":result}),
        ),
        insert(json!({"kind":"call","function":first+1,"args":[]})),
        json!({"op":"replace","id":entry,"node":entry_node}),
    ];
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, without_replay) = tool(&mut session, "apply", json!({"revision":1,"edits":edits}));
    assert!(
        failed && diagnostic(&without_replay, "parameter_flow_violation"),
        "{without_replay}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);

    edits.push(json!({"op":"enforce_parameter_flows"}));
    let mut unknown = edits.clone();
    unknown[1]["node"]["value"] = json!(19);
    let (failed, refused) = tool(&mut session, "apply", json!({"revision":1,"edits":unknown}));
    assert!(
        failed && diagnostic(&refused, "parameter_previous_value_mismatch"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);

    // Each retained value needs its own relay parameter even when both
    // incoming values have the same type and the targets are still holes.
    let holes_path = dir.path().join("report-holes.spg.json");
    fs::write(&holes_path, &saved).unwrap();
    let mut holes_session = Session::open_as("mcp", &holes_path);
    initialize(&mut holes_session, "2025-11-25");
    let mut hole_edits = edits.clone();
    for edit in &mut hole_edits[..2] {
        edit["node"] = json!({"kind":"hole","ty":"i32"});
    }
    let (failed, applied) = tool(
        &mut holes_session,
        "apply",
        json!({"revision":1,"verify":true,"edits":hole_edits}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    let repairs = &applied["refactorings"][0]["parameter_flow_repairs"];
    assert_eq!(repairs[0]["added_parameters"], 1, "{repairs}");
    assert_eq!(repairs[1]["added_parameters"], 1, "{repairs}");
    holes_session.close();

    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["revision"], 2);
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    let repairs = &applied["refactorings"][0]["parameter_flow_repairs"];
    for (index, requirement) in requirements.iter().enumerate() {
        assert_eq!(repairs[index]["requirement"], *requirement, "{repairs}");
        assert_eq!(repairs[index]["added_parameters"], 1, "{repairs}");
        assert_eq!(repairs[index]["target_calls"], 1, "{repairs}");
    }
    assert_eq!(repairs.as_array().unwrap().len(), 2);
    session.close();

    // A new connection can leave the forwarding argument for the Kernel.
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"replace","id":offset_arg,"node":{"kind":"hole","ty":"i32"}},
            {"op":"enforce_parameter_flows"}
        ]}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["revision"], 3);
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    assert_eq!(
        applied["refactorings"][0]["parameter_flow_repairs"],
        json!([{
            "requirement":requirements[1],"added_parameters":0,"forwarded_calls":0,
            "fallback_calls":0,"target_calls":1
        }])
    );

    // The relay is now established. A governed caller leaves its offset
    // unassigned, and an independent caller leaves both defaults unassigned.
    let saved = fs::read(&path).unwrap();
    let snapshot: Value = serde_json::from_slice(&saved).unwrap();
    let relay_call = &snapshot["nodes"][(first + 2).to_string()];
    let relay = &relay_call["function"];
    let missing_offset = &relay_call["args"][1];
    let next = snapshot["next_id"].as_u64().unwrap();
    let edits = vec![
        json!({"op":"replace","id":missing_offset,"node":{"kind":"hole","ty":"i32"}}),
        insert(json!({"kind":"hole","ty":"i32"})),
        insert(json!({"kind":"hole","ty":"i32"})),
        insert(json!({"kind":"call","function":relay,"args":[next,next+1]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"unspecified_report","params":[],
            "body":next+3,"result":next+2,"returns":"i32"}),
        ),
        insert(
            json!({"kind":"module","name":"fallback_api","functions":[next+4],"exports":[next+4]}),
        ),
        insert(
            json!({"kind":"requirement","retained":true,"statement":"Fallback settings add to eighteen",
            "targets":[next+4],"expected_result":18}),
        ),
        json!({"op":"enforce_call_contracts"}),
    ];
    let mut explicit = edits.clone();
    explicit[0]["node"] = json!({"kind":"i32","value":111});
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":explicit}),
    );
    assert!(
        failed && diagnostic(&refused, "parameter_flow_no_carrier"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);

    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    let checked = applied["verified_requirements"].as_array().unwrap();
    assert!(checked.contains(&acceptance) && checked.contains(&json!(next + 6)));
    assert_eq!(
        applied["refactorings"][0]["parameter_flow_replays"],
        json!([
            {"requirement":requirements[0],"added_parameters":0,"forwarded_calls":0,"fallback_calls":1,"target_calls":0},
            {"requirement":requirements[1],"added_parameters":0,"forwarded_calls":1,"fallback_calls":1,"target_calls":0}
        ])
    );
}

#[test]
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
fn retained_parameter_flow_accepts_local_aliases_until_they_are_reassigned() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("alias.spg.json");
    let ReportFlows {
        entry_node,
        limit_arg,
        acceptance,
        ..
    } = seed_report_flows(&path);
    let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let first = saved["next_id"].as_u64().unwrap();
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (error, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            insert(json!({"kind":"read","binding":entry_node["params"][0]})),
            insert(json!({"kind":"let","name":"configured_limit","ty":"i32","value":first})),
            insert(json!({"kind":"read","binding":first+1})),
            insert(json!({"kind":"let","name":"report_limit","ty":"i32","value":first+2})),
            {"op":"replace","id":entry_node["body"],"node":{"kind":"block","statements":[first+1,first+3]}},
            {"op":"replace","id":limit_arg,"node":{"kind":"read","binding":first+3}}
        ]}),
    );
    assert!(!error, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    let snapshot = fs::read(&path).unwrap();

    let (error, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            insert(json!({"kind":"i32","value":99})),
            insert(json!({"kind":"set","binding":first+1,"value":first+4})),
            {"op":"replace","id":entry_node["body"],"node":{"kind":"block","statements":[first+1,first+5,first+3]}}
        ]}),
    );
    assert!(
        error && diagnostic(&refused, "parameter_flow_violation"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), snapshot);
}

#[test]
fn retained_parameter_flow_rejects_an_alias_written_as_array_status() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("status-alias.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let parameter = session.insert(json!({"kind":"parameter","name":"flag","ty":"bool"}));
    let result = session.insert(json!({"kind":"read","binding":parameter}));
    let body = empty_block(&mut session);
    let target = session.insert(
        json!({"kind":"function","name":"use_flag","params":[parameter],
        "body":body,"returns":"bool","result":result}),
    );
    let source = session.insert(json!({"kind":"parameter","name":"flag","ty":"bool"}));
    let read = session.insert(json!({"kind":"read","binding":source}));
    let alias = session.insert(json!({"kind":"let","name":"selected","ty":"bool","value":read}));
    let argument = session.insert(json!({"kind":"read","binding":alias}));
    let call = session.insert(json!({"kind":"call","function":target,"args":[argument]}));
    let body = session.insert(json!({"kind":"block","statements":[alias]}));
    let entry = session.insert(
        json!({"kind":"function","name":"source_flag","params":[source],
        "body":body,"returns":"bool","result":call}),
    );
    session.insert(
        json!({"kind":"requirement","retained":true,"targets":[target],
        "statement":"Preserve the selected flag","parameter_flow":{
            "sources":[{"function":entry,"parameter":source}],"target_parameter":parameter,
            "previous":false
        }}),
    );
    session.ok(json!({"op":"commit"}));
    let snapshot = fs::read(&path).unwrap();

    session.ok(json!({"op":"begin","revision":1}));
    let initial = session.insert(json!({"kind":"i32","value":0}));
    let array = session.insert(json!({"kind":"array","name":"scratch","ty":"i32",
        "elements":[initial],"inline":true}));
    let index = session.insert(json!({"kind":"i32","value":0}));
    let value = session.insert(json!({"kind":"i32","value":1}));
    let write = session.insert(json!({"kind":"store_element","array":array,"index":index,
        "value":value,"status":alias}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block",
        "statements":[alias,array,write]}}));
    let denied = session.ask(json!({"op":"commit"}));
    assert!(
        denied.get("diagnostics").is_some() && diagnostic(&denied, "parameter_flow_violation"),
        "{denied}"
    );
    assert_eq!(fs::read(&path).unwrap(), snapshot);
}

#[test]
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
fn merge_replays_parameter_flows_across_independent_edits() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base.spg.json");
    let current = dir.path().join("current.spg.json");
    let incoming = dir.path().join("incoming.spg.json");
    let ReportFlows {
        entry_node,
        limit_target,
        offset_target,
        requirements,
        ..
    } = seed_report_flows(&base);

    let mut seed = Session::open(&base);
    seed.ok(json!({"op":"begin","revision":1}));
    let relay_body = empty_block(&mut seed);
    let zero = seed.insert(json!({"kind":"i32","value":0}));
    let relay = seed.insert(json!({"kind":"function","name":"refresh","params":[],
        "returns":"i32","body":relay_body,"result":zero}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let tracked = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("track-ids")
        .arg(&base)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let tracked: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = tracked["revision"].as_u64().unwrap();

    fs::copy(&base, &current).unwrap();
    let mut local = Session::open(&current);
    local.ok(json!({"op":"begin","revision":revision}));
    let call = local.insert(json!({"kind":"call","function":relay,"args":[]}));
    let statement = local.insert(json!({"kind":"discard","value":call}));
    local.ok(json!({"op":"replace","id":entry_node["body"],
        "node":{"kind":"block","statements":[statement]}}));
    local.ok(json!({"op":"commit"}));
    local.close();
    let original = fs::read(&current).unwrap();

    fs::copy(&base, &incoming).unwrap();
    let mut remote = Session::open(&incoming);
    remote.ok(json!({"op":"begin","revision":revision}));
    let mut operation = |target: Value, previous: i32| {
        let arg = remote.insert(json!({"kind":"i32","value":previous}));
        let call = remote.insert(json!({"kind":"call","function":target,"args":[arg]}));
        let statement = remote.insert(json!({"kind":"discard","value":call}));
        (arg, statement)
    };
    let (_, record_limit) = operation(limit_target, 7);
    let (offset_arg, record_offset) = operation(offset_target, 19);
    remote.ok(json!({"op":"replace","id":relay_body,
        "node":{"kind":"block","statements":[record_limit,record_offset]}}));
    remote.ok(json!({"op":"commit"}));
    remote.close();

    let merge = || {
        let result = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
            .arg("merge-driver")
            .args([&base, &current, &incoming])
            .output()
            .unwrap();
        let receipt: Value = serde_json::from_slice(&result.stdout).unwrap();
        (result.status.success(), receipt)
    };
    let (success, refused) = merge();
    assert!(
        !success && diagnostic(&refused, "parameter_previous_value_mismatch"),
        "{refused}"
    );
    assert_eq!(fs::read(&current).unwrap(), original);

    let mut remote = Session::open(&incoming);
    remote.ok(json!({"op":"begin","revision":revision+1}));
    remote.ok(json!({"op":"replace","id":offset_arg,"node":{"kind":"i32","value":11}}));
    remote.ok(json!({"op":"commit"}));
    remote.close();
    let (success, merged) = merge();
    assert!(success, "{merged}");
    assert_eq!(merged["verified_requirements"], 1);
    let repaired = merged["parameter_flow_replays"].as_array().unwrap();
    assert_eq!(repaired.len(), 2);
    for (repair, requirement) in repaired.iter().zip(&requirements) {
        assert_eq!(repair["requirement"], *requirement);
        assert_eq!(repair["added_parameters"], 1);
        assert_eq!(repair["forwarded_calls"], 1);
        assert_eq!(repair["target_calls"], 1);
    }
}

#[test]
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
fn merge_fills_the_approved_relay_binding_selected_by_the_other_branch() {
    use std::process::Command;

    let _native = super::native_process_guard();
    let directory = tempfile::tempdir().unwrap();
    let base = directory.path().join("base.spg.json");
    let current = directory.path().join("current.spg.json");
    let incoming = directory.path().join("incoming.spg.json");
    let mut seed = Session::open(&base);
    seed.ok(json!({"op":"begin","revision":0}));
    let target_parameter = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let read = seed.insert(json!({"kind":"read","binding":target_parameter}));
    let body = empty_block(&mut seed);
    let target = seed.insert(
        json!({"kind":"function","name":"store","params":[target_parameter],
        "body":body,"result":read,"returns":"i32"}),
    );
    let first = seed.insert(json!({"kind":"parameter","name":"first","ty":"i32"}));
    let second = seed.insert(json!({"kind":"parameter","name":"second","ty":"i32"}));
    let forwarded = seed.insert(json!({"kind":"read","binding":first}));
    let store = seed.insert(json!({"kind":"call","function":target,"args":[forwarded]}));
    let body = empty_block(&mut seed);
    let relay = seed.insert(
        json!({"kind":"function","name":"relay","params":[first,second],
        "body":body,"result":store,"returns":"i32"}),
    );
    let limit = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let original = seed.insert(json!({"kind":"read","binding":limit}));
    let missing = seed.insert(json!({"kind":"read","binding":limit}));
    let result = seed.insert(json!({"kind":"call","function":relay,"args":[original,missing]}));
    let body = empty_block(&mut seed);
    let entry = seed.insert(json!({"kind":"function","name":"report","params":[limit],
        "body":body,"result":result,"returns":"i32"}));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.insert(
        json!({"kind":"requirement","retained":true,"targets":[target],
        "statement":"Forward the report limit","parameter_flow":{"sources":[{"function":entry,
            "parameter":limit}],"target_parameter":target_parameter,"previous":7}}),
    );
    seed.insert(
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"The report uses the limit","inputs":[23],"exit_code":23}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let binary = env!("CARGO_BIN_EXE_mizume");
    let tracked = Command::new(binary)
        .arg("track-ids")
        .arg(&base)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let tracked: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = &tracked["revision"];
    for (path, id, node) in [
        (
            &current,
            &forwarded,
            json!({"kind":"read","binding":second}),
        ),
        (&incoming, &missing, json!({"kind":"hole","ty":"i32"})),
    ] {
        fs::copy(&base, path).unwrap();
        let mut branch = Session::open(path);
        branch.ok(json!({"op":"begin","revision":revision}));
        branch.ok(json!({"op":"replace","id":id,"node":node}));
        branch.ok(json!({"op":"commit"}));
        branch.close();
    }
    let merged = Command::new(binary)
        .arg("merge-driver")
        .args([&base, &current, &incoming])
        .output()
        .unwrap();
    let receipt: Value = serde_json::from_slice(&merged.stdout).unwrap();
    assert!(merged.status.success(), "{receipt}");
    assert_eq!(receipt["verified_requirements"], 1);
    assert_eq!(receipt["parameter_flow_replay"]["forwarded_calls"], 1);
    let mut session = Session::open(&current);
    assert_eq!(
        session.ok(json!({"op":"inspect","node":missing}))["node"],
        json!({"kind":"read","binding":limit})
    );
}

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
struct MixedCallEdit {
    branch_revision: u64,
    approved_edit: Value,
    different_edit: Value,
    restriction: Value,
    flow: Value,
    acceptance: Value,
}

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
fn prepare_mixed_call_edit(base: &std::path::Path, current: &std::path::Path) -> MixedCallEdit {
    let mut seed = Session::open(base);
    seed.ok(json!({"op":"begin","revision":0}));
    let selected = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let result = seed.insert(json!({"kind":"read","binding":selected}));
    let body = empty_block(&mut seed);
    let target = seed.insert(
        json!({"kind":"function","name":"selected_limit","params":[selected],
        "body":body,"result":result,"returns":"i32"}),
    );

    let mut wrapper = |name: &str, default: i32| {
        let argument = seed.insert(json!({"kind":"i32","value":default}));
        let result = seed.insert(json!({"kind":"call","function":target,"args":[argument]}));
        let body = empty_block(&mut seed);
        let function = seed.insert(json!({"kind":"function","name":name,"params":[],
            "body":body,"result":result,"returns":"i32"}));
        seed.insert(json!({"kind":"requirement","retained":true,"targets":[function],
            "statement":"Keep the legacy default","delegation":{"function":target,"default":default}}));
        function
    };
    let approved = wrapper("legacy_limit", 7);
    let different = wrapper("legacy_other_limit", 8);
    let zero = seed.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut seed);
    let audit = seed.insert(json!({"kind":"function","name":"audit","params":[],
        "body":body,"result":zero,"returns":"i32"}));
    let supplied = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let argument = seed.insert(json!({"kind":"read","binding":supplied}));
    let direct = seed.insert(json!({"kind":"call","function":target,"args":[argument]}));
    let report_body = empty_block(&mut seed);
    let mut report_node = json!({"kind":"function","name":"report","params":[supplied],
        "body":report_body,"result":direct,"returns":"i32"});
    let report = seed.insert(report_node.clone());
    seed.ok(json!({"op":"set_entry","entry":report}));

    let application = seed.insert(json!({"kind":"module","name":"application",
        "functions":[report],"exports":[report]}));
    let background = seed.insert(json!({"kind":"module","name":"background",
        "functions":[target,audit,approved,different],"exports":[target,approved,different]}));
    let restriction = seed.insert(
        json!({"kind":"requirement","retained":true,"targets":[approved,different],
        "statement":"Use the configured entry in the application",
        "forbid_calls":{"modules":[application],"except_callers":[]}}),
    );
    let flow = seed.insert(json!({"kind":"requirement","retained":true,"targets":[target],
        "statement":"Use the report's limit throughout","parameter_flow":{
            "sources":[{"function":report,"parameter":supplied}],"target_parameter":selected,"previous":7
        }}));
    let acceptance = seed.insert(
        json!({"kind":"requirement","retained":true,"targets":[report],
        "statement":"A report of zero stays zero","inputs":[0],"exit_code":0}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let tracked = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("track-ids")
        .arg(base)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let tracked: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = tracked["revision"].as_u64().unwrap();

    fs::copy(base, current).unwrap();
    let mut local = Session::open(current);
    local.ok(json!({"op":"begin","revision":revision}));
    let call = local.insert(json!({"kind":"call","function":audit,"args":[]}));
    report_node["result"] =
        local.insert(json!({"kind":"binary","op":"add","left":direct,"right":call}));
    local.ok(json!({"op":"replace","id":report,"node":report_node}));
    local.ok(
        json!({"op":"replace","id":application,"node":{"kind":"module","name":"application",
        "functions":[report,audit],"exports":[report]}}),
    );
    local.ok(
        json!({"op":"replace","id":background,"node":{"kind":"module","name":"background",
        "functions":[target,approved,different],"exports":[target,approved,different]}}),
    );
    local.ok(json!({"op":"commit"}));
    local.close();
    MixedCallEdit {
        branch_revision: revision,
        approved_edit: json!({"op":"replace","id":zero,"node":{"kind":"call","function":approved,"args":[]}}),
        different_edit: json!({"op":"replace","id":zero,"node":{"kind":"call","function":different,"args":[]}}),
        restriction,
        flow,
        acceptance,
    }
}

#[test]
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
fn merge_reconciles_call_scope_before_inferring_the_new_argument_flow() {
    use std::process::Command;

    let _native = super::native_process_guard();
    let directory = tempfile::tempdir().unwrap();
    let base = directory.path().join("base.spg.json");
    let current = directory.path().join("current.spg.json");
    let incoming = directory.path().join("incoming.spg.json");
    let edits = prepare_mixed_call_edit(&base, &current);
    let original = fs::read(&current).unwrap();

    fs::copy(&base, &incoming).unwrap();
    let mut remote = Session::open(&incoming);
    remote.ok(json!({"op":"begin","revision":edits.branch_revision}));
    remote.ok(edits.different_edit);
    remote.ok(json!({"op":"commit"}));
    remote.close();

    let merge = || {
        let result = Command::new(env!("CARGO_BIN_EXE_mizume"))
            .arg("merge-driver")
            .args([&base, &current, &incoming])
            .output()
            .unwrap();
        let receipt: Value = serde_json::from_slice(&result.stdout).unwrap();
        (result.status.success(), receipt)
    };
    let (success, refused) = merge();
    assert!(
        !success && diagnostic(&refused, "parameter_previous_value_mismatch"),
        "{refused}"
    );
    assert_eq!(fs::read(&current).unwrap(), original);

    let mut remote = Session::open(&incoming);
    remote.ok(json!({"op":"begin","revision":edits.branch_revision+1}));
    remote.ok(edits.approved_edit);
    remote.ok(json!({"op":"commit"}));
    remote.close();

    let (success, receipt) = merge();
    assert!(success, "{receipt}");
    assert_eq!(receipt["verified_requirements"], 1);
    assert_eq!(
        receipt["call_scope_replay"]["requirements"],
        json!([edits.restriction])
    );
    assert_eq!(receipt["parameter_flow_replay"]["requirement"], edits.flow);
    let mut merged = Session::open(&current);
    merged.ok(json!({"op":"compile","output":"report"}));
    let observed = Command::new(directory.path().join("report"))
        .arg("4")
        .status()
        .unwrap();
    assert_eq!(observed.code(), Some(8));
}

#[test]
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
fn apply_reconciles_retained_call_contracts_without_listing_requirements() {
    let _native = super::native_process_guard();
    let directory = tempfile::tempdir().unwrap();
    let base = directory.path().join("base.spg.json");
    let project = directory.path().join("report.spg.json");
    let edits = prepare_mixed_call_edit(&base, &project);
    let before = fs::read(&project).unwrap();
    let revision = edits.branch_revision + 1;
    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");

    let (error, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":revision,"verify":true,
        "edits":[edits.different_edit,{"op":"enforce_call_contracts"}]}),
    );
    assert!(
        error && diagnostic(&refused, "parameter_previous_value_mismatch"),
        "{refused}"
    );
    assert_eq!(fs::read(&project).unwrap(), before);

    let saved: Value = serde_json::from_slice(&before).unwrap();
    let mut new_restriction = saved["nodes"][edits.restriction.to_string()].clone();
    new_restriction["statement"] = json!("A separate restriction with no prior approval");
    let (error, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":revision,"verify":true,"edits":[insert(new_restriction),
            edits.approved_edit,{"op":"enforce_call_contracts"}]}),
    );
    assert!(
        error && diagnostic(&refused, "no_equivalent_scope_repair"),
        "{refused}"
    );
    assert_eq!(fs::read(&project).unwrap(), before);

    let (error, preview) = tool(
        &mut session,
        "deliver",
        json!({"revision":revision,"dry_run":true,"output":"checked-report",
            "edits":[edits.approved_edit,{"op":"enforce_call_contracts"}]}),
    );
    assert!(
        !error && preview["artifact"]["status"] == "verified",
        "{preview}"
    );
    assert_eq!(preview["verified_requirements"], json!([edits.acceptance]));
    assert_eq!(fs::read(&project).unwrap(), before);
    assert!(!directory.path().join("checked-report").exists());

    let (error, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":revision,"verify":true,
        "edits":[edits.approved_edit,{"op":"enforce_call_contracts"}]}),
    );
    assert!(!error, "{applied}");
    assert_eq!(applied["revision"], revision + 1);
    assert_eq!(applied["verified_requirements"], json!([edits.acceptance]));
    let replay = &applied["refactorings"][0];
    assert_eq!(
        replay["call_scope_replay"]["requirements"],
        json!([edits.restriction])
    );
    assert_eq!(replay["parameter_flow_replay"]["requirement"], edits.flow);
}

#[test]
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
fn apply_migrates_a_call_across_two_approved_api_versions() {
    let _native = super::native_process_guard();
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("versions.spg.json");
    let mut seed = Session::open(&project);
    seed.ok(json!({"op":"begin","revision":0}));
    let left = seed.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
    let right = seed.insert(json!({"kind":"parameter","name":"right","ty":"i32"}));
    let first = seed.insert(json!({"kind":"read","binding":left}));
    let second = seed.insert(json!({"kind":"read","binding":right}));
    let total = seed.insert(json!({"kind":"binary","op":"add","left":first,"right":second}));
    let body = empty_block(&mut seed);
    let latest = seed.insert(
        json!({"kind":"function","name":"total_with_limits","params":[left,right],
        "body":body,"result":total,"returns":"i32"}),
    );
    let mut adapter = |name: &str, function: &Value, accepts_left: bool, default: i32| {
        let mut parameters = Vec::new();
        let mut arguments = Vec::new();
        if accepts_left {
            let parameter = seed.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
            arguments.push(seed.insert(json!({"kind":"read","binding":parameter})));
            parameters.push(parameter);
        }
        arguments.push(seed.insert(json!({"kind":"i32","value":default})));
        let result = seed.insert(json!({"kind":"call","function":function,"args":arguments}));
        let body = empty_block(&mut seed);
        let wrapper = seed.insert(json!({"kind":"function","name":name,"params":parameters,
            "body":body,"result":result,"returns":"i32"}));
        let rule = seed.insert(json!({"kind":"requirement","retained":true,"targets":[wrapper],
            "statement":"Forward with the saved default","delegation":{"function":function,"default":default}}));
        (wrapper, rule)
    };
    let (middle, middle_rule) = adapter("total_with_left", &latest, true, 11);
    let (oldest, oldest_rule) = adapter("total_with_defaults", &middle, false, 7);
    seed.insert(
        json!({"kind":"module","name":"library","functions":[latest,middle,oldest],
        "exports":[latest,middle,oldest]}),
    );
    let result = seed.insert(json!({"kind":"i32","value":18}));
    let body = empty_block(&mut seed);
    let report = entry(&mut seed, body, result.clone());
    let application = seed.insert(json!({"kind":"module","name":"application",
        "functions":[report],"exports":[report]}));
    let mut restrictions = Vec::new();
    for version in [&oldest, &middle] {
        restrictions.push(seed.insert(
            json!({"kind":"requirement","retained":true,"targets":[version],
            "statement":"Use the latest entry from the application",
            "forbid_calls":{"modules":[application],"except_callers":[]}}),
        ));
    }
    let acceptance = seed.insert(
        json!({"kind":"requirement","retained":true,"targets":[report],
        "statement":"The original defaults add to eighteen","inputs":[],"exit_code":18}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut session = Session::open_as("mcp", &project);
    initialize(&mut session, "2025-11-25");
    let (error, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":result,"node":{"kind":"call","function":oldest,"args":[]}},
            {"op":"enforce_call_contracts"}
        ]}),
    );
    assert!(!error, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    let receipt = &applied["refactorings"][0]["call_scope_replay"];
    assert_eq!(receipt["requirements"], json!(restrictions));
    assert_eq!(receipt["updated_calls"], 1);
    assert_eq!(
        receipt["forwarding_requirements"],
        json!([middle_rule, oldest_rule])
    );
}

#[test]
fn cyclic_call_migration_is_rejected_without_modifying_the_draft() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("cycle.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let field = session.insert(json!({"kind":"record_field","name":"total","ty":"i32"}));
    let record =
        session.insert(json!({"kind":"record_type","name":"report_value","fields":[field]}));
    let ty = json!({"record":record});
    let parameter = session.insert(json!({"kind":"parameter","name":"value","ty":ty}));
    let read = session.insert(json!({"kind":"read","binding":parameter}));
    let body = empty_block(&mut session);
    let projector = session.insert(json!({"kind":"function","name":"project_value",
        "params":[parameter],"body":body,"result":read,"returns":ty}));
    let mut wrapper = |name: &str| {
        let result = session.insert(json!({"kind":"hole","ty":ty}));
        let body = empty_block(&mut session);
        session.insert(json!({"kind":"function","name":name,"params":[],
            "body":body,"result":result,"returns":ty}))
    };
    let first = wrapper("first");
    let second = wrapper("second");
    session.insert(
        json!({"kind":"module","name":"library","functions":[first,second,projector],
        "exports":[first,second,projector]}),
    );
    for (wrapper, delegate) in [(&first, &second), (&second, &first)] {
        let requirement = session.insert(json!({"kind":"requirement","retained":true,"targets":[wrapper],
            "statement":"Keep the projected result","delegation":{"function":delegate,"project":projector}}));
        session.ok(json!({"op":"implement_delegation","requirement":requirement}));
    }
    let result = session.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut session);
    let report = entry(&mut session, body, result.clone());
    let application = session.insert(json!({"kind":"module","name":"application",
        "functions":[report],"exports":[report]}));
    session.insert(json!({"kind":"requirement","retained":true,"targets":[first,second],
        "statement":"Avoid the old wrappers","forbid_calls":{"modules":[application],"except_callers":[]}}));
    session.ok(json!({"op":"commit"}));
    let saved = fs::read(&project).unwrap();

    session.ok(json!({"op":"begin","revision":1}));
    let call = session.insert(json!({"kind":"call","function":first,"args":[]}));
    session.ok(
        json!({"op":"replace","id":result,"node":{"kind":"record_get","value":call,"field":field}}),
    );
    let before = session.ok(json!({"op":"inspect","view":"draft"}));
    let refused = session.ask(json!({"op":"enforce_call_contracts"}));
    assert!(diagnostic(&refused, "cyclic_scope_repair"), "{refused}");
    assert_eq!(refused["diagnostics"][0]["node"], call);
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), before);
    assert_eq!(fs::read(&project).unwrap(), saved);
}

#[test]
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
fn replay_rechecks_a_dependent_flow_after_its_input_is_restored() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("dependent.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));

    let mut forwarding = |name: &str, callee: Option<&Value>| {
        let parameter = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
        let argument = seed.insert(json!({"kind":"read","binding":parameter}));
        let result = if let Some(callee) = callee {
            seed.insert(json!({"kind":"call","function":callee,"args":[argument]}))
        } else {
            argument.clone()
        };
        let body = empty_block(&mut seed);
        let function = seed.insert(json!({"kind":"function","name":name,"params":[parameter],
            "body":body,"result":result,"returns":"i32"}));
        (function, parameter, argument)
    };
    let (store, store_parameter, _) = forwarding("store", None);
    let (route, route_parameter, _) = forwarding("route", Some(&store));
    let (report, report_parameter, supplied) = forwarding("report", Some(&route));
    seed.ok(json!({"op":"set_entry","entry":report}));
    let mut policies = Vec::new();
    for (target, parameter) in [(&store, store_parameter), (&route, route_parameter)] {
        policies.push(seed.insert(json!({"kind":"requirement","retained":true,
            "statement":"Keep forwarding the caller's limit","targets":[target],
            "parameter_flow":{"sources":[{"function":report,"parameter":report_parameter}],
                "target_parameter":parameter,"previous":7}})));
    }
    let acceptance = seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"The report uses the requested limit","targets":[report],
        "inputs":[23],"exit_code":23}));
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[{"op":"enforce_parameter_flow","requirement":null}]}),
    );
    assert!(failed, "{rejected}");
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":supplied,"node":{"kind":"i32","value":7}},
            {"op":"enforce_parameter_flows"}
        ]}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    assert_eq!(
        applied["refactorings"][0]["parameter_flow_repairs"],
        json!([{
            "requirement":policies[1],"added_parameters":0,"forwarded_calls":0,
            "fallback_calls":0,"target_calls":1
        }])
    );
    let approved = fs::read(&path).unwrap();
    let graph: Value = serde_json::from_slice(&approved).unwrap();
    let mut function = graph["nodes"][route.to_string()].clone();
    let call = function["result"].clone();
    function["result"] = graph["nodes"][call.to_string()]["args"][0].clone();
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":route,"node":function},
            {"op":"remove","id":call},
            {"op":"enforce_parameter_flows"}
        ]}),
    );
    assert!(
        failed && diagnostic(&rejected, "no_parameter_path"),
        "{rejected}"
    );
    assert_eq!(
        rejected["diagnostics"][0]["parameter_flow_requirement"],
        policies[0]
    );
    assert_eq!(fs::read(&path).unwrap(), approved);
}

#[test]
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
fn replay_does_not_reuse_a_relay_parameter_whose_fallback_will_change() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("shared-route.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let mut forwarding = |name: &str, callee: Option<(&Value, bool)>| {
        let parameter = seed.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
        let argument = if matches!(callee, Some((_, false))) {
            seed.insert(json!({"kind":"i32","value":7}))
        } else {
            seed.insert(json!({"kind":"read","binding":parameter}))
        };
        let result = if let Some((callee, _)) = callee {
            seed.insert(json!({"kind":"call","function":callee,"args":[argument]}))
        } else {
            argument.clone()
        };
        let body = empty_block(&mut seed);
        let function = seed.insert(json!({"kind":"function","name":name,"params":[parameter],
            "body":body,"result":result,"returns":"i32"}));
        (function, parameter, argument, result)
    };
    let (store, store_limit, _, _) = forwarding("store", None);
    let (route, route_limit, _, _) = forwarding("route", Some((&store, false)));
    let (archive, archive_limit, archive_argument, _) = forwarding("archive", Some((&route, true)));
    let (report, report_limit, report_argument, report_call) =
        forwarding("report", Some((&store, true)));
    seed.ok(json!({"op":"set_entry","entry":report}));
    let mut policies = Vec::new();
    for (source, source_parameter, target, target_parameter) in [
        (&report, report_limit, &store, store_limit),
        (&archive, archive_limit, &route, route_limit),
    ] {
        policies.push(seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"Forward the selected limit",
        "targets":[target],"parameter_flow":{
            "sources":[{"function":source,"parameter":source_parameter}],
            "target_parameter":target_parameter,"previous":7
        }})));
    }
    let acceptance = seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"The report uses the requested limit","targets":[report],
        "inputs":[23],"exit_code":23}));
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":report_call,"node":{"kind":"call","function":route,"args":[report_argument]}},
            {"op":"replace","id":archive_argument,"node":{"kind":"i32","value":7}},
            {"op":"enforce_parameter_flows"}
        ]}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([acceptance]));
    let repairs = &applied["refactorings"][0]["parameter_flow_repairs"];
    assert_eq!(repairs[0]["requirement"], policies[0]);
    assert_eq!(repairs[0]["added_parameters"], 1);
    assert_eq!(repairs[0]["fallback_calls"], 1);
    assert_eq!(repairs[1]["requirement"], policies[1]);
    assert_eq!(repairs[1]["added_parameters"], 0);
}

#[test]
fn upstream_target_argument_does_not_replace_an_independent_relay_parameter() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("independent-settings.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let mut identity = |name: &str| {
        let input = session.insert(json!({"kind":"parameter","name":"value","ty":"i32"}));
        let result = session.insert(json!({"kind":"read","binding":input}));
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":[input],
            "result":result,"body":body,"returns":"i32"}));
        (function, input, result)
    };
    let (target, target_input, _) = identity("target");
    let (relay, relay_input, relay_result) = identity("relay");
    let left = session.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
    let right = session.insert(json!({"kind":"parameter","name":"right","ty":"i32"}));
    let read = |binding: &Value| json!({"kind":"read","binding":binding});
    let passed_left = session.insert(read(&left));
    let direct = session.insert(json!({"kind":"call","function":target,"args":[passed_left]}));
    let passed_right = session.insert(read(&right));
    let via_relay = session.insert(json!({"kind":"call","function":relay,"args":[passed_right]}));
    let result =
        session.insert(json!({"kind":"binary","op":"add","left":direct,"right":via_relay}));
    let body = empty_block(&mut session);
    let source = session.insert(
        json!({"kind":"function","name":"source","params":[left,right],
        "result":result,"body":body,"returns":"i32"}),
    );
    let north = session.insert(json!({"kind":"parameter","name":"north","ty":"i32"}));
    let south = session.insert(json!({"kind":"parameter","name":"south","ty":"i32"}));
    let args = [session.insert(read(&north)), session.insert(read(&south))];
    let result = session.insert(json!({"kind":"call","function":source,"args":args}));
    let body = empty_block(&mut session);
    let root = session.insert(
        json!({"kind":"function","name":"root","params":[north,south],
        "result":result,"body":body,"returns":"i32"}),
    );
    for (target, destination, start, origin) in [
        (&target, &target_input, &source, &left),
        (&relay, &relay_input, &root, &south),
    ] {
        session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Pass the selected setting","parameter_flow":{
                "sources":[{"function":start,"parameter":origin}],
                "target_parameter":destination,"previous":7
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    let missing = session.insert(json!({"kind":"i32","value":7}));
    session.ok(json!({"op":"replace","id":relay_result,
        "node":{"kind":"call","function":target,"args":[missing]}}));
    session.ok(json!({"op":"replace","id":passed_right,"node":{"kind":"i32","value":7}}));
    session.ok(json!({"op":"enforce_parameter_flows"}));
    session.ok(json!({"op":"commit"}));
    let call = session.ok(json!({"op":"inspect","node":via_relay}));
    let args = call["node"]["args"].as_array().unwrap();
    assert_eq!(args.len(), 2);
    for (id, binding) in args.iter().zip([&right, &left]) {
        assert_eq!(
            session.ok(json!({"op":"inspect","node":id}))["node"],
            read(binding)
        );
    }
}

#[test]
fn replay_reports_the_unchanged_flow_that_requires_a_literal() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("protected-default.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let read = |binding: &Value| json!({"kind":"read","binding":binding});
    let mut unary = |name: &str, callee: Option<&Value>| {
        let parameter = session.insert(json!({"kind":"parameter","name":"value","ty":"i32"}));
        let input = session.insert(read(&parameter));
        let result = match callee {
            Some(callee) => session.insert(json!({"kind":"call","function":callee,"args":[input]})),
            None => input.clone(),
        };
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":[parameter],
            "result":result,"body":body,"returns":"i32"}));
        (function, parameter, input, result)
    };
    let (store, store_parameter, _, _) = unary("store", None);
    let (target, target_parameter, _, _) = unary("target", Some(&store));
    let (other, other_parameter, other_input, other_call) = unary("other", Some(&store));
    let relay_params: Vec<_> = ["first", "second"]
        .iter()
        .map(|name| session.insert(json!({"kind":"parameter","name":name,"ty":"i32"})))
        .collect();
    let mut sites = Vec::new();
    let statements: Vec<_> = (0..8)
        .map(|_| {
            let input = session.insert(read(&relay_params[0]));
            let call = session.insert(json!({"kind":"call","function":target,"args":[input]}));
            sites.push(input);
            session.insert(json!({"kind":"discard","value":call}))
        })
        .collect();
    let body = session.insert(json!({"kind":"block","statements":statements}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let relay = session.insert(
        json!({"kind":"function","name":"relay","params":relay_params,
        "body":body,"result":result,"returns":"i32"}),
    );
    let entry_parameter = session.insert(json!({"kind":"parameter","name":"value","ty":"i32"}));
    let duplicated: Vec<_> = (0..2)
        .map(|_| session.insert(read(&entry_parameter)))
        .collect();
    let result = session.insert(json!({"kind":"call","function":relay,"args":duplicated}));
    let body = empty_block(&mut session);
    let entry = session.insert(
        json!({"kind":"function","name":"entry","params":[entry_parameter],
        "body":body,"result":result,"returns":"i32"}),
    );
    let mut requirements = Vec::new();
    for (target, destination, source, origin) in [
        (&target, &target_parameter, &entry, &entry_parameter),
        (&store, &store_parameter, &other, &other_parameter),
    ] {
        requirements.push(session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Pass the selected setting","parameter_flow":{
                "sources":[{"function":source,"parameter":origin}],
                "target_parameter":destination,"previous":7
            }}),
        ));
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    // The same sites would have to forward the entry's parameter and hold
    // the other source's external default. Binding choices cannot fix that.
    session.ok(json!({"op":"replace","id":other_call,
        "node":{"kind":"call","function":target,"args":[other_input]}}));
    for input in sites {
        session.ok(json!({"op":"replace","id":input,"node":{"kind":"i32","value":7}}));
    }
    let draft = session.ok(json!({"op":"inspect","view":"draft"}));
    let failure = session.ask(json!({"op":"enforce_parameter_flows"}));
    assert!(
        !diagnostic(&failure, "argument_hole_search_exhausted"),
        "{failure}"
    );
    let issue = &failure["diagnostics"][0];
    assert_eq!(issue["code"], "parameter_flow_violation", "{failure}");
    assert_eq!(issue["parameter_flow_requirement"], requirements[1]);
    assert_eq!(issue["node"], target);
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), draft);
}

#[test]
fn replay_waits_for_every_condition_that_repairs_an_upstream_argument() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("shared-target.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));

    let mut function = |name: &str, callee: Option<&Value>| {
        let parameter = session.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
        let input = session.insert(json!({"kind":"read","binding":parameter}));
        let result = callee.map_or_else(
            || input.clone(),
            |callee| session.insert(json!({"kind":"call","function":callee,"args":[input]})),
        );
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":[parameter],
            "body":body,"result":result,"returns":"i32"}));
        (function, parameter, input, body)
    };
    let (store, store_limit, _, _) = function("store", None);
    let (relay, relay_limit, relay_input, _) = function("relay", Some(&store));
    let (route, route_limit, route_input, route_body) = function("route", Some(&relay));
    let (fallback, fallback_limit, fallback_input, _) = function("fallback", Some(&relay));
    let (report, report_limit, _, report_body) = function("report", Some(&store));
    let read = session.insert(json!({"kind":"read","binding":route_limit}));
    let call = session.insert(json!({"kind":"call","function":fallback,"args":[read]}));
    let statement = session.insert(json!({"kind":"discard","value":call}));
    session.ok(
        json!({"op":"replace","id":route_body,"node":{"kind":"block","statements":[statement]}}),
    );
    session.ok(json!({"op":"set_entry","entry":report}));
    for (source, from, target, to, previous) in [
        (&report, &report_limit, &store, &store_limit, 7),
        (&route, &route_limit, &relay, &relay_limit, 7),
        (&fallback, &fallback_limit, &relay, &relay_limit, 11),
        (&relay, &relay_limit, &store, &store_limit, 7),
    ] {
        session.insert(json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Forward the selected limit","parameter_flow":{
                "sources":[{"function":source,"parameter":from}],"target_parameter":to,"previous":previous
            }}));
    }
    session.ok(json!({"op":"commit"}));

    session.ok(json!({"op":"begin","revision":1}));
    for (id, value) in [(relay_input, 7), (route_input, 7), (fallback_input, 11)] {
        session.ok(json!({"op":"replace","id":id,"node":{"kind":"i32","value":value}}));
    }
    let read = session.insert(json!({"kind":"read","binding":report_limit}));
    let call = session.insert(json!({"kind":"call","function":route,"args":[read]}));
    let statement = session.insert(json!({"kind":"discard","value":call}));
    session.ok(
        json!({"op":"replace","id":report_body,"node":{"kind":"block","statements":[statement]}}),
    );
    let repaired = session.ok(json!({"op":"enforce_parameter_flows"}));
    let repairs = repaired["parameter_flow_repairs"].as_array().unwrap();
    assert_eq!(repairs.len(), 3, "{repairs:?}");
    assert!(repairs.iter().all(|repair| repair["added_parameters"] == 0));
    session.ok(json!({"op":"commit"}));
}

#[test]
fn replay_uses_the_binding_shared_by_two_conditions_on_one_call() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("shared-binding.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let target_parameter = session.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let read = session.insert(json!({"kind":"read","binding":target_parameter}));
    let body = empty_block(&mut session);
    let target = session.insert(
        json!({"kind":"function","name":"store","params":[target_parameter],
        "body":body,"result":read,"returns":"i32"}),
    );
    let first = session.insert(json!({"kind":"parameter","name":"first","ty":"i32"}));
    let second = session.insert(json!({"kind":"parameter","name":"required","ty":"i32"}));
    let target_argument = session.insert(json!({"kind":"read","binding":second}));
    let store = session.insert(json!({"kind":"call","function":target,"args":[target_argument]}));
    let body = empty_block(&mut session);
    let mut relay_node = json!({"kind":"function","name":"relay","params":[first,second],
        "body":body,"result":store,"returns":"i32"});
    let relay = session.insert(relay_node.clone());
    let limit = session.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let args: Vec<_> = (0..2)
        .map(|_| session.insert(json!({"kind":"read","binding":limit})))
        .collect();
    let result = session.insert(json!({"kind":"call","function":relay,"args":args}));
    let body = empty_block(&mut session);
    let source = session.insert(json!({"kind":"function","name":"report","params":[limit],
        "body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":source}));
    for (function, parameter) in [(&source, &limit), (&relay, &second)] {
        session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Use the selected limit at storage","parameter_flow":{
                "sources":[{"function":function,"parameter":parameter}],
                "target_parameter":target_parameter,"previous":7
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.close();

    let added = directory.path().join("added-relay.spg.json");
    fs::copy(&project, &added).unwrap();
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":target_argument,"node":{"kind":"i32","value":7}}));
    let repaired = session.ok(json!({"op":"enforce_call_contracts"}));
    assert_eq!(repaired["parameter_flow_replay"]["target_calls"], 1);
    session.ok(json!({"op":"commit"}));
    let argument = session.ok(json!({"op":"inspect","node":target_argument}));
    assert_eq!(argument["node"], json!({"kind":"read","binding":second}));
    session.close();

    let mut session = Session::open(&added);
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":target_argument,"node":{"kind":"i32","value":7}}));
    let body = empty_block(&mut session);
    let helper = session.insert(json!({"kind":"function","name":"helper","params":[],
        "body":body,"result":store,"returns":"i32"}));
    let call = session.insert(json!({"kind":"call","function":helper,"args":[]}));
    relay_node["result"] = call.clone();
    session.ok(json!({"op":"replace","id":relay,"node":relay_node}));
    let repaired = session.ok(json!({"op":"enforce_call_contracts"}));
    assert_eq!(repaired["parameter_flow_replay"]["added_parameters"], 1);
    session.ok(json!({"op":"commit"}));
    let invocation = session.ok(json!({"op":"inspect","node":call}));
    let argument = session.ok(json!({"op":"inspect","node":invocation["node"]["args"][0]}));
    assert_eq!(argument["node"], json!({"kind":"read","binding":second}));
}

#[test]
fn cyclic_argument_flows_can_repair_a_peer_that_has_no_carrier_yet() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("recursive-flow.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let mut bindings = Vec::new();
    for (index, name) in ["route", "target", "queue", "update"]
        .into_iter()
        .enumerate()
    {
        let parameter = session.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
        let argument = session.insert(json!({"kind":"read","binding":parameter}));
        // Each function occupies five nodes. Forward references close the cycle.
        let next = ((index + 1) % 4 + 1) * 5;
        let call = session.insert(json!({"kind":"call","function":next,"args":[argument]}));
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":[parameter],
            "body":body,"result":call,"returns":"i32"}));
        bindings.push((function, parameter, argument));
    }
    for (source, target) in [(0, 1), (2, 1), (0, 3)] {
        let (source, parameter, _) = &bindings[source];
        let (target, target_parameter, _) = &bindings[target];
        session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Keep the selected value across recursive calls","parameter_flow":{
                "sources":[{"function":source,"parameter":parameter}],
                "target_parameter":target_parameter,"previous":7
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    for (_, _, argument) in [&bindings[0], &bindings[2]] {
        session.ok(json!({"op":"replace","id":argument,"node":{"kind":"i32","value":7}}));
    }
    let repaired = session.ok(json!({"op":"enforce_call_contracts"}));
    assert_eq!(
        repaired["parameter_flow_replays"].as_array().unwrap().len(),
        2
    );
    session.ok(json!({"op":"commit"}));
}

#[test]
fn cyclic_argument_flows_keep_shared_bindings_when_they_are_available() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("shared-recursive-flow.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let mut stage = |name: &str, labels: &[&str]| {
        let parameters: Vec<_> = labels
            .iter()
            .map(|label| session.insert(json!({"kind":"parameter","name":label,"ty":"i32"})))
            .collect();
        let result = session.insert(json!({"kind":"hole","ty":"i32"}));
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":parameters,
            "body":body,"result":result,"returns":"i32"}));
        (function, parameters, result)
    };
    let (source, source_params, source_result) = stage("source", &["limit"]);
    let (update, update_params, update_result) = stage("update", &["first", "second"]);
    let (route, route_params, route_result) = stage("route", &["first", "second"]);
    let (target, target_params, target_result) = stage("target", &["limit", "downstream"]);
    let (queue, queue_params, queue_result) = stage("queue", &["downstream"]);
    let read = |id| json!({"kind":"read","binding":id});
    let previous = json!({"kind":"i32","value":7});
    let mut connect = |result: Value, callee: &Value, args: Vec<Value>| {
        let arguments: Vec<_> = args.into_iter().map(|node| session.insert(node)).collect();
        session.ok(json!({"op":"replace","id":result,"node":{"kind":"call","function":callee,"args":arguments}}));
        arguments
    };
    connect(
        source_result,
        &update,
        vec![read(&source_params[0]), previous.clone()],
    );
    connect(
        update_result,
        &route,
        vec![read(&update_params[0]), read(&update_params[0])],
    );
    let selected = connect(
        route_result,
        &target,
        vec![read(&route_params[1]), read(&route_params[1])],
    );
    connect(target_result, &queue, vec![read(&target_params[1])]);
    let returned = connect(
        queue_result,
        &update,
        vec![previous.clone(), read(&queue_params[0])],
    );
    session.ok(json!({"op":"set_entry","entry":source}));
    for (source, parameter, target, target_parameter) in [
        (&source, &source_params[0], &target, &target_params[0]),
        (&route, &route_params[1], &target, &target_params[0]),
        (&route, &route_params[1], &update, &update_params[1]),
    ] {
        session.insert(json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Keep the selected value across recursive calls","parameter_flow":{
                "sources":[{"function":source,"parameter":parameter}],"target_parameter":target_parameter,"previous":7
            }}));
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    for argument in [&selected[0], &returned[1]] {
        session.ok(json!({"op":"replace","id":argument,"node":previous}));
    }
    session.ok(json!({"op":"enforce_call_contracts"}));
    session.ok(json!({"op":"commit"}));
    let observed = session.ok(json!({"op":"inspect","node":selected[0]}));
    assert_eq!(observed["node"], read(&route_params[1]));
}

#[test]
fn held_argument_flows_choose_joint_bindings_across_different_targets() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("joint-holes.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let mut stage = |name: &str, labels: &[&str]| {
        let parameters: Vec<_> = labels
            .iter()
            .map(|label| session.insert(json!({"kind":"parameter","name":label,"ty":"i32"})))
            .collect();
        let result = session.insert(json!({"kind":"hole","ty":"i32"}));
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":parameters,
            "body":body,"result":result,"returns":"i32"}));
        (function, parameters, result, body)
    };
    let (one, one_params, one_result, _) = stage("first_target", &["value"]);
    let (two, two_params, two_result, _) = stage("second_target", &["value"]);
    let (relay, relay_params, relay_result, _) = stage("relay", &["first", "second"]);
    let (intermediate, intermediate_params, intermediate_result, _) = stage("middle", &["limit"]);
    let (entry, entry_params, entry_result, entry_body) = stage("entry", &["limit"]);
    let read = |id| json!({"kind":"read","binding":id});
    for (result, parameter) in [(&one_result, &one_params[0]), (&two_result, &two_params[0])] {
        session.ok(json!({"op":"replace","id":result,"node":read(parameter)}));
    }
    let first_argument = session.insert(read(&relay_params[0]));
    let first_call = session.insert(json!({"kind":"call","function":one,"args":[first_argument]}));
    let other_argument = session.insert(read(&relay_params[0]));
    let second_call = session.insert(json!({"kind":"call","function":two,"args":[other_argument]}));
    session.ok(json!({"op":"replace","id":relay_result,"node":{"kind":"binary","op":"add","left":first_call,"right":second_call}}));
    let through_middle: Vec<_> = (0..2)
        .map(|_| session.insert(read(&intermediate_params[0])))
        .collect();
    session.ok(json!({"op":"replace","id":intermediate_result,"node":{"kind":"call","function":relay,"args":through_middle}}));
    let initial = session.insert(read(&entry_params[0]));
    session.ok(json!({"op":"replace","id":entry_result,"node":{"kind":"call","function":intermediate,"args":[initial]}}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    for (source, parameter, target, target_parameter) in [
        (&entry, &entry_params[0], &one, &one_params[0]),
        (&intermediate, &intermediate_params[0], &two, &two_params[0]),
    ] {
        session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Forward the scoped setting","parameter_flow":{
                "sources":[{"function":source,"parameter":parameter}],
                "target_parameter":target_parameter,"previous":7
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.close();
    for (filename, before, new_relay) in [
        (
            "direct-hole.spg.json",
            json!({"kind":"hole","ty":"i32"}),
            false,
        ),
        (
            "direct-default.spg.json",
            json!({"kind":"i32","value":7}),
            false,
        ),
        ("new-relay.spg.json", json!({"kind":"i32","value":7}), true),
    ] {
        let edited = dir.path().join(filename);
        fs::copy(&path, &edited).unwrap();
        let mut session = Session::open(&edited);
        session.ok(json!({"op":"begin","revision":1}));
        let hole = json!({"kind":"hole","ty":"i32"});
        if new_relay {
            let argument = session.insert(before);
            let result = session.insert(json!({"kind":"call","function":one,"args":[argument]}));
            let body = empty_block(&mut session);
            let function = session.insert(json!({"kind":"function","name":"new_relay",
                "params":[],"body":body,"returns":"i32","result":result}));
            session.ok(json!({"op":"replace","id":first_call,
                "node":{"kind":"call","function":function,"args":[]}}));
            session.ok(json!({"op":"remove","id":first_argument}));
        } else {
            session.ok(json!({"op":"replace","id":first_argument,"node":before}));
        }
        let explicit = session.insert(hole.clone());
        let fallback = session.insert(hole);
        let call =
            session.insert(json!({"kind":"call","function":relay,"args":[fallback,explicit]}));
        let discard = session.insert(json!({"kind":"discard","value":call}));
        session.ok(
            json!({"op":"replace","id":entry_body,"node":{"kind":"block","statements":[discard]}}),
        );
        session.ok(json!({"op":"replace","id":explicit,"node":{"kind":"i32","value":99}}));
        let incompatible = session.ok(json!({"op":"inspect","view":"draft"}));
        let refused = session.ask(json!({"op":"enforce_call_contracts"}));
        assert!(
            diagnostic(&refused, "parameter_flow_no_carrier"),
            "{refused}"
        );
        assert_eq!(
            session.ok(json!({"op":"inspect","view":"draft"})),
            incompatible
        );
        session.ok(json!({"op":"replace","id":explicit,"node":{"kind":"hole","ty":"i32"}}));
        session.ok(json!({"op":"enforce_call_contracts"}));
        session.ok(json!({"op":"commit"}));
        let selected = if new_relay {
            session.ok(json!({"op":"inspect","node":first_call}))["node"]["args"][0].clone()
        } else {
            first_argument.clone()
        };
        for (argument, expected) in [
            (selected, read(&relay_params[1])),
            (explicit, read(&entry_params[0])),
            (fallback, json!({"kind":"i32","value":7})),
        ] {
            assert_eq!(
                session.ok(json!({"op":"inspect","node":argument}))["node"],
                expected
            );
        }
    }
}

#[test]
fn a_directly_governed_hole_can_establish_another_flows_relay_binding() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("upstream-hole.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let nodes = [
        // 1–4: target(t) returns t.
        json!({"kind":"parameter","name":"limit","ty":"i32"}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"target","params":[1],"body":3,"result":2,"returns":"i32"}),
        // 5–10: relay(first, second) originally forwards first.
        json!({"kind":"parameter","name":"first","ty":"i32"}),
        json!({"kind":"parameter","name":"second","ty":"i32"}),
        json!({"kind":"read","binding":5}),
        json!({"kind":"call","function":4,"args":[7]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"relay","params":[5,6],"body":9,"result":8,"returns":"i32"}),
        // 11–17: caller(first, second) forwards both inputs to the relay.
        json!({"kind":"parameter","name":"first","ty":"i32"}),
        json!({"kind":"parameter","name":"second","ty":"i32"}),
        json!({"kind":"read","binding":11}),
        json!({"kind":"read","binding":12}),
        json!({"kind":"call","function":10,"args":[13,14]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"caller","params":[11,12],"body":16,"result":15,"returns":"i32"}),
        // 18–23: entry selects the first argument and supplies a distinct second value.
        json!({"kind":"parameter","name":"limit","ty":"i32"}),
        json!({"kind":"read","binding":18}),
        json!({"kind":"i32","value":99}),
        json!({"kind":"call","function":17,"args":[19,20]}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"entry","params":[18],"body":22,"result":21,"returns":"i32"}),
    ];
    for node in nodes {
        session.insert(node);
    }
    session.ok(json!({"op":"set_entry","entry":23}));
    for (source, parameter, target, target_parameter) in [(23, 18, 4, 1), (17, 12, 10, 6)] {
        session.insert(json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Forward the selected input","parameter_flow":{
                "sources":[{"function":source,"parameter":parameter}],"target_parameter":target_parameter,"previous":7
            }}));
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    for (id, node) in [
        (20, json!({"kind":"read","binding":18})),
        (14, json!({"kind":"hole","ty":"i32"})),
        (7, json!({"kind":"read","binding":6})),
    ] {
        session.ok(json!({"op":"replace","id":id,"node":node}));
    }
    session.ok(json!({"op":"enforce_call_contracts"}));
    session.ok(json!({"op":"commit"}));
    assert_eq!(
        session.ok(json!({"op":"inspect","node":14}))["node"],
        json!({"kind":"read","binding":12})
    );
    assert_eq!(
        session.ok(json!({"op":"inspect","node":7}))["node"],
        json!({"kind":"read","binding":6})
    );
}

#[test]
fn hole_completion_checks_relays_before_another_explicit_source() {
    let directory = tempfile::tempdir().unwrap();
    let project = directory.path().join("checked-holes.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let mut stage = |name: &str, labels: &[&str]| {
        let parameters: Vec<_> = labels
            .iter()
            .map(|label| session.insert(json!({"kind":"parameter","name":label,"ty":"i32"})))
            .collect();
        let result = session.insert(json!({"kind":"hole","ty":"i32"}));
        let body = empty_block(&mut session);
        let function = session.insert(json!({"kind":"function","name":name,"params":parameters,
            "body":body,"result":result,"returns":"i32"}));
        (function, parameters, result)
    };
    let (left, left_params, left_result) = stage("first_target", &["value"]);
    let (right, right_params, right_result) = stage("second_target", &["value"]);
    let (second_source, second_source_params, second_source_result) = stage("reset", &["value"]);
    let (relay, relay_params, relay_result) = stage("relay", &["value"]);
    let (middle, middle_params, middle_result) = stage("middle", &["first", "second"]);
    let (entry, entry_params, entry_result) = stage("entry", &["value"]);
    let read = |id: &Value| json!({"kind":"read","binding":id});
    for (result, parameter) in [
        (left_result, &left_params[0]),
        (right_result, &right_params[0]),
    ] {
        session.ok(json!({"op":"replace","id":result,"node":read(parameter)}));
    }
    let forwarded = session.insert(read(&second_source_params[0]));
    session.ok(json!({"op":"replace","id":second_source_result,"node":{"kind":"call","function":right,"args":[forwarded]}}));
    let one = session.insert(read(&relay_params[0]));
    let two = session.insert(read(&relay_params[0]));
    let first_call = session.insert(json!({"kind":"call","function":left,"args":[one]}));
    let second_call = session.insert(json!({"kind":"call","function":second_source,"args":[two]}));
    session.ok(json!({"op":"replace","id":relay_result,"node":{"kind":"binary","op":"add","left":first_call,"right":second_call}}));
    let shared = session.insert(read(&middle_params[1]));
    session.ok(json!({"op":"replace","id":middle_result,"node":{"kind":"call","function":relay,"args":[shared]}}));
    let args: Vec<_> = (0..2)
        .map(|_| session.insert(read(&entry_params[0])))
        .collect();
    session.ok(json!({"op":"replace","id":entry_result,"node":{"kind":"call","function":middle,"args":args}}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    for (target, parameter, sources) in [
        (
            &left,
            &left_params[0],
            vec![json!({"function":entry,"parameter":entry_params[0]})],
        ),
        (
            &right,
            &right_params[0],
            vec![
                json!({"function":middle,"parameter":middle_params[1]}),
                json!({"function":second_source,"parameter":second_source_params[0]}),
            ],
        ),
    ] {
        session.insert(
            json!({"kind":"requirement","retained":true,"targets":[target],
            "statement":"Forward the selected value until the next source","parameter_flow":{
                "sources":sources,"target_parameter":parameter,"previous":7
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    // The first flow has many independent calls where either parameter works.
    // They need no search to narrow the shared relay input to the other flow's source.
    let sibling_params: Vec<_> = ["first", "second"]
        .iter()
        .map(|name| session.insert(json!({"kind":"parameter","name":name,"ty":"i32"})))
        .collect();
    let statements: Vec<_> = (0..129)
        .map(|_| {
            let input = session.insert(json!({"kind":"hole","ty":"i32"}));
            let call = session.insert(json!({"kind":"call","function":left,"args":[input]}));
            session.insert(json!({"kind":"discard","value":call}))
        })
        .collect();
    let body = session.insert(json!({"kind":"block","statements":statements}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let sibling = session.insert(
        json!({"kind":"function","name":"sibling","params":sibling_params,
        "body":body,"returns":"i32","result":result}),
    );
    let args: Vec<_> = (0..2)
        .map(|_| session.insert(read(&entry_params[0])))
        .collect();
    let call = session.insert(json!({"kind":"call","function":sibling,"args":args}));
    let discard = session.insert(json!({"kind":"discard","value":call}));
    let entry_node = session.ok(json!({"op":"inspect","node":entry}));
    session.ok(json!({"op":"replace","id":entry_node["node"]["body"],
        "node":{"kind":"block","statements":[discard]}}));
    let new_argument = session.insert(json!({"kind":"hole","ty":"i32"}));
    session.ok(json!({"op":"replace","id":middle_result,
        "node":{"kind":"call","function":relay,"args":[new_argument]}}));
    session.ok(json!({"op":"remove","id":shared}));
    session.ok(json!({"op":"enforce_call_contracts"}));
    session.ok(json!({"op":"commit"}));
    assert_eq!(
        session.ok(json!({"op":"inspect","node":new_argument}))["node"],
        read(&middle_params[1])
    );

    session.ok(json!({"op":"begin","revision":2}));
    let fixed = session.insert(json!({"kind":"i32","value":99}));
    let result = session.insert(json!({"kind":"call","function":second_source,"args":[fixed]}));
    let unused = session.insert(json!({"kind":"parameter","name":"unused","ty":"i32"}));
    let body = empty_block(&mut session);
    let dormant = session.insert(json!({"kind":"function","name":"dormant","params":[unused],
        "body":body,"returns":"i32","result":result}));
    let dormant_argument = session.insert(read(&middle_params[1]));
    let call = session.insert(json!({"kind":"call","function":dormant,"args":[dormant_argument]}));
    let discard = session.insert(json!({"kind":"discard","value":call}));
    let middle_node = session.ok(json!({"op":"inspect","node":middle}));
    session.ok(json!({"op":"replace","id":middle_node["node"]["body"],
        "node":{"kind":"block","statements":[discard]}}));
    session.ok(json!({"op":"commit"}));

    session.ok(json!({"op":"begin","revision":3}));
    session.ok(json!({"op":"replace","id":dormant_argument,"node":{"kind":"hole","ty":"i32"}}));
    let draft = session.ok(json!({"op":"inspect","view":"draft"}));
    let denied = session.ask(json!({"op":"enforce_call_contracts"}));
    assert!(
        denied.get("diagnostics").is_some() && diagnostic(&denied, "parameter_flow_no_carrier"),
        "{denied}"
    );
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), draft);
}

#[test]
fn retained_c_forwarding_protects_the_binding_and_the_first_argument() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("binding.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits: Vec<_> = [
        json!({"kind":"parameter","name":"left","ty":"i32"}),
        json!({"kind":"parameter","name":"right","ty":"i32"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"read","binding":2}),
        json!({"kind":"binary","op":"subtract","left":4,"right":5}),
        json!({"kind":"function","name":"difference","params":[1,2],"body":3,"result":6,"returns":"i32"}),
        json!({"kind":"parameter","name":"other","ty":"i32"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":99}),
        json!({"kind":"function","name":"unrelated","params":[8],"body":9,"result":10,"returns":"i32"}),
        json!({"kind":"parameter","name":"pending","ty":"i32"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"hole","ty":"i32"}),
        json!({"kind":"function","name":"pending_wrapper","params":[12],"body":13,"result":14,"returns":"i32"}),
        json!({"kind":"module","name":"api","functions":[7,11,15],"exports":[7,11,15]}),
        json!({"kind":"c_export","symbol":"difference","function":7,"arity":2}),
    ].into_iter().map(insert).collect();
    let (error, initial) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!error, "{initial}");
    let (error, bound) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"bind_c_argument","symbol":"difference","variant":"from_fixed_left","argument":0,"value":-4,
             "retain_delegation":"Keep the first argument and forward the caller's second argument"}
        ]}),
    );
    assert!(!error, "{bound}");
    let boundary = bound["inserted"][0]["id"].clone();
    let requirement = bound["refactorings"][0]["delegation_requirement"].clone();
    let old_bytes = fs::read(&path).unwrap();
    let state: Value = serde_json::from_slice(&old_bytes).unwrap();
    let select = |id: &Value| &state["nodes"][id.as_u64().unwrap().to_string()];
    let export = select(&boundary);
    let wrapper = select(&export["function"]);
    let call = select(&wrapper["result"]);
    let fixed = &call["args"][0];
    assert_eq!(select(fixed)["value"], -4);
    let rule = select(&requirement);
    assert_eq!(rule["targets"], json!([boundary]));
    assert_eq!(
        rule["delegation"],
        json!({"function":7,"argument":0,"value":-4})
    );
    for (implementation, code) in [(11, "delegation_mismatch"), (15, "delegation_reopened")] {
        let mut changed = export.clone();
        changed["function"] = json!(implementation);
        let (error, receipt) = tool(
            &mut session,
            "apply",
            json!({"revision":2,"edits":[
                {"op":"replace","id":boundary,"node":changed}
            ]}),
        );
        assert!(error && diagnostic(&receipt, code), "{receipt}");
        assert_eq!(receipt["diagnostics"][0]["node"], requirement);
        assert_eq!(fs::read(&path).unwrap(), old_bytes);
    }
    let mut changed = export.clone();
    changed["function"] = json!(15);
    let (error, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":boundary,"node":changed},
            {"op":"enforce_parameter_flows"}
        ]}),
    );
    assert!(
        error && diagnostic(&receipt, "delegation_reopened"),
        "{receipt}"
    );
    assert_eq!(receipt["diagnostics"][0]["edit"], 1);
    assert_eq!(fs::read(&path).unwrap(), old_bytes);
    let (error, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":fixed,"node":{"kind":"i32","value":-5}}
        ]}),
    );
    assert!(
        error && diagnostic(&receipt, "delegation_mismatch"),
        "{receipt}"
    );
    assert_eq!(fs::read(&path).unwrap(), old_bytes);

    let first = state["next_id"].as_u64().unwrap();
    let parameter = &wrapper["params"][0];
    let computed = vec![
        insert(json!({"kind":"i32","value":i32::MAX})),
        insert(json!({"kind":"i32","value":i32::MAX - 2})),
        insert(json!({"kind":"binary","op":"add","left":first,"right":first+1})),
        insert(json!({"kind":"let","name":"preset","ty":"i32","value":first+2})),
        insert(json!({"kind":"read","binding":parameter})),
        insert(json!({"kind":"i32","value":0})),
        insert(json!({"kind":"binary","op":"subtract","left":first+4,"right":first+5})),
        insert(json!({"kind":"let","name":"unchanged","ty":"i32","value":first+6})),
        json!({"op":"replace","id":wrapper["body"],"node":{"kind":"block","statements":[first+3,first+7]}}),
        json!({"op":"replace","id":fixed,"node":{"kind":"read","binding":first+3}}),
        json!({"op":"replace","id":call["args"][1],"node":{"kind":"read","binding":first+7}}),
    ];
    let (error, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":computed}),
    );
    assert!(!error, "{receipt}");
    let approved = fs::read(&path).unwrap();
    for edit in [
        json!({"op":"replace","id":first+1,"node":{"kind":"i32","value":i32::MAX-3}}),
        json!({"op":"replace","id":first+5,"node":{"kind":"i32","value":1}}),
    ] {
        let (error, receipt) = tool(&mut session, "apply", json!({"revision":3,"edits":[edit]}));
        assert!(
            error && diagnostic(&receipt, "delegation_mismatch"),
            "{receipt}"
        );
        assert_eq!(fs::read(&path).unwrap(), approved);
    }
    let (error, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":[
            insert(json!({"kind":"i32","value":-4})),
            insert(json!({"kind":"set","binding":first+3,"value":first+8})),
            {"op":"replace","id":wrapper["body"],"node":{"kind":"block","statements":[first+3,first+7,first+9]}}
        ]}),
    );
    assert!(
        error && diagnostic(&receipt, "delegation_mismatch"),
        "{receipt}"
    );
    assert_eq!(fs::read(&path).unwrap(), approved);
}

#[test]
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
fn extract_parameter_updates_two_hundred_calls_in_one_verified_edit() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("many.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let literal = seed.insert(json!({"kind":"i32","value":1}));
    let empty = seed.insert(json!({"kind":"block","statements":[]}));
    let function = seed.insert(json!({"kind":"function","name":"weight","params":[],"returns":"i32","body":empty,"result":literal}));
    let calls: Vec<_> = (0..200)
        .map(|_| seed.insert(json!({"kind":"call","function":function,"args":[]})))
        .collect();
    let mut values = calls.clone();
    while values.len() > 1 {
        values = values
            .chunks(2)
            .map(|pair| match pair {
                [left, right] => {
                    seed.insert(json!({"kind":"binary","op":"add","left":left,"right":right}))
                }
                [only] => only.clone(),
                _ => unreachable!(),
            })
            .collect();
    }
    let body = seed.insert(json!({"kind":"block","statements":[]}));
    let main = entry(&mut seed, body, values[0].clone());
    seed.insert(json!({"kind":"requirement","statement":"sum every call","targets":[main],"retained":true,"exit_code":200}));
    seed.ok(json!({"op":"commit"}));
    let before = seed.ok(json!({"op":"inspect"}));
    seed.close();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let edit =
        json!({"op":"extract_parameter","function":function,"literal":literal,"name":"weight"});
    for (bad, code) in [
        (json!({ "function":main }), "external_signature"),
        (json!({ "literal":calls[0] }), "expected_literal"),
        (json!({ "name":" " }), "empty_name"),
    ] {
        let mut invalid = edit.clone();
        invalid
            .as_object_mut()
            .unwrap()
            .extend(bad.as_object().unwrap().clone());
        let (failed, result) = tool(&mut mcp, "apply", json!({"revision":1,"edits":[invalid]}));
        assert!(failed && diagnostic(&result, code), "{result}");
    }
    let (failed, result) = tool(
        &mut mcp,
        "deliver",
        json!({"revision":1,"output":"invalid","call_policy":{"function":function,"argument":0,"value":2},"edits":[edit]}),
    );
    assert!(
        failed && diagnostic(&result, "call_policy_failed"),
        "{result}"
    );
    assert_eq!(
        result["diagnostics"][0]["call_policy"],
        json!({"checked_calls":200,"failed_calls":200})
    );
    assert_eq!(result["diagnostics"].as_array().unwrap().len(), 9);
    assert!(!dir.path().join("invalid").exists());
    let (failed, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"call_policy":{"function":function,"argument":0,"value":1},"edits":[edit]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(result["checked_calls"], 200);
    assert_eq!(result["revision"], 2);
    assert_eq!(
        result["refactorings"],
        json!([{"edit":0,"parameter":before["next_id"],"updated_calls":200}])
    );
    mcp.close();
    let mut opened = Session::open(&path);
    let after = opened.ok(json!({"op":"inspect"}));
    let nodes = &after["nodes"];
    assert_eq!(
        nodes[function.to_string()]["params"],
        json!([before["next_id"]])
    );
    assert_eq!(
        nodes[literal.to_string()],
        json!({"kind":"read","binding":before["next_id"]})
    );
    let mut arguments = std::collections::BTreeSet::new();
    for call in calls {
        let arg = nodes[call.to_string()]["args"][0].as_u64().unwrap();
        assert!(arguments.insert(arg));
        assert_eq!(nodes[arg.to_string()], json!({"kind":"i32","value":1}));
    }
    assert_eq!(
        after["next_id"].as_u64().unwrap() - before["next_id"].as_u64().unwrap(),
        201
    );
    for id in before["nodes"].as_object().unwrap().keys() {
        let n = &before["nodes"][id];
        if n["kind"] != "call" && id != &function.to_string() && id != &literal.to_string() {
            assert_eq!(&nodes[id], n);
        }
    }
}

#[test]
fn signature_extraction_preserves_drafts_on_refusal_and_updates_recursive_calls() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("recursive.spg.json");
    let graph = json!({"format":1,"revision":0,"next_id":10,"entry":null,"nodes":{
        "1":{"kind":"bool","value":true},
        "2":{"kind":"block","statements":[]},
        "3":{"kind":"function","name":"flag","params":[],"returns":"bool","body":2,"result":5},
        "4":{"kind":"call","function":3,"args":[]},
        "5":{"kind":"binary","op":"and","left":1,"right":4},
        "6":{"kind":"bool","value":true},
        "7":{"kind":"block","statements":[]},
        "8":{"kind":"function","name":"other","params":[],"returns":"bool","body":7,"result":6},
        "9":{"kind":"module","name":"api","functions":[3],"exports":[3]}
    }});
    let extract = json!({"op":"extract_parameter","function":3,"literal":1,"name":"flag"});
    fs::write(&path, serde_json::to_vec(&graph).unwrap()).unwrap();
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    assert!(diagnostic(
        &session.ask(extract.clone()),
        "external_signature"
    ));
    session.ok(json!({"op":"replace","id":9,"node":{"kind":"module","name":"api","functions":[3],"exports":[]}}));
    let snapshot = session.ok(json!({"op":"inspect","view":"draft"}));
    let outside = json!({"op":"extract_parameter","function":3,"literal":6,"name":"flag"});
    assert!(diagnostic(
        &session.ask(outside),
        "literal_outside_function"
    ));
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), snapshot);
    let mut by_value = extract.clone();
    by_value["literal"] = json!({"value": 1});
    assert!(diagnostic(
        &session.ask(by_value.clone()),
        "literal_not_found"
    ));
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), snapshot);
    by_value["literal"] = json!({"value": true});
    assert_eq!(
        session.ok(by_value),
        json!({"parameter":10,"updated_calls":1})
    );
    assert_eq!(
        session.ok(json!({"op":"commit","call_policy":{"function":3,"argument":0,"value":true}}))["checked_calls"],
        1
    );
    let saved = session.ok(json!({"op":"inspect"}));
    assert_eq!(saved["nodes"]["4"]["args"], json!([11]));
    assert_eq!(saved["nodes"]["10"]["ty"], "bool");
    assert_eq!(saved["nodes"]["11"], graph["nodes"]["1"]);
    assert_eq!(saved["nodes"]["6"], graph["nodes"]["6"]);
    session.close();

    let mut full = snapshot;
    full["next_id"] = json!(u32::MAX - 1);
    fs::write(&path, serde_json::to_vec(&full).unwrap()).unwrap();
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    assert!(diagnostic(&session.ask(extract), "id_exhausted"));
    assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), full);
}

#[test]
fn library_call_policy_checks_all_call_sites_before_publishing() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("library.spg.json");
    let graph = json!({"format":1,"revision":0,"next_id":13,"entry":null,"nodes":{
        "1":{"kind":"parameter","name":"delta","ty":"i32"},
        "2":{"kind":"block","statements":[]},
        "3":{"kind":"read","binding":1},
        "4":{"kind":"function","name":"fee","params":[1],"returns":"i32","body":2,"result":3},
        "5":{"kind":"i32","value":3},
        "6":{"kind":"call","function":4,"args":[5]},
        "7":{"kind":"block","statements":[]},
        "8":{"kind":"function","name":"first","params":[],"returns":"i32","body":7,"result":6},
        "9":{"kind":"i32","value":3},
        "10":{"kind":"call","function":4,"args":[9]},
        "11":{"kind":"block","statements":[]},
        "12":{"kind":"function","name":"last","params":[],"returns":"i32","body":11,"result":10}
    }});
    fs::write(&path, serde_json::to_vec(&graph).unwrap()).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let edit = json!({"op":"replace","id":9,"node":{"kind":"i32","value":-2}});
    let uniform = json!({"function":4,"argument":0,"value":3});
    let mut policy = uniform.clone();
    policy["exceptions"] = json!([{"caller":12,"value":-2}]);
    let (failed, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"call_policy":uniform,"edits":[edit]}),
    );
    assert!(
        failed && diagnostic(&result, "call_literal_mismatch"),
        "{result}"
    );
    assert_eq!(result["diagnostics"][1]["node"], 9);
    assert_eq!(
        result["diagnostics"][0]["call_policy"],
        json!({"checked_calls":2,"failed_calls":1})
    );
    assert_eq!(
        result["diagnostics"][1]["call_policy"],
        json!({"call":10,"caller":12})
    );
    let (failed, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"call_policy":policy,"edits":[edit]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(result["checked_calls"], 2);
    mcp.close();

    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":1}));
    let snapshot = session.ok(json!({"op":"inspect","view":"draft"}));
    for (fields, reason) in [
        (json!({"function":9}), "expected_function"),
        (json!({"argument":1}), "missing_argument"),
        (json!({"value":true}), "policy_type_mismatch"),
        (
            json!({"exceptions":[{"caller":4,"value":-2}]}),
            "missing_caller",
        ),
        (
            json!({"exceptions":[{"caller":12,"value":-2},{"caller":12,"value":3}]}),
            "duplicate_caller",
        ),
    ] {
        let mut invalid = policy.clone();
        invalid
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        assert!(diagnostic(
            &session.ask(json!({"op":"commit","call_policy":invalid})),
            reason
        ));
        assert_eq!(session.ok(json!({"op":"inspect","view":"draft"})), snapshot);
    }
    session.ok(json!({"op":"replace","id":9,"node":{"kind":"hole","ty":"i32"}}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","call_policy":policy})),
        "call_literal_unknown"
    ));
    session.ok(json!({"op":"replace","id":10,"node":{"kind":"i32","value":-2}}));
    session.ok(json!({"op":"remove","id":9}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","call_policy":uniform})),
        "call_sites_changed"
    ));
    session.ok(json!({"op":"rollback"}));
    assert_eq!(session.ok(json!({"op":"inspect"})), snapshot);
    session.ok(json!({"op":"begin","revision":1}));
    for (function, call) in [(8, 10), (12, 6)] {
        let mut moved = snapshot["nodes"][function.to_string()].clone();
        moved["result"] = json!(call);
        session.ok(json!({"op":"replace","id":function,"node":moved}));
    }
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","call_policy":policy})),
        "call_sites_changed"
    ));
    session.ok(json!({"op":"rollback"}));
    session.ok(json!({"op":"begin","revision":1}));
    let mut no_callers = snapshot["nodes"]["8"].clone();
    no_callers["params"] =
        json!([session.insert(json!({"kind":"parameter","name":"unused","ty":"bool"}))]);
    session.ok(json!({"op":"replace","id":8,"node":no_callers}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","call_policy":{"function":8,"argument":0,"value":true}})),
        "no_prior_calls"
    ));
}

#[test]
fn audited_public_recursion_uses_the_original_caller_module_and_typed_default() {
    let temp = tempfile::tempdir().unwrap();
    for selected in [false, true] {
        let path = temp.path().join(format!("{selected}.spg.json"));
        let mut session = Session::open(&path);
        session.ok(json!({"op":"begin","revision":0}));
        let flag = session.insert(json!({"kind":"bool","value":false}));
        let recursion = session.insert(json!({"kind":"call","function":5,"args":[]}));
        let expr =
            session.insert(json!({"kind":"binary","op":"and","left":flag,"right":recursion}));
        let block = empty_block(&mut session);
        let old = session.insert(json!({"kind":"function","name":"loop","params":[],"body":block,"result":expr,"returns":"bool"}));
        session.insert(json!({"kind":"module","name":"m","functions":[old],"exports":[old]}));
        session.ok(json!({"op":"commit"}));
        session.ok(json!({"op":"begin","revision":1}));
        let mut policy = json!({"function":old,"literal":{"value":false},"name":"flag","variant":"with_flag",
            "caller_modules":if selected {json!(["m"])} else {json!([])}});
        let mut edit = policy.clone();
        edit["op"] = json!("introduce_variant");
        let new = session.ok(edit)["variant"].clone();
        policy["function"] = json!({"module":"m","name":"loop"});
        let receipt = session.ok(json!({"op":"commit","public_migration":policy}));
        let checked = &receipt["verified_migration"];
        assert_eq!(checked["migrated_calls"], usize::from(selected));
        assert_eq!(checked["preserved_calls"], usize::from(!selected));
        assert_eq!(checked["default"], false);
        let graph = session.ok(json!({"op":"inspect"}));
        assert_eq!(
            graph["nodes"][recursion.to_string()]["function"],
            if selected { new } else { old }
        );
    }
}

#[test]
fn published_variant_preserves_public_bindings_and_migrates_only_selected_modules() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("public.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let param = seed.insert(json!({"kind":"parameter","ty":"i32","name":"n"}));
    let read = seed.insert(json!({"kind":"read","binding":param}));
    let literal = seed.insert(json!({"kind":"i32","value":3}));
    let result = seed.insert(json!({"kind":"binary","op":"add","left":read,"right":literal}));
    let body = empty_block(&mut seed);
    let fee = seed.insert(json!({"kind":"function","name":"fee","params":[param],"returns":"i32","body":body,"result":result}));
    let rates =
        seed.insert(json!({"kind":"module","name":"rates","functions":[fee],"exports":[fee]}));
    let mut calls = Vec::new();
    let mut modules = Vec::new();
    for name in ["managed", "independent", "top"] {
        let n = seed.insert(json!({"kind":"i32","value":17}));
        let call = seed.insert(json!({"kind":"call","function":fee,"args":[n]}));
        let block = empty_block(&mut seed);
        let caller = seed.insert(json!({"kind":"function","name":name,"params":[],"body":block,"result":call,"returns":"i32"}));
        if name != "top" {
            modules.push(seed.insert(
                json!({"kind":"module","name":name,"functions":[caller],"exports":[caller]}),
            ));
        }
        calls.push(call);
    }
    seed.ok(json!({"op":"set_entry","entry":fee}));
    let requirement = seed.insert(json!({"kind":"requirement","statement":"old caller keeps its fee","targets":[fee,param,result],"retained":true,"inputs":[17],"exit_code":20}));
    seed.ok(json!({"op":"commit"}));
    seed.ok(json!({"op":"begin","revision":1}));
    let edit = json!({"op":"introduce_variant","function":fee,"literal":literal,"name":"delta","variant":"adjustable","caller_modules":[modules[0]]});
    let draft = seed.ok(json!({"op":"inspect","view":"draft"}));
    for (field, value, code) in [
        (
            "caller_modules",
            json!([modules[0], modules[0]]),
            "invalid_caller_module",
        ),
        ("caller_modules", json!([fee]), "invalid_caller_module"),
        ("variant", json!("fee"), "invalid_variant_name"),
        ("name", json!("n"), "duplicate_parameter"),
        (
            "literal",
            draft["nodes"][calls[0].to_string()]["args"][0].clone(),
            "literal_outside_function",
        ),
    ] {
        let mut invalid = edit.clone();
        invalid[field] = value;
        assert!(diagnostic(&seed.ask(invalid), code));
        assert_eq!(seed.ok(json!({"op":"inspect","view":"draft"})), draft);
    }
    let mut by_value = edit.clone();
    by_value["literal"] = json!({"value":3});
    by_value["function"] = json!({"module":"rates","name":"fee"});
    by_value["caller_modules"] = json!(["managed"]);
    for (field, value, code) in [
        (
            "function",
            json!({"module":"missing","name":"fee"}),
            "name_not_found",
        ),
        (
            "function",
            json!({"module":rates,"name":"missing"}),
            "name_not_found",
        ),
        (
            "function",
            json!({"module":fee,"name":"fee"}),
            "invalid_module",
        ),
        ("caller_modules", json!(["Managed"]), "name_not_found"),
        (
            "caller_modules",
            json!([modules[0], "managed"]),
            "invalid_caller_module",
        ),
    ] {
        let mut invalid = by_value.clone();
        invalid[field] = value;
        assert!(diagnostic(&seed.ask(invalid), code));
        assert_eq!(seed.ok(json!({"op":"inspect","view":"draft"})), draft);
    }
    let shadow = seed.insert(json!({"kind":"module","name":"rates","functions":[],"exports":[]}));
    let refused = seed.ask(by_value.clone());
    assert!(diagnostic(&refused, "ambiguous_name"));
    let candidates: Vec<_> = refused["diagnostics"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|d| d["code"] == "name_candidate")
        .map(|d| &d["node"])
        .collect();
    assert_eq!(candidates, [&rates, &shadow]);
    let mut disambiguated = by_value.clone();
    disambiguated["function"]["module"] = rates.clone();
    seed.ok(disambiguated);
    seed.ok(json!({"op":"rollback"}));
    seed.ok(json!({"op":"begin","revision":1}));
    let other = &draft["nodes"][modules[0].to_string()]["functions"][0];
    let mut homonym = draft["nodes"][other.to_string()].clone();
    homonym["name"] = json!("fee");
    seed.ok(json!({"op":"replace","id":other,"node":homonym}));
    seed.ok(json!({"op":"replace","id":modules[0],"node":{"kind":"module","name":"managed","functions":[],"exports":[]}}));
    seed.ok(json!({"op":"replace","id":rates,"node":{"kind":"module","name":"rates","functions":[fee,other],"exports":[fee]}}));
    assert!(diagnostic(&seed.ask(by_value.clone()), "ambiguous_name"));
    seed.ok(json!({"op":"rollback"}));
    seed.ok(json!({"op":"begin","revision":1}));
    seed.ok(json!({"op":"replace","id":read,"node":{"kind":"i32","value":3}}));
    let ambiguous = seed.ok(json!({"op":"inspect","view":"draft"}));
    let refused = seed.ask(by_value.clone());
    assert!(diagnostic(&refused, "ambiguous_literal"));
    let mut candidates: Vec<_> = refused["diagnostics"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|d| d["code"] == "literal_candidate")
        .map(|d| d["node"].as_u64().unwrap())
        .collect();
    candidates.sort_unstable();
    assert_eq!(
        candidates,
        [read.as_u64().unwrap(), literal.as_u64().unwrap()]
    );
    assert_eq!(seed.ok(json!({"op":"inspect","view":"draft"})), ambiguous);
    seed.ok(json!({"op":"replace","id":read,"node":draft["nodes"][read.to_string()]}));
    seed.ok(edit.clone());
    let reference = seed.ok(json!({"op":"inspect","view":"draft"}));
    seed.ok(json!({"op":"rollback"}));
    seed.close();

    let full_path = directory.path().join("full.spg.json");
    let repair_path = directory.path().join("repair.spg.json");
    fs::copy(&path, &repair_path).unwrap();
    let mut repair = Session::open(&repair_path);
    repair.ok(json!({"op":"begin","revision":1}));
    repair.ok(by_value.clone());
    let delegate = &reference["nodes"][fee.to_string()]["result"];
    let default_id = &reference["nodes"][delegate.to_string()]["args"][1];
    let mut guard = by_value.clone();
    guard.as_object_mut().unwrap().remove("op");
    let guarded = json!({"op":"commit","public_migration":guard});
    repair.ok(json!({"op":"replace","id":default_id,"node":{"kind":"i32","value":4}}));
    let before_refusal = repair.ok(json!({"op":"inspect","view":"draft"}));
    assert!(diagnostic(
        &repair.ask(guarded.clone()),
        "public_migration_mismatch"
    ));
    assert_eq!(
        repair.ok(json!({"op":"inspect","view":"draft"})),
        before_refusal
    );
    assert_eq!(repair.ok(json!({"op":"inspect"})), draft);
    repair.ok(json!({"op":"replace","id":default_id,"node":{"kind":"i32","value":3}}));
    assert_eq!(
        repair.ok(guarded)["verified_migration"]["preserved_calls"],
        2
    );
    repair.close();
    let mut full = draft.clone();
    full["next_id"] = json!(u32::MAX - 3);
    fs::write(&full_path, serde_json::to_vec(&full).unwrap()).unwrap();
    let mut exhausted = Session::open(&full_path);
    exhausted.ok(json!({"op":"begin","revision":1}));
    assert!(diagnostic(&exhausted.ask(edit.clone()), "id_exhausted"));
    assert_eq!(exhausted.ok(json!({"op":"inspect","view":"draft"})), full);
    exhausted.close();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let mut policy = by_value.clone();
    policy.as_object_mut().unwrap().remove("op");
    let node_at = |id: &Value| &reference["nodes"][id.to_string()];
    let wrapper_call = node_at(&fee)["result"].clone();
    let wrapper_default = &node_at(&wrapper_call)["args"][1];
    let moved_default = &node_at(&calls[0])["args"][1];
    let unchanged_arg = &node_at(&calls[1])["args"][0];
    let original_arg = &node_at(&calls[0])["args"][0];
    for id in [wrapper_default, moved_default, unchanged_arg, original_arg] {
        let fault = json!({"op":"replace","id":id,"node":{"kind":"i32","value":4}});
        let (failed, response) = tool(
            &mut mcp,
            "apply",
            json!({"revision":1,"edits":[by_value, fault], "public_migration":policy}),
        );
        assert!(
            failed && diagnostic(&response, "public_migration_mismatch"),
            "{response}"
        );
        assert_eq!(response["diagnostics"][0]["node"], *id);
    }
    // Calling the old forwarder still computes the same value. The direct edge is part of the contract.
    let restored = &draft["nodes"][calls[0].to_string()];
    let bypass = json!({"op":"replace","id":calls[0],"node":restored});
    let remove_extra = json!({"op":"remove","id":moved_default});
    let (failed, response) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,
        "edits":[by_value,bypass,remove_extra],"public_migration":policy}),
    );
    assert!(
        failed && diagnostic(&response, "public_migration_mismatch"),
        "{response}"
    );
    // An extra, type-correct root also violates the comparison against the base graph.
    let (_, response) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[by_value,
        {"op":"insert","node":{"kind":"module","name":"extra","functions":[],"exports":[]}}],"public_migration":policy}),
    );
    assert!(diagnostic(&response, "public_migration_mismatch"));
    let (failed, response) = tool(&mut mcp, "apply", json!({"revision":1,"edits":[by_value]}));
    assert!(!failed, "{response}");
    let migrated = &response["refactorings"][0];
    assert_eq!(
        response["verified_migration"],
        json!({"base_revision":1,"legacy":fee,"variant":migrated["variant"],
        "default":3,"migrated_calls":1,"preserved_calls":2,"checked_base_nodes":draft["nodes"].as_object().unwrap().len()})
    );
    assert_eq!(migrated["updated_calls"], 1);
    let variant = &migrated["variant"];
    mcp.close();
    let mut after = Session::open(&path);
    let saved = after.ok(json!({"op":"inspect"}));
    assert_eq!(saved["nodes"], reference["nodes"]);
    assert_eq!(saved["next_id"], reference["next_id"]);
    let nodes = &saved["nodes"];
    let node = |id: &Value| &nodes[id.to_string()];
    let wrapper = node(&fee);
    let new = node(variant);
    assert_eq!(saved["entry"], fee);
    assert_eq!(wrapper["params"], json!([param]));
    assert_eq!(new["body"], body);
    assert_eq!(new["result"], result);
    assert_eq!(node(&read)["binding"], new["params"][0]);
    assert_ne!(node(&read)["binding"], param);
    assert_eq!(node(&literal)["binding"], migrated["parameter"]);
    assert_eq!(node(&wrapper["result"])["function"], *variant);
    assert_eq!(node(&node(&wrapper["result"])["args"][0])["binding"], param);
    assert_eq!(node(&node(&wrapper["result"])["args"][1])["value"], 3);
    assert_eq!(node(&calls[0])["function"], *variant);
    assert_eq!(node(&node(&calls[0])["args"][1])["value"], 3);
    for id in &calls[1..] {
        assert_eq!(node(id), &draft["nodes"][id.to_string()]);
    }
    assert_eq!(node(&rates)["exports"], json!([fee, variant]));
    assert_eq!(node(&requirement), &draft["nodes"][requirement.to_string()]);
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
    assert_eq!(
        after.ok(json!({"op":"verify"}))["checks"][0]["passed"],
        true
    );
}

#[test]
fn public_migration_can_retain_a_checked_default_in_the_same_commit() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("flags.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let value = seed.insert(json!({"kind":"bool","value":false}));
    let body = empty_block(&mut seed);
    let old = seed.insert(json!({"kind":"function","name":"enabled","params":[],"body":body,"returns":"bool","result":value}));
    seed.insert(json!({"kind":"module","name":"flags","functions":[old],"exports":[old]}));
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let mut edit = json!({"op":"introduce_variant","function":{"module":"flags","name":"enabled"},
        "literal":{"value":false},"name":"flag","variant":"choose","caller_modules":[]});
    let statement = "Existing callers use the disabled default";
    let mut guard = edit.clone();
    guard.as_object_mut().unwrap().remove("op");
    guard["retain_delegation"] = json!(statement);
    // A valid wrapper alone does not satisfy an explicit persistence request.
    let (_, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[edit],"public_migration":guard}),
    );
    assert!(diagnostic(&result, "public_migration_mismatch"));
    edit["retain_delegation"] = json!("  ");
    let (_, result) = tool(&mut mcp, "apply", json!({"revision":1,"edits":[edit]}));
    assert!(diagnostic(&result, "invalid_requirement"));
    edit["retain_delegation"] = json!("A different contract statement");
    let (_, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[edit],"public_migration":guard}),
    );
    assert!(diagnostic(&result, "public_migration_mismatch"));
    edit["retain_delegation"] = json!(statement);
    let (failed, result) = tool(&mut mcp, "apply", json!({"revision":1,"edits":[edit]}));
    assert!(!failed, "{result}");
    let receipt = &result["verified_migration"];
    let requirement = receipt["retained_requirement"].as_u64().unwrap();
    assert_eq!(receipt["default"], false);
    assert_eq!(receipt["migrated_calls"], 0);
    mcp.close();

    let mut next = Session::open(&path);
    let graph = next.ok(json!({"op":"inspect"}));
    assert_eq!(
        graph["nodes"][requirement.to_string()],
        json!({"kind":"requirement","statement":statement,
        "targets":[old],"retained":true,"delegation":{"function":receipt["variant"],"default":false},"exit_code":null})
    );
    assert_eq!(
        next.ok(json!({"op":"verify"}))["structural"],
        json!([requirement])
    );
    next.ok(json!({"op":"begin","revision":2}));
    assert!(diagnostic(
        &next.ask(json!({"op":"remove","id":requirement})),
        "retained_requirement"
    ));
    let call = &graph["nodes"][old.to_string()]["result"];
    let literal = &graph["nodes"][call.to_string()]["args"][0];
    next.ok(json!({"op":"replace","id":literal,"node":{"kind":"bool","value":true}}));
    assert!(diagnostic(
        &next.ask(json!({"op":"commit"})),
        "delegation_mismatch"
    ));
    assert_eq!(next.ok(json!({"op":"inspect"})), graph);
}

#[test]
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
fn reordering_private_parameters_keeps_bound_calls_and_their_effects() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("order.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let stop = seed.insert(json!({"kind":"parameter","name":"stop","ty":"bool"}));
    let mut call_and_emit = |name: &str, value, can_stop| {
        let buffer = seed.insert(json!({"kind":"byte_buffer","name":"output"}));
        let fill = seed.insert(json!({"kind":"append_text","buffer":buffer,"text":name}));
        let write = seed.insert(json!({"kind":"write_stream","buffer":buffer,"stream":"stdout"}));
        let mut statements = vec![buffer.clone(), fill, write];
        let mut parameters = Vec::new();
        let mut arguments = Vec::new();
        if can_stop {
            let flag = seed.insert(json!({"kind":"parameter","name":"stop","ty":"bool"}));
            let condition = seed.insert(json!({"kind":"read","binding":flag}));
            let outside_byte = seed.insert(json!({"kind":"i32","value":256}));
            let count = seed.insert(json!({"kind":"i32","value":1}));
            let append = seed.insert(json!({"kind":"append_repeated_byte","buffer":buffer,
                "value":outside_byte,"count":count}));
            let bad = seed.insert(json!({"kind":"block","statements":[append]}));
            let pass = empty_block(&mut seed);
            statements.push(seed.insert(json!({"kind":"if","condition":condition,
                "then_block":bad,"else_block":pass})));
            parameters.push(flag);
            arguments.push(seed.insert(json!({"kind":"read","binding":stop})));
        }
        let body = seed.insert(json!({"kind":"block","statements":statements}));
        let result = seed.insert(json!({"kind":"i32","value":value}));
        let function = seed.insert(json!({"kind":"function","name":name,"params":parameters,
            "body":body,"result":result,"returns":"i32"}));
        seed.insert(json!({"kind":"call","function":function,"args":arguments}))
    };
    let first = call_and_emit("A", 5, true);
    let second = call_and_emit("B", 3, false);
    let left = seed.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
    let right = seed.insert(json!({"kind":"parameter","name":"right","ty":"i32"}));
    let x = seed.insert(json!({"kind":"read","binding":left}));
    let y = seed.insert(json!({"kind":"read","binding":right}));
    let result = seed.insert(json!({"kind":"binary","op":"subtract","left":x,"right":y}));
    let body = empty_block(&mut seed);
    let subtract = seed.insert(
        json!({"kind":"function","name":"subtract","params":[left,right],
            "body":body,"result":result,"returns":"i32"}),
    );
    let call = seed.insert(json!({"kind":"call","function":subtract,"args":[first,second]}));
    let body = empty_block(&mut seed);
    let run = seed.insert(json!({"kind":"function","name":"run","params":[stop],
            "body":body,"result":call,"returns":"i32"}));
    seed.ok(json!({"op":"set_entry","entry":run}));
    let acceptance = seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"Subtract the argument values after printing AB in evaluation order",
        "targets":[run],"inputs":[false],"exit_code":2,"streams":{"stdout":"AB","stderr":""}}));
    let failed_first = seed.insert(json!({"kind":"requirement","retained":true,
        "statement":"Do not evaluate a later operand after the first fails",
        "targets":[run],"inputs":[true],"exit_code":65,"streams":{"stdout":"A","stderr":""}}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let original: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();

    let mut editor = Session::open_as("mcp", &path);
    initialize(&mut editor, "2025-11-25");
    let reorder = |order| json!({"op":"reorder_parameters","function":subtract,"order":order});
    let apply = |revision, edit| json!({"revision":revision,"verify":true,"edits":[edit]});
    let (error, changed) = tool(&mut editor, "apply", apply(1, reorder([&right, &left])));
    assert!(!error, "{changed}");
    assert_eq!(
        changed["verified_requirements"],
        json!([acceptance, failed_first])
    );
    assert_eq!(
        changed["refactorings"],
        json!([{"edit":0,"function":subtract,"bound_legacy_calls":1}])
    );
    let after = fs::read(&path).unwrap();
    let shifted: Value = serde_json::from_slice(&after).unwrap();
    let key = call.as_u64().unwrap().to_string();
    assert_eq!(
        shifted["nodes"][&key],
        json!({"kind":"call","function":subtract,"args":[
            {"parameter":left,"value":first},{"parameter":right,"value":second}
        ]})
    );

    let mut duplicate_binding = shifted["nodes"][&key].clone();
    duplicate_binding["args"][1]["parameter"] = left.clone();
    let bad = json!({"op":"replace","id":call,"node":duplicate_binding});
    let (error, invalid) = tool(&mut editor, "apply", apply(2, bad));
    assert!(
        error && diagnostic(&invalid, "invalid_call_bindings"),
        "{invalid}"
    );
    let (error, invalid) = tool(&mut editor, "apply", apply(2, reorder([&left, &left])));
    assert!(
        error && diagnostic(&invalid, "invalid_parameter_order"),
        "{invalid}"
    );
    assert_eq!(fs::read(&path).unwrap(), after);

    editor.close();

    let tracked = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("track-ids")
        .arg(&path)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let tracked: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = tracked["revision"].as_u64().unwrap();
    let reordering = dir.path().join("reordering.spg.json");
    let call_edit = dir.path().join("call-edit.spg.json");
    fs::copy(&path, &reordering).unwrap();
    fs::copy(&path, &call_edit).unwrap();

    let mut editor = Session::open_as("mcp", &reordering);
    initialize(&mut editor, "2025-11-25");
    let (error, reversed) = tool(
        &mut editor,
        "apply",
        apply(revision, reorder([&left, &right])),
    );
    assert!(!error, "{reversed}");
    assert_eq!(
        reversed["verified_requirements"],
        json!([acceptance, failed_first])
    );
    assert_eq!(
        reversed["refactorings"],
        json!([{"edit":0,"function":subtract,"bound_legacy_calls":0}])
    );
    let restored: Value = serde_json::from_slice(&fs::read(&reordering).unwrap()).unwrap();
    assert_eq!(restored["nodes"][&key], shifted["nodes"][&key]);
    let function = subtract.as_u64().unwrap().to_string();
    assert_eq!(restored["nodes"][&function], original["nodes"][&function]);
    editor.close();

    let exported = dir.path().join("exported.spg.json");
    fs::copy(&path, &exported).unwrap();
    let mut publisher = Session::open_as("mcp", &exported);
    initialize(&mut publisher, "2025-11-25");
    let (error, added) = tool(
        &mut publisher,
        "apply",
        apply(
            revision,
            insert(
                json!({"kind":"module","name":"api","functions":[subtract],"exports":[subtract]}),
            ),
        ),
    );
    assert!(!error, "{added}");
    publisher.close();
    let before_refusal = fs::read(&reordering).unwrap();
    let refused = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("merge-driver")
        .args([&path, &reordering, &exported])
        .output()
        .unwrap();
    assert!(!refused.status.success(), "{refused:?}");
    let refusal = serde_json::from_slice(&refused.stdout).unwrap();
    assert!(
        diagnostic(&refusal, "merge_positional_signature"),
        "{refusal}"
    );
    assert_eq!(fs::read(&reordering).unwrap(), before_refusal);

    let mut other = Session::open_as("mcp", &call_edit);
    initialize(&mut other, "2025-11-25");
    let replacement = restored["next_id"].clone();
    let mut updated = restored["nodes"][&key].clone();
    updated["args"][1]["value"] = replacement.clone();
    let second_key = second.as_u64().unwrap().to_string();
    let fresh = replacement.as_u64().unwrap();
    let run_key = run.as_u64().unwrap().to_string();
    let mut run_node = restored["nodes"][&run_key].clone();
    run_node["result"] = json!(fresh + 6);
    let (error, edited) = tool(
        &mut other,
        "apply",
        json!({"revision":revision,"verify":true,"edits":[
            insert(restored["nodes"][&second_key].clone()),
            {"op":"replace","id":call,"node":updated},
            {"op":"remove","id":second},
            insert(json!({"kind":"i32","value":3})),
            insert(json!({"kind":"i32","value":5})),
            insert(json!({"kind":"call","function":subtract,"args":[fresh+1,fresh+2]})),
            insert(json!({"kind":"i32","value":2})),
            insert(json!({"kind":"binary","op":"subtract","left":fresh+3,"right":fresh+4})),
            insert(json!({"kind":"binary","op":"add","left":call,"right":fresh+5})),
            {"op":"replace","id":run,"node":run_node}
        ]}),
    );
    assert!(!error, "{edited}");
    other.close();

    let merged = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("merge-driver")
        .args([&path, &reordering, &call_edit])
        .output()
        .unwrap();
    assert!(merged.status.success(), "{merged:?}");
    let receipt: Value = serde_json::from_slice(&merged.stdout).unwrap();
    assert_eq!(receipt["verified_requirements"], 2);
    let joined: Value = serde_json::from_slice(&fs::read(&reordering).unwrap()).unwrap();
    assert_eq!(joined["nodes"][&function], original["nodes"][&function]);
    assert_eq!(joined["nodes"][&key]["args"][1]["value"], replacement);
}

#[test]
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
fn merge_accepts_one_call_edit_when_both_branches_chose_the_same_parameter_order() {
    let _native = super::native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base.spg.json");
    let current = dir.path().join("current.spg.json");
    let incoming = dir.path().join("incoming.spg.json");
    let mut seed = Session::open(&base);
    seed.ok(json!({"op":"begin","revision":0}));
    let left = seed.insert(json!({"kind":"parameter","name":"left","ty":"i32"}));
    let right = seed.insert(json!({"kind":"parameter","name":"right","ty":"i32"}));
    let lhs = seed.insert(json!({"kind":"read","binding":left}));
    let rhs = seed.insert(json!({"kind":"read","binding":right}));
    let difference = seed.insert(json!({"kind":"binary","op":"subtract","left":lhs,"right":rhs}));
    let body = empty_block(&mut seed);
    let helper = seed.insert(
        json!({"kind":"function","name":"subtract","params":[left,right],
        "body":body,"returns":"i32","result":difference}),
    );
    let five = seed.insert(json!({"kind":"i32","value":5}));
    let three = seed.insert(json!({"kind":"i32","value":3}));
    let call = seed.insert(json!({"kind":"call","function":helper,"args":[five,three]}));
    let run_body = empty_block(&mut seed);
    let entry = entry(&mut seed, run_body, call.clone());
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let tracked = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("track-ids")
        .arg(&base)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let receipt: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = receipt["revision"].as_u64().unwrap();
    let graph: Value = serde_json::from_slice(&fs::read(&base).unwrap()).unwrap();
    let seven = &graph["next_id"];
    fs::copy(&base, &current).unwrap();
    fs::copy(&base, &incoming).unwrap();
    let reorder = json!({"op":"reorder_parameters","function":helper,"order":[right,left]});
    let mut ours = Session::open_as("mcp", &current);
    initialize(&mut ours, "2025-11-25");
    let (error, result) = tool(
        &mut ours,
        "apply",
        json!({"revision":revision,"edits":[reorder]}),
    );
    assert!(!error, "{result}");
    ours.close();

    let mut theirs = Session::open_as("mcp", &incoming);
    initialize(&mut theirs, "2025-11-25");
    let (error, result) = tool(
        &mut theirs,
        "apply",
        json!({"revision":revision,"verify":true,"edits":[
            reorder, insert(json!({"kind":"i32","value":7})),
            {"op":"replace","id":call,"node":{"kind":"call","function":helper,"args":[
                {"parameter":left,"value":seven},{"parameter":right,"value":three}
            ]}},
            {"op":"remove","id":five},
            insert(json!({"kind":"requirement","targets":[entry],"retained":true,
                "statement":"Subtract three from the edited value seven","exit_code":4}))
        ]}),
    );
    assert!(!error, "{result}");
    theirs.close();

    let merged = std::process::Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("merge-driver")
        .args([&base, &current, &incoming])
        .output()
        .unwrap();
    let receipt: Value = serde_json::from_slice(&merged.stdout).unwrap();
    assert!(merged.status.success(), "{receipt}");
    assert_eq!(receipt["verified_requirements"], 1);
}
