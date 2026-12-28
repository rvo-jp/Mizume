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
mod postconditions;

use super::{Session, diagnostic, empty_block, initialize, insert, tool};
use serde_json::{Value, json};
use std::{fs, io::Write, process::Command};

#[test]
fn review_projects_changed_contracts_and_transitive_public_impact() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let base = dir.path().join("base.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut seed);
    let literal = seed.insert(json!({"kind":"i32","value":7}));
    let helper = seed.insert(json!({"kind":"function","name":"helper","params":[],
        "body":body,"result":literal,"returns":"i32"}));
    let body = empty_block(&mut seed);
    let helper_call = seed.insert(json!({"kind":"call","function":helper,"args":[]}));
    let relay = seed.insert(json!({"kind":"function","name":"relay","params":[],
        "body":body,"result":helper_call,"returns":"i32"}));
    let body = empty_block(&mut seed);
    let relay_call = seed.insert(json!({"kind":"call","function":relay,"args":[]}));
    let entry = seed.insert(json!({"kind":"function","name":"start","params":[],
        "body":body,"result":relay_call,"returns":"i32"}));
    let module = seed.insert(
        json!({"kind":"module","name":"native","functions":[helper,relay,entry],
        "exports":[entry]}),
    );
    let export =
        seed.insert(json!({"kind":"c_export","symbol":"native_start","function":entry,"arity":0}));
    let example = seed.insert(
        json!({"kind":"requirement","statement":"Preserve the public result.",
        "targets":[entry],"expected_result":7,"retained":true,"exit_code":null}),
    );
    let removed = seed.insert(
        json!({"kind":"requirement","statement":"Confirm the documented usage.",
        "targets":[entry],"retained":true,"exit_code":null}),
    );
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":9}));
    let unrelated = seed.insert(json!({"kind":"function","name":"independent","params":[],
        "body":body,"result":result,"returns":"i32"}));
    seed.insert(
        json!({"kind":"requirement","statement":"Independent requirement.",
        "targets":[unrelated],"exit_code":null}),
    );
    let executable_example = seed.insert(json!({"kind":"requirement",
        "statement":"The executable returns the expected status.",
        "targets":[unrelated],"exit_code":7}));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, &base).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, response) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":literal,"node":{"kind":"i32","value":8}},
            {"op":"set_requirement_retained","id":removed,"retained":false},
            {"op":"remove","id":removed}
        ]}),
    );
    assert!(!error, "{response}");
    let candidate_bytes = fs::read(&path).unwrap();
    let baseline_bytes = fs::read(&base).unwrap();
    let args = json!({"base":"base.spg.json","revision":2});
    let (error, report) = tool(&mut mcp, "review", args.clone());
    assert!(!error, "{report}");
    assert_eq!(
        report["checked"],
        json!({"static":"passed","native":"not_run",
        "external_clients":"not_checked","intent":"not_checked"})
    );
    assert_eq!(
        report["impact"],
        json!({"requirements":3,"requirement_changes":1,
        "revised_or_removed_retained":1,"boundaries":2,"functions":3})
    );
    let example_row = json!({"id":example,"change":"affected",
        "before":{"retained":true,"native_example":true},
        "after":{"retained":true,"native_example":true}});
    let removed_row = json!({"id":removed,"change":"removed",
        "before":{"retained":true,"native_example":false}});
    assert_eq!(
        report["items"],
        json!([example_row, removed_row, {
            "id":executable_example,"change":"affected","before":{"retained":false,"native_example":true},
            "after":{"retained":false,"native_example":true}
        }])
    );
    let (_, changes) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"requirement_changes"}),
    );
    assert_eq!(changes["items"], json!([removed_row]));
    let witness = |first, relation| {
        json!({"relation":relation,"change":"revised","omitted_steps":0,"steps":[
            {"id":first},{"id":entry,"name":"start"},{"id":relay_call},{"id":relay,"name":"relay"},
            {"id":helper_call},{"id":helper,"name":"helper"},{"id":literal}
        ]})
    };
    for (target, relation) in [
        (example.clone(), "dependency"),
        (executable_example.clone(), "executable_entry"),
    ] {
        let (error, evidence) = tool(
            &mut mcp,
            "review",
            json!({"base":"base.spg.json","revision":2,"section":"impact_path","target":target}),
        );
        assert!(!error, "{evidence}");
        let expected = witness(target.clone(), relation);
        assert_eq!(
            evidence["items"],
            json!([{ "id":target,"before":expected,"after":expected }])
        );
    }
    let (error, unrelated_trace) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","revision":2,"section":"impact_path","target":unrelated}),
    );
    assert!(!error, "{unrelated_trace}");
    assert_eq!(
        unrelated_trace["items"],
        json!([{ "id":unrelated,"before":null,"after":null }])
    );
    let (_, boundaries) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"boundaries"}),
    );
    let mut entry_summary = json!({"kind":"function","entry":true,"module":module,
        "direct_requirements":{"linked":2,"native_examples":1}});
    let mut export_summary = json!({"kind":"c_export","function":entry,
        "direct_requirements":{"linked":2,"native_examples":1}});
    let before_entry = entry_summary.clone();
    let before_export = export_summary.clone();
    entry_summary["direct_requirements"]["linked"] = json!(1);
    export_summary["direct_requirements"]["linked"] = json!(1);
    assert_eq!(
        boundaries["items"],
        json!([
        {"id":entry,"change":"affected","before":before_entry,"after":entry_summary},
        {"id":export,"change":"affected","before":before_export,"after":export_summary}
        ])
    );
    let (error, response) = tool(&mut mcp, "review", json!({"base":"../base.spg.json"}));
    assert!(
        error && diagnostic(&response, "invalid_review_base"),
        "{response}"
    );
    let (error, response) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","revision":1}),
    );
    assert!(
        error && diagnostic(&response, "stale_revision"),
        "{response}"
    );
    assert_eq!(candidate_bytes, fs::read(&path).unwrap());
    assert_eq!(baseline_bytes, fs::read(&base).unwrap());
    mcp.close();

    let output = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(&path)
        .args(["review", &args.to_string()])
        .output()
        .unwrap();
    assert!(output.status.success(), "{output:?}");
    let from_shell: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(from_shell, report);

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":export,"node":{"kind":"c_export","symbol":"new_start","function":entry,"arity":0}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, renamed) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"boundaries","revision":3}),
    );
    assert!(!error, "{renamed}");
    assert_eq!(renamed["items"][1]["change"], "revised");
    assert_eq!(renamed["items"][1]["changed_fields"], json!(["symbol"]));
}

#[test]
fn review_pages_affected_requirements_and_identifies_pending_static_checks() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let base = dir.path().join("base.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut seed);
    let literal = seed.insert(json!({"kind":"i32","value":7}));
    let entry = seed.insert(json!({"kind":"function","name":"entry","params":[],
        "body":body,"result":literal,"returns":"i32"}));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    let ids: Vec<_> = (0..23)
        .map(|index| {
            seed.insert(json!({
                "kind":"requirement","statement":format!("Requirement {index}"),"targets":[entry],
                "exit_code":null,"allowed_file_effects":[]
            }))
        })
        .collect();
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, &base).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":literal,"node":{"kind":"hole","ty":"i32"}},
            {"op":"replace","id":ids[22],"node":{"kind":"requirement","statement":"Review this revision.",
                "targets":[entry],"exit_code":null}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (_, first) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","revision":2}),
    );
    assert_eq!(
        first["pending"],
        json!({"holes":1,"static_requirements":22})
    );
    let first_items = first["items"].as_array().unwrap();
    assert_eq!(first_items.len(), 20);
    assert_eq!(first["next_after"], ids[19]);
    assert_eq!(first_items[0]["before"]["static_condition"], "checked");
    assert_eq!(first_items[0]["after"]["static_condition"], "pending");
    let (_, second) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","revision":2,
        "after":first["next_after"]}),
    );
    assert_eq!(second["next_after"], Value::Null);
    assert_eq!(
        second["items"]
            .as_array()
            .unwrap()
            .iter()
            .map(|row| row["id"].clone())
            .collect::<Vec<_>>(),
        ids[20..]
    );
    let (_, changes) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json",
        "section":"requirement_changes"}),
    );
    assert_eq!(changes["items"].as_array().unwrap().len(), 1);
    assert_eq!(changes["items"][0]["id"], ids[22]);
    assert_eq!(changes["items"][0]["change"], "revised");
    assert_eq!(
        changes["items"][0]["after"],
        json!({"retained":false,"native_example":false})
    );
}

#[test]
fn review_pages_changed_file_arguments_and_keeps_foreign_effects_unknown() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let base = dir.path().join("base.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let parameter =
        |s: &mut Session, name| s.insert(json!({"kind":"parameter","name":name,"ty":"path"}));
    let left = parameter(&mut seed, "left");
    let right = parameter(&mut seed, "right");
    let file = seed.insert(json!({"kind":"read","binding":left}));
    let buffer = seed.insert(json!({"kind":"byte_buffer","name":"contents","source":file}));
    let body = seed.insert(json!({"kind":"block","statements":[buffer]}));
    let len = seed.insert(json!({"kind":"byte_len","buffer":buffer}));
    let helper = seed.insert(
        json!({"kind":"function","name":"read_length","params":[left,right],
                                  "returns":"i32","body":body,"result":len}),
    );
    let mut exports = Vec::new();
    let mut calls = Vec::new();
    for index in 0..21 {
        let params = [parameter(&mut seed, "a"), parameter(&mut seed, "b")];
        let args = params
            .iter()
            .map(|id| seed.insert(json!({"kind":"read","binding":id})))
            .collect::<Vec<_>>();
        let call = seed.insert(json!({"kind":"call","function":helper,"args":args}));
        let body = empty_block(&mut seed);
        exports.push(seed.insert(
            json!({"kind":"function","name":format!("entry{index}"),"params":params,
                                       "returns":"i32","body":body,"result":call}),
        ));
        calls.push(call);
    }
    let result = seed.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut seed);
    let native = seed.insert(json!({"kind":"function","name":"native","params":[],
                                  "returns":"i32","body":body,"result":result}));
    let functions = [vec![helper.clone(), native.clone()], exports.clone()].concat();
    let public = [exports.clone(), vec![native.clone()]].concat();
    seed.insert(json!({"kind":"module","name":"boundary","functions":functions,"exports":public}));
    let symbol = seed
        .insert(json!({"kind":"c_export","symbol":"native_status","function":native,"arity":0}));
    let imported = seed.insert(json!({"kind":"c_import","symbol":"external_status",
                                      "signature":{"params":[],"returns":"i32"}}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, &base).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":file,"node":{"kind":"read","binding":right}},
            {"op":"replace","id":result,"node":{"kind":"unsafe_c_call","import":imported,"args":[]}}
        ]}),
    );
    assert!(!error, "{receipt}");
    let before = fs::read(&path).unwrap();
    let args = json!({"base":"base.spg.json","revision":2,"section":"file_effect_changes"});
    let (error, first) = tool(&mut mcp, "review", args.clone());
    assert!(!error, "{first}");
    let counts = json!({"affected_boundaries":23,"with_access_changes":21,"unknown_before":0,"unknown_after":2});
    assert_eq!(first["file_effect_changes"], counts);
    let row = |ordinal: usize| {
        let evidence = |argument| {
            json!({"count":1,"samples":[{"effect":"read","argument":argument,
            "witness":{"function":helper,"operation":buffer,"first_call":calls[ordinal]}}]})
        };
        json!({"id":exports[ordinal],"added_possible_access":evidence(1),"removed_possible_access":evidence(0)})
    };
    assert_eq!(first["items"], json!((0..20).map(row).collect::<Vec<_>>()));
    assert_eq!(first["next_after"], exports[19]);
    let mut page = args;
    page["after"] = first["next_after"].clone();
    let (error, second) = tool(&mut mcp, "review", page);
    assert!(!error, "{second}");
    assert_eq!(second["file_effect_changes"], counts);
    let unresolved = |id| {
        json!({"id":id,"unknown_after":["external_call"],
        "added_possible_access":{"count":0,"samples":[]},"removed_possible_access":{"count":0,"samples":[]}})
    };
    assert_eq!(
        second["items"],
        json!([row(20), unresolved(native), unresolved(symbol)])
    );
    assert_eq!(second["next_after"], Value::Null);
    assert_eq!(fs::read(path).unwrap(), before);
}

#[test]
fn review_surfaces_runtime_limit_changes_without_a_function_edit() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let base = dir.path().join("base.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":0}));
    let entry = seed.insert(json!({"kind":"function","name":"run","params":[],
        "body":body,"result":result,"returns":"i32"}));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    let mut policy = json!({"kind":"requirement","statement":"Cap file reads.",
        "targets":[entry],"exit_code":null,"file_read_limits":[{"max_bytes":16}]});
    let limit = seed.insert(policy.clone());
    let example = seed.insert(json!({"kind":"requirement","statement":"Return zero.",
        "targets":[entry],"exit_code":0}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, &base).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    policy["file_read_limits"][0]["max_bytes"] = json!(8);
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":limit,"node":policy}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, reviewed) = tool(&mut mcp, "review", json!({"base":"base.spg.json"}));
    assert!(!error, "{reviewed}");
    assert_eq!(
        reviewed["impact"],
        json!({"requirements":2,"requirement_changes":1,
        "revised_or_removed_retained":0,"boundaries":1,"functions":0})
    );
    assert_eq!(reviewed["items"][0]["id"], limit);
    assert_eq!(
        reviewed["items"][0]["after"],
        json!({"retained":false,
        "native_example":false,"runtime_read_limit":true})
    );
    assert_eq!(reviewed["items"][1]["id"], example);
    assert_eq!(reviewed["items"][1]["change"], "affected");
    let (error, evidence) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"impact_path","target":example}),
    );
    assert!(!error, "{evidence}");
    let witness = json!({"relation":"executable_read_policy","change":"revised","omitted_steps":0,
        "steps":[{"id":example},{"id":limit}]});
    assert_eq!(
        evidence["items"],
        json!([{"id":example,"before":witness,"after":witness}])
    );
}

#[test]
fn review_preserves_c_declarations_by_symbol_and_reports_changes_with_paging() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let mut functions = Vec::new();
    for (name, types) in [
        ("scalar", vec!["i32"]),
        ("alternate", vec!["i32"]),
        ("wider", vec!["i32", "size"]),
    ] {
        let params: Vec<_> = types
            .iter()
            .enumerate()
            .map(|(index, ty)| {
                seed.insert(json!({"kind":"parameter","name":format!("arg{index}"),"ty":ty}))
            })
            .collect();
        let body = empty_block(&mut seed);
        let result = seed.insert(json!({"kind":"read","binding":params[0]}));
        functions.push(
            seed.insert(json!({"kind":"function","name":name,"params":params,
            "body":body,"result":result,"returns":"i32"})),
        );
    }
    seed.insert(json!({"kind":"module","name":"api","functions":functions,"exports":functions}));
    let legacy =
        seed.insert(json!({"kind":"c_export","function":functions[0],"symbol":"legacy","arity":1}));
    let changed = seed
        .insert(json!({"kind":"c_export","function":functions[0],"symbol":"changed","arity":1}));
    let mut removed = Vec::new();
    for index in 0..21 {
        removed.push(
            seed.insert(json!({"kind":"c_export","function":functions[0],
            "symbol":format!("old{index}"),"arity":1})),
        );
    }
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, dir.path().join("base.spg.json")).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let mut edits: Vec<_> = removed
        .iter()
        .chain([&legacy, &changed])
        .map(|id| json!({"op":"remove","id":id}))
        .collect();
    edits.extend([
        json!({"op":"insert","node":{"kind":"c_export","function":functions[1],"symbol":"legacy",
            "signature":{"params":["i32"],"returns":"i32"}}}),
        json!({"op":"insert","node":{"kind":"c_export","function":functions[2],"symbol":"changed",
            "signature":{"params":["u32","size"],"returns":"u32"}}}),
        json!({"op":"insert","node":{"kind":"c_export","function":functions[0],"symbol":"new_symbol","arity":1}}),
    ]);
    let (error, receipt) = tool(&mut mcp, "apply", json!({"revision":1,"edits":edits}));
    assert!(!error, "{receipt}");
    let request = json!({"base":"base.spg.json","section":"prior_c_abi","revision":2});
    let (error, reviewed) = tool(&mut mcp, "review", request.clone());
    assert!(!error, "{reviewed}");
    assert_eq!(
        reviewed["prior_c_abi"],
        json!({"original":23,"preserved":1,
        "removed_symbols":21,"changed_signatures":1,"added_symbols":1})
    );
    assert_eq!(reviewed["checked"]["native"], "not_run");
    assert_eq!(reviewed["checked"]["external_clients"], "not_checked");
    let items = reviewed["items"].as_array().unwrap();
    assert_eq!(items.len(), 20);
    assert_eq!(
        items[0],
        json!({"id":changed,"symbol":"changed","status":"changed_signature",
        "current_id":receipt["inserted"][1]["id"],"old_parameter_count":1,"current_parameter_count":2,
        "changed_parameter_types":1,"parameters":[{"argument":0,"before":"i32","after":"u32"}],
        "returns":{"before":"i32","after":"u32"}})
    );
    assert_eq!(
        items[1],
        json!({"id":removed[0],"symbol":"old0","status":"removed_symbol"})
    );
    let mut next = request;
    next["after"] = reviewed["next_after"].clone();
    let (error, rest) = tool(&mut mcp, "review", next);
    assert!(!error, "{rest}");
    assert_eq!(rest["prior_c_abi"], reviewed["prior_c_abi"]);
    assert_eq!(rest["next_after"], Value::Null);
    assert_eq!(
        rest["items"],
        json!([
            {"id":removed[19],"symbol":"old19","status":"removed_symbol"},
            {"id":removed[20],"symbol":"old20","status":"removed_symbol"},
        ])
    );
}

#[test]
fn preservation_distinguishes_declared_regressions_from_intent_review() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut seed);
    let value = seed.insert(json!({"kind":"i32","value":1}));
    let function = seed.insert(json!({"kind":"function","name":"value","params":[],
        "body":body,"result":value,"returns":"i32"}));
    seed.insert(json!({"kind":"module","name":"api","functions":[function],"exports":[function]}));
    let declaration =
        seed.insert(json!({"kind":"c_export","function":function,"symbol":"old","arity":0}));
    let obligation = seed.insert(
        json!({"kind":"requirement","statement":"Check packaging manually",
        "targets":[function],"retained":true}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, dir.path().join("base.spg.json")).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let request = json!({"base":"base.spg.json","section":"preservation"});
    let (error, identical) = tool(&mut mcp, "review", request.clone());
    assert!(!error, "{identical}");
    assert_eq!(identical["preservation"]["status"], "passed");
    assert_eq!(identical["preservation"]["old_examples"]["total"], 0);
    assert_eq!(identical["checked"]["external_clients"], "not_checked");
    assert_eq!(identical["checked"]["intent"], "not_checked");

    let (error, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"set_requirement_retained","id":obligation,"retained":false},
            {"op":"replace","id":obligation,"node":{"kind":"requirement",
                "statement":"Check new packaging manually","targets":[function],"retained":true}}
        ]}),
    );
    assert!(!error, "{result}");
    let (error, changed) = tool(&mut mcp, "review", request.clone());
    assert!(!error, "{changed}");
    assert_eq!(changed["preservation"]["status"], "needs_review");
    assert_eq!(changed["preservation"]["changed_retained_requirements"], 1);
    assert_eq!(
        changed["items"][0]["category"],
        "retained_requirement_change"
    );

    let (error, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":declaration,"node":{"kind":"c_export",
                "function":function,"symbol":"revised","arity":0}}
        ]}),
    );
    assert!(!error, "{result}");
    let (error, removed) = tool(&mut mcp, "review", request);
    assert!(!error, "{removed}");
    assert_eq!(removed["preservation"]["status"], "failed");
    assert_eq!(removed["preservation"]["c_abi"]["removed_symbols"], 1);
    assert_eq!(removed["preservation"]["changed_retained_requirements"], 1);
    assert_eq!(removed["next_after"], Value::Null);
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
#[test]
fn review_replays_superseded_examples_and_reports_which_cannot_run() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let cases: Vec<_> = ["fee", "unfinished", "private_after_edit", "unchanged"]
        .into_iter()
        .map(|name| {
            let body = empty_block(&mut seed);
            let result = seed.insert(json!({"kind":"i32","value":7}));
            let function = seed.insert(json!({"kind":"function","name":name,"params":[],
            "body":body,"result":result,"returns":"i32"}));
            let requirement = json!({"kind":"requirement","statement":format!("Preserve {name}."),
            "targets":[function],"exit_code":null,"expected_result":7,"retained":true});
            let id = seed.insert(requirement.clone());
            (function, result, id, requirement)
        })
        .collect();
    let exports: Vec<_> = cases.iter().map(|case| case.0.clone()).collect();
    let module =
        seed.insert(json!({"kind":"module","name":"fees","functions":exports,"exports":exports}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let base = dir.path().join("base.spg.json");
    fs::copy(&path, &base).unwrap();
    let before_bytes = fs::read(&base).unwrap();

    let (fee, result, saved, requirement) = &cases[0];
    let (unfinished, hole, unfinished_check, _) = &cases[1];
    let (private, _, private_check, _) = &cases[2];
    let mut revised = requirement.clone();
    revised["expected_result"] = json!(8);
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":result,"node":{"kind":"i32","value":8}},
            {"op":"set_requirement_retained","id":saved,"retained":false},
            {"op":"replace","id":saved,"node":revised},
            {"op":"replace","id":hole,"node":{"kind":"hole","ty":"i32"}},
            {"op":"set_requirement_retained","id":unfinished_check,"retained":false},
            {"op":"remove","id":unfinished_check},
            {"op":"set_requirement_retained","id":private_check,"retained":false},
            {"op":"remove","id":private_check},
            {"op":"replace","id":module,"node":{"kind":"module","name":"fees","functions":exports,
                "exports":[fee,unfinished,cases[3].0]}}
        ]}),
    );
    assert!(!error, "{applied}");
    assert_eq!(applied["verified_requirements"], json!([saved, cases[3].2]));
    let candidate_bytes = fs::read(&path).unwrap();
    let (error, reviewed) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json",
        "revision":2,"section":"prior_examples"}),
    );
    assert!(!error, "{reviewed}");
    assert_eq!(reviewed["checked"]["native"], "prior_examples_only");
    assert_eq!(
        reviewed["items"],
        json!([
            {"id":saved,"status":"failed","observation":{"function":fee,"expected":7,"actual":8,
            "execution":{"status":"exited","code":0}}},
            {"id":unfinished_check,"status":"not_run","function":unfinished,"expected":7,"reason":"unfilled_hole"},
            {"id":private_check,"status":"not_run","function":private,"expected":7,"reason":"incompatible_example"}
        ])
    );
    let (error, summary) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json",
        "revision":2,"section":"prior_summary"}),
    );
    assert!(!error, "{summary}");
    assert_eq!(
        summary["prior_summary"],
        json!({"total":3,"passed":0,"failed":1,
        "inconclusive":0,"not_run":2})
    );
    assert_eq!(summary["items"], reviewed["items"]);
    assert_eq!(summary["next_after"], Value::Null);
    let (error, paired) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","revision":2,"section":"prior_summary","compare_baseline":true}),
    );
    assert!(!error, "{paired}");
    assert_eq!(
        paired["checked"]["native"],
        "prior_examples_on_both_versions"
    );
    assert_eq!(paired["prior_summary"], summary["prior_summary"]);
    assert_eq!(
        paired["baseline_comparison"],
        json!({"regression":1,"candidate_unchecked":2,
        "baseline_unchecked":0,"fails_in_both":0,"resolved":0,"passes_in_both":0})
    );
    assert_eq!(paired["items"][0]["comparison"], "regression");
    assert_eq!(paired["items"][0]["baseline"]["observation"]["actual"], 7);
    assert_eq!(paired["items"][1]["comparison"], "candidate_unchecked");
    assert_eq!(paired["items"][1]["baseline"]["status"], "passed");
    let (error, invalid) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"boundaries","compare_baseline":true}),
    );
    assert!(error && diagnostic(&invalid, "invalid_arguments"));
    let (error, invalid) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json",
        "revision":2,"section":"prior_summary","after":saved}),
    );
    assert!(error && diagnostic(&invalid, "invalid_arguments"));
    assert_eq!(candidate_bytes, fs::read(&path).unwrap());
    assert_eq!(before_bytes, fs::read(&base).unwrap());
}

#[test]
fn review_reads_and_pins_the_git_baseline_for_a_nested_snapshot() {
    let dir = tempfile::tempdir().unwrap();
    let child = dir.path().join("nested workspace");
    fs::create_dir(&child).unwrap();
    let path = child.join("candidate.spg.json");
    let git = |args: &[&str]| super::git(dir.path(), args);
    git(&["init", "--quiet"]);
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut seed);
    let literal = seed.insert(json!({"kind":"i32","value":7}));
    let entry = seed.insert(json!({"kind":"function","name":"run","params":[],
        "body":body,"result":literal,"returns":"i32"}));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    // A review should decode an explicitly selected Git snapshot larger
    // than the independent first-parent recovery search limit.
    {
        let mut file = fs::OpenOptions::new().append(true).open(&path).unwrap();
        let padding = [b' '; 64 * 1024];
        for _ in 0..256 {
            file.write_all(&padding).unwrap();
        }
        assert!(file.metadata().unwrap().len() > 16 * 1024 * 1024);
    }
    let track = || git(&["add", "--", "nested workspace/candidate.spg.json"]);
    track();
    git(&["commit", "--quiet", "-m", "Approved baseline"]);
    let baseline = git(&["rev-parse", "HEAD"]);

    let mut server = Session::open_as("mcp", &path);
    initialize(&mut server, "2025-06-18");
    let (error, applied) = tool(
        &mut server,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":literal,"node":{"kind":"i32","value":8}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, review) = tool(
        &mut server,
        "review",
        json!({"base_commit":"HEAD",
        "revision":2,"section":"boundaries"}),
    );
    assert!(!error, "{review}");
    assert_eq!(review["base_commit"], baseline);
    assert_eq!(review["changes"]["updated"], 1);
    assert_eq!(review["items"][0]["id"], entry);
    assert_eq!(review["items"][0]["change"], "affected");

    track();
    git(&["commit", "--quiet", "-m", "New revision"]);
    let (error, pinned) = tool(
        &mut server,
        "review",
        json!({"base_commit":baseline,
        "revision":2,"section":"boundaries"}),
    );
    assert!(!error, "{pinned}");
    assert_eq!(pinned, review);
    let (error, current) = tool(
        &mut server,
        "review",
        json!({"base_commit":"HEAD","revision":2}),
    );
    assert!(!error, "{current}");
    assert_eq!(current["changes"]["updated"], 0);
    assert_ne!(current["base_commit"], baseline);
    let (_, prior) = tool(
        &mut server,
        "review",
        json!({"base_commit":baseline,"section":"boundaries"}),
    );
    assert_eq!(prior, review);
    let (error, restored) = tool(
        &mut server,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":literal,"node":{"kind":"i32","value":7}}
        ]}),
    );
    assert!(!error, "{restored}");
    let (error, fresh) = tool(
        &mut server,
        "review",
        json!({"base_commit":baseline,"section":"boundaries"}),
    );
    assert!(!error, "{fresh}");
    assert_eq!(fresh["revision"], 3);
    assert_eq!(fresh["changes"]["updated"], 0);
    let (error, invalid) = tool(&mut server, "review", json!({"base_commit":"HEAD^"}));
    assert!(
        error && diagnostic(&invalid, "invalid_review_base"),
        "{invalid}"
    );
    let (error, invalid) = tool(
        &mut server,
        "review",
        json!({"base_commit":"HEAD","base":"base.spg.json"}),
    );
    assert!(
        error && diagnostic(&invalid, "invalid_arguments"),
        "{invalid}"
    );
}

#[test]
fn review_preserves_file_policies_at_public_argument_positions() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let reading = seed
        .insert(json!({"kind":"parameter_role","key":"writer/source","name":"source","ty":"path"}));
    let input = seed.insert(json!({"kind":"parameter","name":"input","ty":"path","role":reading}));
    let output = seed.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":0}));
    let function = |params: [&Value; 2]| {
        json!({"kind":"function","name":"write","params":params,
               "body":body,"result":result,"returns":"i32"})
    };
    let entry = seed.insert(function([&input, &output]));
    let command = |positionals: [&Value; 2]| {
        json!({"kind":"command_line","entry":entry,"positionals":positionals,
               "help":"write INPUT OUTPUT\n"})
    };
    let cli = seed.insert(command([&input, &output]));
    let reads = seed.insert(json!({"kind":"requirement","statement":"Bound input reads",
        "targets":[entry],"retained":true,
        "file_read_limits":[{"role":reading,"max_bytes":4,"scope":"per_invocation"}]}));
    let approval = |publication| {
        json!({
            "kind":"requirement","statement":"Commit output on success without replacing the input",
            "targets":[entry],"retained":true,"publish_output_on_success":publication
        })
    };
    let writes = seed.insert(approval(json!({
        "destination":output,"protect_inputs":[input],"regular_destination":true
    })));
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, dir.path().join("base.spg.json")).unwrap();

    let mut agent = Session::open_as("mcp", &path);
    initialize(&mut agent, "2025-06-18");
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":entry,"node":function([&output, &input])}
        ]}),
    );
    assert!(!error, "{applied}");
    let prior_rules = json!({"base":"base.spg.json","section":"prior_rules"});
    let (error, same) = tool(&mut agent, "review", prior_rules.clone());
    assert!(!error, "{same}");
    assert_eq!(same["items"].as_array().unwrap().len(), 2);
    assert!(
        same["items"]
            .as_array()
            .unwrap()
            .iter()
            .all(|rule| rule["status"] == "passed")
    );

    fs::copy(&path, dir.path().join("cli-base.spg.json")).unwrap();
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":cli,"node":command([&output, &input])}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, moved) = tool(
        &mut agent,
        "review",
        json!({"base":"cli-base.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{moved}");
    assert_eq!(moved["items"][0]["id"], reads);
    assert_eq!(
        moved["items"][0]["read_limits"]["items"][0]["candidate_parameter"],
        output
    );
    assert_eq!(moved["items"][0]["read_limits"]["widened"], 1);
    assert_eq!(moved["items"][1]["id"], writes);
    assert_eq!(
        moved["items"][1]["diagnostics"][0]["code"],
        "output_commit_moved"
    );

    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":3,"edits":[
            {"op":"replace","id":cli,"node":command([&input, &output])},
            {"op":"set_requirement_retained","id":writes,"retained":false},
            {"op":"replace","id":writes,"node":approval(json!(output))}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, weakened) = tool(&mut agent, "review", prior_rules);
    assert!(!error, "{weakened}");
    assert_eq!(weakened["items"][1]["id"], writes);
    assert_eq!(
        weakened["items"][1]["diagnostics"][0]["code"],
        "output_path_checks_weakened"
    );

    let (error, invalid) = tool(
        &mut agent,
        "apply",
        json!({"revision":4,"edits":[
            {"op":"set_requirement_retained","id":writes,"retained":false},
            {"op":"replace","id":writes,"node":approval(json!({
                "destination":output,"protect_inputs":[output]
            }))}
        ]}),
    );
    assert!(
        error && diagnostic(&invalid, "invalid_output_path_checks"),
        "{invalid}"
    );

    let mut invalid_declaration = approval(json!({"destination":output}));
    invalid_declaration["targets"] = json!([entry, input]);
    let (error, invalid) = tool(
        &mut agent,
        "apply",
        json!({"revision":4,"edits":[
            {"op":"set_requirement_retained","id":writes,"retained":false},
            {"op":"replace","id":writes,"node":invalid_declaration}
        ]}),
    );
    assert!(
        error
            && diagnostic(&invalid, "invalid_output_path_checks")
            && !diagnostic(&invalid, "invalid_output_commit"),
        "{invalid}"
    );
}

#[test]
fn review_rechecks_superseded_forwarding_and_file_effect_rules() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let delta = seed.insert(json!({"kind":"parameter","name":"delta","ty":"i32"}));
    let value = seed.insert(json!({"kind":"read","binding":delta}));
    let body = empty_block(&mut seed);
    let new = seed.insert(
        json!({"kind":"function","name":"adjustable","params":[delta],
        "body":body,"result":value,"returns":"i32"}),
    );
    let default = seed.insert(json!({"kind":"i32","value":3}));
    let call = seed.insert(json!({"kind":"call","function":new,"args":[default]}));
    let body = empty_block(&mut seed);
    let old = seed.insert(json!({"kind":"function","name":"legacy","params":[],
        "body":body,"result":call,"returns":"i32"}));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":7}));
    let isolated = seed.insert(json!({"kind":"function","name":"isolated","params":[],
        "body":body,"result":result,"returns":"i32"}));
    seed.insert(
        json!({"kind":"module","name":"api","functions":[new,old,isolated],
        "exports":[old,new]}),
    );
    let mut forwarding = json!({"kind":"requirement","statement":"Legacy uses default three.",
        "targets":[old],"retained":true,"exit_code":null,"delegation":{"function":new,"default":3}});
    let guard = seed.insert(forwarding.clone());
    let file_policy = seed.insert(json!({"kind":"requirement","statement":"No file effects.",
        "targets":[isolated],"retained":true,"exit_code":null,"allowed_file_effects":[]}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let baseline = dir.path().join("base.spg.json");
    fs::copy(&path, &baseline).unwrap();
    let baseline_bytes = fs::read(&baseline).unwrap();

    forwarding["statement"] = json!("Legacy uses default four.");
    forwarding["delegation"]["default"] = json!(4);
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"set_requirement_retained","id":guard,"retained":false},
            {"op":"replace","id":guard,"node":forwarding},
            {"op":"replace","id":default,"node":{"kind":"i32","value":4}},
            {"op":"set_requirement_retained","id":file_policy,"retained":false},
            {"op":"remove","id":file_policy},
            {"op":"replace","id":result,"node":{"kind":"hole","ty":"i32"}}
        ]}),
    );
    assert!(!error, "{applied}");
    let candidate_bytes = fs::read(&path).unwrap();
    let (error, changes) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"requirement_changes"}),
    );
    assert!(!error, "{changes}");
    assert_eq!(
        changes["items"][0]["changed_fields"],
        json!(["delegation", "statement"])
    );
    let (error, report) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{report}");
    assert_eq!(report["checked"]["native"], "not_run");
    let cases = report["items"].as_array().unwrap();
    assert_eq!(cases.len(), 2);
    assert_eq!(
        (cases[0]["id"].clone(), cases[0]["status"].clone()),
        (guard.clone(), json!("failed"))
    );
    assert_eq!(cases[0]["diagnostics"][0]["code"], "delegation_mismatch");
    assert_eq!(cases[0]["diagnostics"][0]["delegation"]["default"], 3);
    assert_eq!(
        (cases[1]["id"].clone(), cases[1]["status"].clone()),
        (file_policy.clone(), json!("pending"))
    );
    assert_eq!(cases[1]["pending_file_effects"][0]["target"], isolated);
    assert_eq!(
        cases[1]["pending_file_effects"][0]["witness"]["operation"],
        result
    );
    assert_eq!(candidate_bytes, fs::read(&path).unwrap());
    assert_eq!(baseline_bytes, fs::read(&baseline).unwrap());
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
#[test]
fn review_replays_retained_executable_fixtures_and_detects_changed_output_bytes() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("writer.spg.json");
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let mut requirement = json!({"kind":"requirement","statement":"Keep the published output byte.",
        "targets":[9],"retained":true,"exit_code":0,"inputs":["out"],
        "files":{"setup":{"out":"previous"},"expect":{"out":"A"}}});
    let mut initial: Vec<_> = [
        json!({"kind":"parameter","name":"destination","ty":"path"}),
        json!({"kind":"byte_buffer","name":"report"}),
        json!({"kind":"i32","value":65}),
        json!({"kind":"append_byte","buffer":2,"value":3}),
        json!({"kind":"read","binding":1}),
        json!({"kind":"save_bytes","buffer":2,"path":5}),
        json!({"kind":"block","statements":[2,4,6]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"write","params":[1],"body":7,"result":8,"returns":"i32"}),
        requirement.clone(),
    ]
    .into_iter()
    .map(insert)
    .collect();
    initial.push(json!({"op":"set_entry","entry":9}));
    let (error, seeded) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"verify":true,"edits":initial}),
    );
    assert!(!error, "{seeded}");
    let base = dir.path().join("base.spg.json");
    fs::copy(&path, &base).unwrap();

    requirement["files"]["expect"]["out"] = json!("B");
    let (error, edited) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":3,"node":{"kind":"i32","value":66}},
            {"op":"set_requirement_retained","id":10,"retained":false},
            {"op":"replace","id":10,"node":requirement}
        ]}),
    );
    assert!(!error, "{edited}");
    assert_eq!(edited["verified_requirements"], json!([10]));
    let candidate_bytes = fs::read(&path).unwrap();
    let (error, summary) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_summary"}),
    );
    assert!(!error, "{summary}");
    assert_eq!(
        summary["prior_summary"],
        json!({"total":1,"passed":0,"failed":1,
        "inconclusive":0,"not_run":0})
    );
    assert_eq!(
        summary["items"],
        json!([{"id":10,"status":"failed","executable":{
            "execution":{"status":"exited","code":0},"expected_exit_code":0,
            "failed_file_count":1,"failed_files":["out"]
        }}])
    );
    let (error, paired) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_examples","compare_baseline":true}),
    );
    assert!(!error, "{paired}");
    assert_eq!(paired["items"][0]["comparison"], "regression");
    assert_eq!(paired["items"][0]["baseline"]["status"], "passed");
    assert_eq!(
        paired["items"][0]["baseline"]["executable"]["failed_file_count"],
        0
    );
    assert_eq!(candidate_bytes, fs::read(&path).unwrap());
    assert!(!dir.path().join("out").exists());

    let (error, changed_entry) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"set_requirement_retained","id":10,"retained":false},
            {"op":"remove","id":10},
            {"op":"set_entry","entry":null}
        ]}),
    );
    assert!(!error, "{changed_entry}");
    let (error, summary) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_examples"}),
    );
    assert!(!error, "{summary}");
    assert_eq!(
        summary["items"],
        json!([{"id":10,"status":"not_run","function":9,
        "expected":0,"reason":"incompatible_executable_entry"}])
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
#[test]
fn review_distinguishes_existing_native_failures_and_prior_unavailable_examples() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let mut exports = Vec::new();
    let mut edits = Vec::new();
    let mut checks = Vec::new();
    for (name, old, new) in [
        ("bad_on_both", json!({"kind":"i32","value":9}), 8),
        ("fixed", json!({"kind":"i32","value":9}), 7),
        ("still_passing", json!({"kind":"i32","value":7}), 7),
        ("unknown_old", json!({"kind":"hole","ty":"i32"}), 8),
    ] {
        let body = empty_block(&mut seed);
        let result = seed.insert(old);
        let function = seed.insert(json!({"kind":"function","name":name,"params":[],
            "body":body,"result":result,"returns":"i32"}));
        let check = seed.insert(
            json!({"kind":"requirement","statement":format!("Keep {name}"),
            "targets":[function],"expected_result":7,"retained":true}),
        );
        edits.extend([
            json!({"op":"replace","id":result,"node":{"kind":"i32","value":new}}),
            json!({"op":"set_requirement_retained","id":check,"retained":false}),
            json!({"op":"remove","id":check}),
        ]);
        exports.push(function);
        checks.push(check);
    }
    seed.insert(json!({"kind":"module","name":"tests","functions":exports,"exports":exports}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, dir.path().join("base.spg.json")).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let (error, applied) = tool(&mut mcp, "apply", json!({"revision":1,"edits":edits}));
    assert!(!error, "{applied}");
    let (error, reviewed) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_examples","compare_baseline":true}),
    );
    assert!(!error, "{reviewed}");
    let rows = reviewed["items"].as_array().unwrap();
    let expected = [
        "fails_in_both",
        "resolved",
        "passes_in_both",
        "baseline_unchecked",
    ];
    assert_eq!(rows.len(), expected.len());
    for ((row, id), comparison) in rows.iter().zip(checks).zip(expected) {
        assert_eq!(row["id"], id);
        assert_eq!(row["comparison"], comparison);
    }
    assert_eq!(rows[0]["baseline"]["observation"]["actual"], 9);
    assert_eq!(rows[0]["observation"]["actual"], 8);
    assert_eq!(rows[3]["baseline"]["reason"], "unfilled_hole");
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
#[test]
fn review_selects_unchanged_examples_when_a_branch_gains_code() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let param = seed.insert(json!({"kind":"parameter","name":"flag","ty":"bool"}));
    let initial = seed.insert(json!({"kind":"i32","value":0}));
    let binding = seed.insert(json!({"kind":"let","name":"result","ty":"i32","value":initial}));
    let condition = seed.insert(json!({"kind":"read","binding":param}));
    let yes = empty_block(&mut seed);
    let no = empty_block(&mut seed);
    let branch =
        seed.insert(json!({"kind":"if","condition":condition,"then_block":yes,"else_block":no}));
    let body = seed.insert(json!({"kind":"block","statements":[binding,branch]}));
    let result = seed.insert(json!({"kind":"read","binding":binding}));
    let selector = seed.insert(json!({"kind":"function","name":"choose","params":[param],
        "body":body,"result":result,"returns":"i32"}));
    let independent_body = empty_block(&mut seed);
    let independent_result = seed.insert(json!({"kind":"i32","value":5}));
    let independent = seed.insert(json!({"kind":"function","name":"independent","params":[],
        "body":independent_body,"result":independent_result,"returns":"i32"}));
    let imports = [selector.clone(), independent.clone()];
    seed.insert(json!({"kind":"module","name":"api","functions":imports,"exports":imports}));
    let still_passes = seed.insert(
        json!({"kind":"requirement","statement":"True branch stays zero",
        "targets":[selector],"inputs":[true],"expected_result":0,"retained":true}),
    );
    let changed_answer = seed.insert(
        json!({"kind":"requirement","statement":"False branch stays zero",
        "targets":[selector],"inputs":[false],"expected_result":0,"retained":true}),
    );
    seed.insert(
        json!({"kind":"requirement","statement":"Other result stays five",
        "targets":[independent],"expected_result":5,"retained":true}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let baseline = dir.path().join("base.spg.json");
    fs::copy(&path, &baseline).unwrap();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-06-18");
    let payload: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let value = payload["next_id"].as_u64().unwrap();
    let (error, applied) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"insert","node":{"kind":"i32","value":42}},
            {"op":"insert","node":{"kind":"set","binding":binding,"value":value}},
            {"op":"replace","id":no,"node":{"kind":"block","statements":[value+1]}},
            {"op":"insert","node":{"kind":"requirement","statement":"Candidate expectation",
                "targets":[selector],"inputs":[false],"expected_result":42,"retained":true}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, superseded) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_summary"}),
    );
    assert!(!error, "{superseded}");
    assert_eq!(superseded["prior_summary"]["total"], 0);
    let (error, affected) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_summary","example_scope":"affected","compare_baseline":true}),
    );
    assert!(!error, "{affected}");
    assert_eq!(
        affected["example_scope"],
        json!({"kind":"affected","selected":2,"outside_impact":1})
    );
    assert_eq!(affected["baseline_comparison"]["regression"], 1);
    assert_eq!(affected["baseline_comparison"]["passes_in_both"], 1);
    assert_eq!(affected["items"][0]["id"], changed_answer);
    assert_eq!(affected["items"][0]["observation"]["actual"], 42);
    let (error, page) = tool(
        &mut mcp,
        "review",
        json!({"base":"base.spg.json","section":"prior_examples","example_scope":"affected"}),
    );
    assert!(!error, "{page}");
    assert_eq!(page["items"][0]["id"], still_passes);
    assert_eq!(page["items"][1]["id"], changed_answer);
    assert_eq!(page["items"].as_array().unwrap().len(), 2);
}

#[test]
fn changing_file_roles_rechecks_the_derived_publication() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("candidate.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let input = seed.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let other = seed.insert(json!({"kind":"parameter","name":"other","ty":"path"}));
    let output = seed.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let result = seed.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut seed);
    let entry = seed.insert(
        json!({"kind":"function","name":"write","params":[input,other,output],
        "body":body,"result":result,"returns":"i32"}),
    );
    let mut publication = json!({
        "kind":"requirement","targets":[entry],"statement":"Protect both inputs",
        "retained":true,"allowed_file_effects":[
            {"effect":"read","parameter":input},
            {"effect":"read","parameter":other},
            {"effect":"write","parameter":output}
        ],
        "publish_output_on_success":{"from_file_effects":true,"regular_destination":true}
    });
    let rule = seed.insert(publication.clone());
    let example = seed.insert(
        json!({"kind":"requirement","targets":[entry],"argv":["a","b","out"],
        "statement":"Return zero for three paths","retained":true,"exit_code":0}),
    );
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.ok(json!({"op":"commit"}));
    seed.close();
    fs::copy(&path, dir.path().join("base.spg.json")).unwrap();

    let mut agent = Session::open_as("mcp", &path);
    initialize(&mut agent, "2025-06-18");
    publication["allowed_file_effects"]
        .as_array_mut()
        .unwrap()
        .remove(1);
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"set_requirement_retained","id":rule,"retained":false},
            {"op":"replace","id":rule,"node":publication},
            {"op":"enforce_file_policy","requirement":rule}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, reviewed) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{reviewed}");
    assert!(
        reviewed["items"].as_array().unwrap().iter().any(|row| {
            row["id"] == rule && row["diagnostics"][0]["code"] == "output_path_checks_weakened"
        }),
        "{reviewed}"
    );
    let (error, evidence) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"impact_path","target":example}),
    );
    assert!(!error, "{evidence}");
    assert_eq!(
        evidence["items"][0]["after"]["relation"], "executable_output_policy",
        "{evidence}"
    );
}
