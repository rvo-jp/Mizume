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
use super::{Session, diagnostic, empty_block, initialize, insert, rpc, tool};
use serde_json::{Value, json};
use std::{fs, io::Write, process::Command, process::Stdio};

#[test]
fn mcp_handshake_supplies_the_starting_revision_for_a_direct_edit() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("project.spg.json");
    for (revision, next_id) in [(0, 1), (2, 2)] {
        let mut session = Session::open_as("mcp", &path);
        let init = initialize(&mut session, "2025-11-25");
        assert_eq!(init["result"]["serverInfo"]["name"], "mizume");
        let instructions = init["result"]["instructions"].as_str().unwrap();
        assert!(instructions.contains(&format!("revision {revision} with next_id {next_id}.")));
        let edit = json!({"revision":revision, "edits":[insert(json!({
            "kind":"module", "name":format!("module_{next_id}"),"functions":[],"exports":[]}))]});
        let (error, receipt) = tool(&mut session, "apply", edit.clone());
        assert!(!error, "{receipt}");
        assert_eq!(receipt["revision"], revision + 1);
        assert_eq!(receipt["inserted"][0]["id"], next_id);
        let (failed, response) = tool(&mut session, "apply", edit);
        assert!(failed && diagnostic(&response, "stale_revision"));
        let conflict = &response["diagnostics"][0]["revision"];
        assert_eq!(
            conflict,
            &json!({"requested":revision, "current":revision + 1})
        );
        let (failed, receipt) = tool(
            &mut session,
            "apply",
            json!({
                "revision":conflict["current"],
                "edits":[{"op":"replace","id":next_id,"node":{
                    "kind":"module","name":format!("updated_{next_id}"),"functions":[],"exports":[]}}]
            }),
        );
        assert!(!failed, "{receipt}");
        assert_eq!(receipt["revision"], revision + 2);
        session.close();
        let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(
            saved["nodes"][next_id.to_string()]["name"],
            format!("updated_{next_id}")
        );
    }
}

#[test]
fn mcp_sessions_keep_their_base_until_refresh_and_preserve_a_peers_commit() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("shared.spg.json");
    let mut first = Session::open_as("mcp", &path);
    initialize(&mut first, "2025-11-25");
    let (failed, created) = tool(
        &mut first,
        "apply",
        json!({"revision":0,"edits":[
            insert(json!({"kind":"i32","value":3})),
            insert(json!({"kind":"block","statements":[]})),
            insert(json!({"kind":"function","name":"value","params":[],
                          "body":2,"returns":"i32","result":1})),
        ]}),
    );
    assert!(!failed && created["revision"] == 1, "{created}");

    let lock = fs::OpenOptions::new()
        .write(true)
        .open(temp.path().join(".mizume.lock"))
        .unwrap();
    lock.try_lock().unwrap();
    let mut second = Session::open_as("mcp", &path);
    initialize(&mut second, "2025-11-25");
    let (failed, viewed) = tool(&mut second, "overview", json!({}));
    assert!(!failed && viewed["revision"] == 1, "{viewed}");
    let module =
        |name: &str| insert(json!({"kind":"module","name":name,"functions":[],"exports":[]}));
    let (failed, busy) = tool(
        &mut second,
        "apply",
        json!({"revision":1,"edits":[module("blocked")]}),
    );
    assert!(failed && diagnostic(&busy, "project_busy"), "{busy}");
    drop(lock);

    let (failed, held) = tool(
        &mut first,
        "apply",
        json!({"revision":1,"draft":"keep","edits":[
            {"op":"replace","id":1,"node":{"kind":"bool","value":true}}
        ]}),
    );
    assert!(failed && diagnostic(&held, "type_mismatch"), "{held}");
    let (failed, peer) = tool(
        &mut second,
        "apply",
        json!({
            "revision":1,"edits":[module("peer")]
        }),
    );
    assert!(!failed && peer["revision"] == 2, "{peer}");

    let (failed, pinned) = tool(&mut first, "overview", json!({}));
    assert!(!failed && pinned["revision"] == 1, "{pinned}");
    let (failed, refused) = tool(&mut first, "overview", json!({"refresh":true}));
    assert!(
        failed && diagnostic(&refused, "transaction_active"),
        "{refused}"
    );
    let (failed, discard) = tool(
        &mut first,
        "apply",
        json!({
            "revision":1,"draft":"discard","edits":[]
        }),
    );
    assert!(!failed && discard["discarded"] == true, "{discard}");
    let (failed, current) = tool(&mut first, "overview", json!({"refresh":true}));
    assert!(!failed && current["revision"] == 2, "{current}");
    let (failed, changed) = tool(
        &mut first,
        "apply",
        json!({
            "revision":2,"edits":[module("continued")]
        }),
    );
    assert!(!failed && changed["revision"] == 3, "{changed}");
    let (failed, stale) = tool(
        &mut second,
        "apply",
        json!({
            "revision":2,"edits":[module("discarded")]
        }),
    );
    assert!(
        failed && diagnostic(&stale, "saved_snapshot_changed"),
        "{stale}"
    );
    let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    assert_eq!(saved["revision"], 3);
    assert_eq!(saved["nodes"]["4"]["name"], "peer");
    assert_eq!(saved["nodes"]["5"]["name"], "continued");
    first.close();
    second.close();
}

fn schema_variant<'a>(schema: &'a Value, tag: &str, name: &str) -> &'a Value {
    schema["oneOf"]
        .as_array()
        .unwrap()
        .iter()
        .find(|variant| variant["properties"][tag]["const"] == name)
        .unwrap()
}

#[test]
fn mcp_catalogs_reflect_edit_and_output_rules() {
    for extra in [None, Some("--compact"), Some("--full")] {
        let catalog = Command::new(env!("CARGO_BIN_EXE_mizume"))
            .arg("tools")
            .args(extra)
            .output()
            .unwrap();
        assert!(catalog.status.success());
        let catalog: Vec<Value> = serde_json::from_slice(&catalog.stdout).unwrap();
        let schema =
            |name: &str| &catalog.iter().find(|tool| tool["name"] == name).unwrap()["inputSchema"];
        let apply = schema("apply");
        assert_eq!(apply["required"], json!(["revision", "edits"]));
        assert!(apply["properties"].get("retargeted").is_none());
        assert_eq!(
            apply["allOf"][0]["then"]["properties"]["edits"]["minItems"],
            1
        );
        assert_eq!(
            apply["allOf"][1]["then"]["properties"]["edits"]["maxItems"],
            0
        );
        assert_eq!(
            apply["allOf"][2]["then"]["properties"]["verify"]["const"],
            false
        );
        assert_eq!(apply["allOf"][3]["then"]["required"], json!(["verify"]));
        let single_edit = |tool: &Value| {
            tool["allOf"].as_array().unwrap().iter().any(|rule| {
                rule["if"]["properties"]["edits"]["contains"]["properties"]["op"]["enum"]
                    .as_array()
                    .is_some_and(|ops| ops.contains(&json!("repair_literal")))
                    && rule["then"]["properties"]["edits"]["maxItems"] == 1
            })
        };
        assert!(single_edit(apply));
        let deliver = schema("deliver");
        assert_eq!(
            deliver["oneOf"][0]["required"],
            json!(["revision", "edits", "output"])
        );
        assert_eq!(
            deliver["oneOf"][1]["required"],
            json!(["publish_preflight_sha256"])
        );
        assert!(single_edit(deliver));
        for schema in [apply, deliver] {
            let completion = schema["allOf"]
                .as_array()
                .unwrap()
                .iter()
                .find(|rule| rule["then"]["properties"]["edits"]["maxContains"] == 1);
            if extra == Some("--full") {
                let completion = completion.expect("a completion batch allows one completion");
                let edits = &completion["then"]["properties"]["edits"];
                let items = &edits["items"]["anyOf"];
                assert_eq!(items[1]["properties"]["op"]["const"], "derive_example");
                assert_eq!(items[1]["properties"]["retained"]["const"], true);
                let requirement = &items[2]["properties"]["node"];
                assert_eq!(requirement["properties"]["targets"]["maxItems"], 1);
                let cases = &requirement["anyOf"];
                assert_eq!(cases[0]["required"], json!(["expected_result"]));
                assert_eq!(cases[1]["required"], json!(["preserve_result_from"]));
                assert_eq!(cases[2]["required"], json!(["postcondition"]));
                assert_eq!(
                    edits["if"]["contains"]["properties"]["op"]["enum"],
                    json!(["complete_call"])
                );
                assert_eq!(
                    edits["else"]["items"]["then"]["properties"]["node"],
                    cases[0]
                );
            } else {
                assert!(completion.is_none());
            }
        }
        assert_eq!(
            deliver["properties"]["preflight_allocation_nonce"]["maxLength"],
            22
        );
        assert_eq!(deliver["allOf"][1]["then"]["required"], json!(["dry_run"]));
        assert_eq!(
            deliver["dependentRequired"]["preflight_allocation_nonce"],
            json!(["expected_preflight_sha256"])
        );
        let when_enabled = |schema: &Value, flag: &str| {
            schema["allOf"]
                .as_array()
                .unwrap()
                .iter()
                .find_map(|rule| {
                    (rule["if"]["properties"][flag]["const"] == true).then(|| rule["then"].clone())
                })
                .unwrap()
        };
        let evidence = when_enabled(deliver, "export_library_evidence");
        assert!(evidence.get("required").is_none());
        assert_eq!(
            evidence["properties"]["artifact"]["not"]["const"],
            "executable"
        );
        let review = schema("review");
        assert_eq!(
            when_enabled(review, "reuse")["required"],
            json!(["base_commit"])
        );
        assert_eq!(
            when_enabled(review, "allow_toolchain_change")["required"],
            json!(["baseline_evidence"])
        );
        assert!(
            !deliver["properties"]["edits"]["items"]
                .to_string()
                .contains("plan_c_byte_pipeline")
        );
        let output = &schema("build")["properties"]["output"];
        assert_eq!(
            output["not"]["anyOf"][1]["pattern"],
            r"\.[Ss][Pp][Gg]\.[Jj][Ss][Oo][Nn]$"
        );
        let artifact_pattern = |tool: &Value, artifact: &str| {
            tool["allOf"].as_array().unwrap().iter().find_map(|rule| {
                (rule["if"]["properties"]["artifact"]["const"] == artifact)
                    .then(|| rule["then"]["properties"]["output"]["pattern"].clone())
                    .filter(Value::is_string)
            })
        };
        assert_eq!(
            artifact_pattern(schema("build"), "c_header"),
            Some(json!(r"\.h$"))
        );
        assert_eq!(
            artifact_pattern(schema("build"), "object"),
            Some(json!(r"\.o$"))
        );
        assert_eq!(
            artifact_pattern(deliver, "static_archive"),
            Some(json!(r"\.a$"))
        );
        assert_eq!(&deliver["properties"]["output"], output);
    }

    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("program.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let plan = json!({
        "op":"plan_c_byte_pipeline","symbol":"checksum","views":[1],
        "statement":"Retain output", "example_source":{"commit":"0".repeat(40),"entry":1}
    });
    for (tool_name, arguments, expected) in [
        (
            "apply",
            json!({"revision":0,"edits":[]}),
            "invalid_edit_count",
        ),
        (
            "apply",
            json!({"revision":0,"verify":true,"edits":[plan.clone()]}),
            "invalid_pipeline_plan",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[plan]}),
            "invalid_pipeline_plan",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[],
                           "preflight_allocation_nonce":"A".repeat(22)}),
            "invalid_arguments",
        ),
        (
            "apply",
            json!({"revision":0,"draft":"resume","verify":true,"edits":[]}),
            "invalid_arguments",
        ),
        (
            "apply",
            json!({"revision":0,"repair_from_base":true,"edits":[{"op":"set_entry","entry":null}]}),
            "invalid_arguments",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[],"dry_run":true,
                "expected_preflight_sha256":"0".repeat(64)}),
            "invalid_arguments",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[], "artifact":"dylib",
                "fold_lookup_budget_bytes":0}),
            "invalid_arguments",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[], "artifact":"executable",
                "export_library_evidence":true}),
            "invalid_arguments",
        ),
        (
            "review",
            json!({"base":"base.spg.json","reuse":true}),
            "invalid_arguments",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[],
                "revise_requirements":[1],"revise_requirements_for":2}),
            "invalid_arguments",
        ),
        (
            "apply",
            json!({"revision":0,"draft":"keep","edits":[{"op":"repair_literal"}]}),
            "invalid_arguments",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[
                {"op":"repair_literal"},{"op":"set_entry","entry":null}
            ]}),
            "invalid_edit",
        ),
        (
            "build",
            json!({"artifact":"c_header","output":"provider.txt"}),
            "invalid_output",
        ),
        (
            "build",
            json!({"artifact":"object","output":"provider.a"}),
            "invalid_output",
        ),
        (
            "deliver",
            json!({"revision":0,"artifact":"static_archive","output":"product.o","edits":[]}),
            "invalid_output",
        ),
        (
            "build",
            json!({"output":"another.SpG.JsOn"}),
            "invalid_output",
        ),
    ] {
        let (failed, outcome) = tool(&mut session, tool_name, arguments);
        assert!(failed && diagnostic(&outcome, expected), "{outcome}");
        assert!(!path.exists());
    }
    let complete = json!({"op":"complete_affine","function":9});
    let example = json!({"op":"derive_example","function":8,"from_requirement":2,
                         "statement":"Selected result","retained":true});
    for (name, arguments, correction) in [
        (
            "apply",
            json!({"revision":0,"edits":[complete.clone(),example.clone()]}),
            "place the completion after",
        ),
        (
            "deliver",
            json!({"revision":0,"output":"release","edits":[example,complete]}),
            "use a retained result example",
        ),
    ] {
        let (failed, outcome) = tool(&mut session, name, arguments);
        assert!(failed && diagnostic(&outcome, "invalid_edit"), "{outcome}");
        let issue = &outcome["diagnostics"][0];
        assert_eq!(issue["node"], 9);
        assert_eq!(issue["edit"], 0);
        assert!(
            issue["message"].as_str().unwrap().contains(correction),
            "{outcome}"
        );
        assert!(!path.exists());
    }
    session.close();
}

#[test]
fn mcp_advertises_a_compact_catalog_by_default_and_can_show_the_full_schema() {
    let temp = tempfile::tempdir().unwrap();
    let graph = temp.path().join("project.spg.json");
    let mut compact = Session::open_as("mcp", &graph);
    initialize(&mut compact, "2025-11-25");
    let list = rpc(&mut compact, "tools/list", json!({}));
    let advertised = list["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .find(|tool| tool["name"] == "deliver")
        .unwrap();
    let (error, concise) = tool(&mut compact, "describe", json!({"tool":"deliver"}));
    assert!(!error && &concise == advertised);
    let full = tool(
        &mut compact,
        "describe",
        json!({"tool":"deliver","detail":"full"}),
    );
    assert!(!full.0 && full.1["inputSchema"]["$defs"].get("Node").is_some());
    assert!(concise["inputSchema"]["$defs"].get("Node").is_none());
    let (error, compact_apply) = tool(&mut compact, "describe", json!({"tool":"apply"}));
    assert!(!error, "{compact_apply}");
    assert!(compact_apply["inputSchema"]["$defs"].get("Node").is_none());
    let advertised_apply = list["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .find(|tool| tool["name"] == "apply")
        .unwrap();
    assert_eq!(&compact_apply, advertised_apply);
    let (error, repair) = tool(
        &mut compact,
        "describe",
        json!({"edit":"enforce_call_contracts"}),
    );
    assert!(!error, "{repair}");
    let schema = &repair["inputSchema"];
    assert!(
        schema["description"].as_str().is_some_and(|help| {
            help.contains("Typed holes on approved argument paths") && help.contains("verify:true")
        }),
        "{repair}"
    );
    assert_eq!(schema["required"], json!(["op"]));
    assert!(schema.get("$defs").is_none());
    let (error, rejected) = tool(&mut compact, "describe", json!({"detail":"full"}));
    assert!(error && diagnostic(&rejected, "invalid_arguments"));
    compact.close();

    let process = &mut Command::new(env!("CARGO_BIN_EXE_mizume"));
    let mut explicit_full = Session::start(process, &["mcp", "--full"], &graph);
    initialize(&mut explicit_full, "2025-11-25");
    assert_eq!(
        tool(&mut explicit_full, "describe", json!({"tool":"deliver"})),
        full
    );
    assert_eq!(
        tool(
            &mut explicit_full,
            "describe",
            json!({"tool":"deliver","detail":"compact"})
        ),
        (false, concise)
    );
    explicit_full.close();
}

#[test]
fn mcp_reads_one_embedded_reference_section_from_an_empty_project() {
    let temp = tempfile::tempdir().unwrap();
    fs::write(temp.path().join("FILE_FOLDS.md"), "project-local text").unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let section = "FILE_FOLDS.md#固定幅のブロックを借りる";
    let (failed, guide) = tool(&mut session, "describe", json!({}));
    assert!(!failed && guide["nodes"].as_str().unwrap().contains(section));
    let (failed, contents) = tool(
        &mut session,
        "describe",
        json!({"reference":"FILE_FOLDS.md"}),
    );
    assert!(!failed && contents["markdown"].is_null(), "{contents}");
    assert!(
        contents["sections"]
            .as_array()
            .unwrap()
            .iter()
            .any(|item| item["reference"] == section)
    );
    let (failed, result) = tool(&mut session, "describe", json!({"reference":section}));
    assert!(!failed && result["reference"] == section, "{result}");
    let markdown = result["markdown"].as_str().unwrap();
    assert!(markdown.starts_with("## 固定幅のブロックを借りる\n"));
    assert!(markdown.contains("prefix_bytes") && markdown.contains("正常なEOF"));
    assert!(!markdown.contains("状態に応じて次の長さ") && !markdown.contains("project-local text"));
    assert_eq!(
        result["subsections"][0]["reference"],
        "FILE_FOLDS.md#状態に応じて次の長さを指定する"
    );
    for (reference, code) in [
        ("../FILE_FOLDS.md", "unknown_reference"),
        ("FILE_FOLDS.md#absent", "unknown_reference_section"),
    ] {
        let (failed, result) = tool(&mut session, "describe", json!({"reference":reference}));
        assert!(failed && diagnostic(&result, code), "{result}");
    }
    let (failed, result) = tool(
        &mut session,
        "describe",
        json!({"reference":section,"kind":"i32"}),
    );
    assert!(failed && diagnostic(&result, "invalid_arguments"));
    session.close();
}

#[test]
fn mcp_describes_accepted_node_and_edit_fields() {
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, apply) = tool(
        &mut session,
        "describe",
        json!({"tool":"apply","detail":"full"}),
    );
    assert!(!failed, "{apply}");
    let edits = &apply["inputSchema"]["properties"]["edits"]["items"];
    let (failed, file_input) = tool(&mut session, "describe", json!({"kind":"with_file_input"}));
    assert!(!failed, "{file_input}");
    assert_eq!(
        file_input["inputSchema"]["oneOf"],
        json!([
            {"required":["path"],"properties":{"path":{"not":{"type":"null"}}}},
            {"required":["relative"],"properties":{"relative":{"not":{"type":"null"}}}},
            {"required":["artifact"],"properties":{"artifact":{"not":{"type":"null"}}}},
            {"required":["view"],"properties":{"view":{"not":{"type":"null"}}}},
            {"required":["section"],"properties":{"section":{"not":{"type":"null"}}}}
        ])
    );
    let (failed, fold) = tool(&mut session, "describe", json!({"kind":"fold_file"}));
    assert!(!failed, "{fold}");
    assert_eq!(
        fold["inputSchema"]["oneOf"][1]["required"],
        json!(["range"])
    );
    assert_eq!(
        fold["inputSchema"]["not"]["allOf"][1]["required"],
        json!(["stdin_max_bytes"])
    );
    assert_eq!(
        fold["inputSchema"]["allOf"][0]["oneOf"],
        json!([
            {"required":["byte"],"properties":{"byte":{"not":{"type":"null"}}}},
            {"required":["line"],"properties":{"line":{"not":{"type":"null"}}}},
            {"required":["block"],"properties":{"block":{"not":{"type":"null"}}}}
        ])
    );
    let destinations = &fold["inputSchema"]["$defs"]["FileTransform"];
    assert!(
        destinations["oneOf"]
            .as_array()
            .unwrap()
            .iter()
            .any(|option| { option["required"] == json!(["artifact"]) })
    );
    assert_eq!(destinations["then"]["required"], json!(["path"]));
    let (failed, observed) = tool(
        &mut session,
        "describe",
        json!({"kind":"fold_file","field":["output","rejected_state"]}),
    );
    assert!(!failed, "{observed}");
    assert_eq!(observed["field"], json!(["output", "rejected_state"]));
    let definitions = &fold["inputSchema"]["$defs"];
    let mut expected = definitions["FileTransform"]["properties"]["rejected_state"].clone();
    expected["$defs"] = json!({"Id": definitions["Id"]});
    assert_eq!(observed["fieldSchema"], expected);
    assert!(observed["inputSchema"].is_null());
    let (failed, output) = tool(
        &mut session,
        "describe",
        json!({"kind":"fold_file","field":["output"]}),
    );
    assert!(!failed, "{output}");
    assert_eq!(
        output["fieldSchema"]["$defs"]["FileTransform"],
        definitions["FileTransform"]
    );
    assert!(output["fieldSchema"]["$defs"]["BlockInput"].is_null());
    let (failed, emissions) = tool(
        &mut session,
        "describe",
        json!({"kind":"fold_file","field":["output","on_end"]}),
    );
    assert!(!failed, "{emissions}");
    assert_eq!(
        emissions["fieldSchema"]["$defs"]["FileEmission"],
        fold["inputSchema"]["$defs"]["FileEmission"]
    );
    assert!(emissions["fieldSchema"]["$defs"]["BlockInput"].is_null());
    let (failed, edit_field) = tool(
        &mut session,
        "describe",
        json!({"edit":"assemble_component","field":["component"]}),
    );
    assert!(!failed, "{edit_field}");
    assert_eq!(edit_field["fieldSchema"]["type"], "string");
    for field in [
        json!([]),
        json!(["output", "missing"]),
        json!(["output", "on_end", "value"]),
    ] {
        let (failed, rejected) = tool(
            &mut session,
            "describe",
            json!({"kind":"fold_file","field":field}),
        );
        assert!(
            failed && diagnostic(&rejected, "unknown_schema_field"),
            "{rejected}"
        );
    }
    let (failed, rejected) = tool(
        &mut session,
        "describe",
        json!({"kind":"fold_file","field":null}),
    );
    assert!(failed && diagnostic(&rejected, "invalid_arguments"));
    let (failed, rejected) = tool(
        &mut session,
        "describe",
        json!({"edit":"insert","field":["node","kind"]}),
    );
    assert!(failed && diagnostic(&rejected, "unknown_schema_field"));
    let (failed, pair) = tool(&mut session, "describe", json!({"kind":"fold_line_pair"}));
    assert!(!failed, "{pair}");
    let destinations = &pair["inputSchema"]["$defs"]["PairedLineOutput"];
    let available: Vec<_> = destinations["oneOf"]
        .as_array()
        .unwrap()
        .iter()
        .map(|option| &option["required"][0])
        .collect();
    assert_eq!(
        available,
        [&json!("path"), &json!("artifact"), &json!("candidate")]
    );
    assert_eq!(destinations["then"]["required"], json!(["path"]));
    for selection in [
        json!({"kind":"policy_path"}),
        json!({"edit":"bind_file_paths"}),
    ] {
        let (failed, input) = tool(&mut session, "describe", selection);
        assert!(!failed, "{input}");
        assert_eq!(
            input["inputSchema"]["oneOf"],
            json!([{"required":["requirements"]},{"required":["definition"]}])
        );
        assert_eq!(input["inputSchema"]["additionalProperties"], false);
    }
    let (failed, buffer) = tool(&mut session, "describe", json!({"kind":"byte_buffer"}));
    assert!(!failed, "{buffer}");
    let expected = &buffer["inputSchema"]["properties"]["expected_contents"];
    let description = expected["description"]
        .as_str()
        .expect("typed input guidance");
    assert!(description.contains("byte_view") && description.contains("source"));
    assert_eq!(
        schema_variant(edits, "op", "insert")["required"],
        json!(["op", "node"])
    );
    assert_eq!(
        schema_variant(edits, "op", "set_entry")["required"],
        json!(["op", "entry"])
    );
    assert!(
        edits["oneOf"]
            .as_array()
            .unwrap()
            .iter()
            .all(|edit| edit["properties"]["op"]["const"] != "begin")
    );
    let (failed, holes) = tool(
        &mut session,
        "describe",
        json!({"edit":"complete_integer_holes"}),
    );
    assert!(!failed, "{holes}");
    assert_eq!(holes["edit"], "complete_integer_holes");
    let mut hole_shape = holes["inputSchema"].clone();
    let definitions = hole_shape.as_object_mut().unwrap().remove("$defs");
    assert_eq!(
        definitions,
        Some(json!({"Id":apply["inputSchema"]["$defs"]["Id"]}))
    );
    assert_eq!(
        &hole_shape,
        schema_variant(edits, "op", "complete_integer_holes")
    );
    let (failed, unknown) = tool(&mut session, "describe", json!({"edit":"begin"}));
    assert!(failed && diagnostic(&unknown, "unknown_edit"));
    let (failed, mixed) = tool(
        &mut session,
        "describe",
        json!({"kind":"bool","tool":"apply"}),
    );
    assert!(failed && diagnostic(&mixed, "invalid_arguments"));
    for (name, expected) in [
        (
            "implement_file_reductions",
            &["function", "reducers", "max_buffer_bytes"][..],
        ),
        (
            "implement_file_fold",
            &["function", "update", "initial", "max_buffer_bytes"][..],
        ),
    ] {
        let shape = schema_variant(edits, "op", name);
        for field in expected {
            assert!(
                shape["required"]
                    .as_array()
                    .unwrap()
                    .contains(&json!(field))
            );
        }
    }

    let nodes = &apply["inputSchema"]["$defs"]["Node"];
    assert_eq!(
        schema_variant(nodes, "kind", "bool")["properties"]["value"],
        json!({"type":"boolean"})
    );
    assert_eq!(
        schema_variant(nodes, "kind", "i32")["properties"]["value"]["maximum"],
        i32::MAX
    );
    let resource = schema_variant(nodes, "kind", "with_c_resource");
    let (failed, shape) = tool(&mut session, "describe", json!({"kind":"requirement"}));
    assert!(!failed, "{shape}");
    assert_eq!(shape["kind"], "requirement");
    assert_eq!(
        shape["inputSchema"]["required"],
        schema_variant(nodes, "kind", "requirement")["required"]
    );
    assert!(shape["inputSchema"]["$defs"].get("ReturnValue").is_some());
    assert!(shape["inputSchema"]["$defs"].get("Node").is_none());
    let (failed, guide) = tool(&mut session, "describe", json!({}));
    assert!(!failed, "{guide}");
    assert_eq!(
        tool(&mut session, "describe", json!({"tool":null})),
        (false, guide.clone())
    );
    let nodes = guide["nodes"].as_str().unwrap();
    assert!(nodes.starts_with("# "));
    assert!(!nodes.contains("<!-- authority:"));
    let line = nodes
        .lines()
        .find(|line| line.starts_with("| `with_c_resource` |"))
        .unwrap();
    for field in [
        "acquire_scope",
        "args",
        "on_release_retained",
        "release_result",
    ] {
        assert!(resource["properties"].get(field).is_some());
        assert!(
            !resource["required"]
                .as_array()
                .unwrap()
                .contains(&json!(field))
        );
        assert!(line.contains(&format!("`{field}`")), "{line}");
    }
    assert!(resource["properties"].get("name").is_none());
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[{
            "op":"bind_c_argument","symbol":"original","variant":"wrapped","argument":0,"value":0,"name":"unrecognized"
        }]}),
    );
    assert!(
        failed && diagnostic(&result, "invalid_arguments"),
        "{result}"
    );
    session.close();
}

#[test]
fn mcp_advertises_the_file_read_limits_checked_by_the_kernel() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("project.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, apply) = tool(
        &mut session,
        "describe",
        json!({"tool":"apply","detail":"full"}),
    );
    assert!(!failed, "{apply}");
    let read_limit = &apply["inputSchema"]["$defs"]["FileReadLimit"];
    let bounds = &read_limit["properties"]["max_bytes"];
    assert_eq!(read_limit["properties"]["scope"]["default"], "per_read");
    assert_eq!(bounds["minimum"], 0);
    assert_eq!(bounds["maximum"], u32::MAX);

    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
            insert(json!({"kind":"i32","value":0})),
            insert(json!({"kind":"block","statements":[]})),
            insert(json!({"kind":"function","name":"main","params":[],"returns":"i32","body":2,"result":1})),
            {"op":"set_entry","entry":3}
        ]}),
    );
    assert!(!failed, "{receipt}");
    let edit = |revision, limit| {
        json!({"revision":revision,"edits":[insert(json!({
            "kind":"requirement","statement":"Bound file reads","targets":[3],"file_read_limits":[limit]
        }))]})
    };
    let committed = fs::read(&path).unwrap();
    let overflow = u64::from(u32::MAX) + 1;
    for limit in [
        json!({"max_bytes":overflow}),
        json!({"scope":"per_read","max_bytes":overflow}),
        json!({"scope":"per_invocation","max_bytes":overflow}),
    ] {
        let (failed, result) = tool(&mut session, "apply", edit(1, limit));
        assert!(
            failed && diagnostic(&result, "invalid_arguments"),
            "{result}"
        );
        assert_eq!(fs::read(&path).unwrap(), committed);
    }
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        edit(1, json!({"max_bytes":u32::MAX})),
    );
    assert!(!failed, "{receipt}");
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        edit(2, json!({"scope":"per_invocation","max_bytes":u32::MAX})),
    );
    assert!(!failed, "{receipt}");
    session.close();
}

#[test]
fn mcp_discovers_tools_and_atomically_applies_edit_batches() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    assert_eq!(
        rpc(&mut session, "tools/list", json!({}))["error"]["code"],
        -32002
    );
    assert_eq!(session.raw(b"{")["error"]["code"], -32700);
    assert_eq!(
        initialize(&mut session, "2025-06-18")["result"]["protocolVersion"],
        "2025-06-18"
    );
    let listed = rpc(&mut session, "tools/list", json!({}));
    let tools = listed["result"]["tools"].as_array().unwrap();
    let (error, definition) = tool(
        &mut session,
        "describe",
        json!({"tool":"apply","detail":"full"}),
    );
    assert!(!error, "{definition}");
    let schema = &definition["inputSchema"];
    let definitions = &schema["$defs"];
    let nodes = &definitions["Node"];
    let edit = schema_variant(
        &schema["properties"]["edits"]["items"],
        "op",
        "update_native_archive",
    );
    let completion = schema_variant(
        &schema["properties"]["edits"]["items"],
        "op",
        "complete_pinned_result",
    );
    assert_eq!(completion["additionalProperties"], false);
    assert_eq!(
        completion["oneOf"],
        json!([{"required":["requirement"]},{"required":["module"]}])
    );
    let archive = schema_variant(nodes, "kind", "native_archive");
    assert_eq!(archive["properties"]["targets"]["type"], "object");
    assert_eq!(
        archive["properties"]["targets"]["properties"],
        edit["properties"]["targets"]["properties"]
    );
    assert_eq!(
        definitions["CBufferResult"]["required"],
        json!(["record", "returned", "lengths"])
    );
    assert!(
        definitions["CAbiType"]["enum"]
            .as_array()
            .unwrap()
            .contains(&json!("mutable_u8_bytes"))
    );
    assert_eq!(
        definitions["CScalar"]["enum"],
        json!(["i32", "u32", "i64", "size", "f64"])
    );
    assert_eq!(
        definitions["CReleaseStatus"]["enum"],
        json!(["i32", "u32", "i64", "size"])
    );
    assert_eq!(
        definitions["CAcquisitionParameter"]["enum"],
        json!([
            "i32",
            "u32",
            "i64",
            "size",
            "f64",
            "const_bytes",
            "const_u8_bytes",
            "const_char_bytes"
        ])
    );
    assert_eq!(
        schema_variant(nodes, "kind", "c_import")["properties"]["non_null_empty"]["uniqueItems"],
        true
    );
    assert_eq!(
        definitions["RepeatedByte"]["properties"]["count"]["maximum"],
        8 * 1024 * 1024
    );
    let contents = definitions["FileContents"]["anyOf"].as_array().unwrap();
    assert!(contents.iter().any(|shape| shape["type"] == "string"));
    let bytes = contents
        .iter()
        .find(|shape| shape["type"] == "array")
        .unwrap();
    assert_eq!(bytes["maxItems"], 8 * 1024 * 1024);
    assert_eq!(
        bytes["items"],
        json!({"type":"integer","minimum":0,"maximum":255})
    );
    assert!(
        definitions["FileCheck"]["properties"]["expect"]["additionalProperties"]["anyOf"]
            .as_array()
            .unwrap()
            .iter()
            .any(|shape| shape["type"] == "null")
    );
    assert_eq!(
        tools
            .iter()
            .map(|tool| tool["name"].as_str().unwrap())
            .collect::<Vec<_>>(),
        [
            "overview",
            "nodes",
            "describe",
            "apply",
            "build",
            "verify",
            "deliver",
            "recover",
            "review",
            "inspect_c_header",
            "alias_c_export"
        ]
    );
    assert_eq!(
        rpc(&mut session, "tools/call", json!({"name":"unknown"}))["error"]["code"],
        -32602
    );
    let (failed, description) = tool(&mut session, "describe", json!({}));
    assert!(
        !failed
            && description["nodes"]
                .as_str()
                .unwrap()
                .contains("`function`")
    );
    let plain = tool(&mut session, "overview", json!({})).1;
    let (failed, mut bundled) = tool(&mut session, "overview", json!({"include_node_guide":true}));
    assert!(!failed);
    let guide = bundled
        .as_object_mut()
        .unwrap()
        .remove("node_guide")
        .unwrap();
    assert_eq!(guide, description["nodes"]);
    assert!(
        guide
            .as_str()
            .unwrap()
            .contains("`requirements` / `definition` のいずれか")
    );

    let node_guide = guide.as_str().unwrap();
    let fold_row = node_guide
        .lines()
        .find(|line| line.starts_with("| `fold_file` |"))
        .expect("fold node in the generated guide");
    let columns: Vec<_> = fold_row.split('|').collect();
    assert!(columns[2].contains("`path` / `range` のいずれか"));
    assert!(columns[2].contains("`byte` / `line` / `block` のいずれか"));
    assert!(columns[3].contains("`stdin_max_bytes`"));
    for field in ["`byte`", "`line`", "`block`"] {
        assert!(!columns[3].contains(field));
    }

    assert_eq!(bundled, plain);
    let (failed, verification) = tool(&mut session, "verify", json!({}));
    assert!(!failed, "{verification}");
    assert_eq!(verification["revision"], 0);
    assert_eq!(verification["execution"], Value::Null);
    assert_eq!(verification["checks"], json!([]));

    let setup = vec![
        insert(
            json!({"kind":"function","name":"main","params":[],"body":2,"returns":"i32","result":3}),
        ),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"i32","value":5})),
        insert(
            json!({"kind":"requirement","statement":"The program returns five", "exit_code":5, "targets":[1,3]}),
        ),
        json!({"op":"set_entry","entry":1}),
    ];
    let result = tool(&mut session, "apply", json!({"revision":0,"edits":setup}));
    assert!(!result.0);
    assert_eq!(result.1["revision"], 1);
    assert_eq!(result.1["inserted"][3], json!({"id":4,"edit":3}));
    let snapshot = fs::read(&path).unwrap();

    let failed = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            insert(json!({"kind":"bool","value":true})),
            {"op":"remove","id":999}
        ]}),
    );
    assert!(failed.0 && diagnostic(&failed.1, "missing_node"));
    assert_eq!(failed.1["diagnostics"][0]["edit"], 1);
    let failed = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":3,"node":{"kind":"bool","value":true}}
        ]}),
    );
    assert!(failed.0 && diagnostic(&failed.1, "type_mismatch"));
    assert_eq!(fs::read(&path).unwrap(), snapshot);
    let stale = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[{"op":"remove","id":3}]}),
    );
    assert!(stale.0 && diagnostic(&stale.1, "stale_revision"));

    let view = tool(&mut session, "overview", json!({})).1;
    assert_eq!(view["next_id"], 5);
    assert_eq!(view["revision"], 1);
    let selected = tool(&mut session, "nodes", json!({"ids":[3],"incoming_to":3})).1;
    assert_eq!(
        selected["nodes"],
        json!([{"id":3,"node":{"kind":"i32","value":5}}])
    );
    assert_eq!(
        selected["incoming"]["sources"],
        json!([{"id":1,"kind":"containment"},{"id":4,"kind":"requirement"}])
    );
    let (failed, contextual) = tool(
        &mut session,
        "nodes",
        json!({"incoming_to":3,"incoming_context":true}),
    );
    assert!(!failed, "{contextual}");
    let sources = contextual["incoming"]["sources"].as_array().unwrap();
    assert_eq!(sources[0]["node"]["kind"], "function");
    assert_eq!(sources[0]["parent"], Value::Null);
    assert_eq!(sources[1]["node"]["kind"], "requirement");
    assert_eq!(sources[1]["parent"], Value::Null);
    assert!(
        tool(
            &mut session,
            "nodes",
            json!({"ids":[3],"incoming_context":true})
        )
        .0
    );
    let rejected = tool(&mut session, "build", json!({"output":"../outside"}));
    assert!(rejected.0 && diagnostic(&rejected.1, "invalid_output"));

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
        let compiled = tool(&mut session, "build", json!({"output":"output"}));
        assert!(!compiled.0, "{compiled:?}");
        assert_eq!(
            Command::new(temp.path().join("output"))
                .status()
                .unwrap()
                .code(),
            Some(5)
        );
        assert_eq!(
            tool(&mut session, "verify", json!({})).1["checks"][0]["passed"],
            true
        );
        let edit = json!({"op":"replace","id":3,"node":{"kind":"i32","value":7}});
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"verify":true,"edits":[edit]}),
        );
        assert!(failed && diagnostic(&result, "acceptance_failed"));
        assert_eq!(result["diagnostics"][0]["node"], 4);
        assert_eq!(
            result["diagnostics"][0]["acceptance"],
            json!({"expected_exit_code":5,"actual":{"status":"exited","code":7}})
        );
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"verify":true,"edits":[{"op":"remove","id":4}]}),
        );
        assert!(failed && diagnostic(&result, "no_executable_requirements"));
        assert_eq!(fs::read(&path).unwrap(), snapshot);
        let (failed, result) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"verify":true,"edits":[edit,
                {"op":"replace","id":4,"node":{"kind":"requirement","statement":"Return seven","targets":[1],"exit_code":7}}
            ]}),
        );
        assert!(!failed, "{result}");
        assert_eq!(result["revision"], 2);
        assert_eq!(result["verified_requirements"], json!([4]));
        assert_eq!(
            tool(&mut session, "verify", json!({})).1["checks"][0]["passed"],
            true
        );
    }
    session.close();
}

fn create_paged_graph(session: &mut Session) -> Vec<usize> {
    let mut edits = vec![
        insert(
            json!({"kind":"function","name":"callee","params":[],"body":2,"returns":"i32","result":3}),
        ),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"i32","value":0})),
    ];
    for i in 0..21 {
        let id = 4 + 3 * i;
        edits.extend([
            insert(json!({"kind":"function","name":format!("caller_{i}"),"params":[],"body":id+1,"returns":"i32","result":id+2})),
            insert(json!({"kind":"block","statements":[]})),
            insert(json!({"kind":"call","function":1,"args":[]})),
        ]);
    }
    let mut statements = Vec::new();
    for i in 0..33 {
        let id = 67 + 2 * i;
        statements.push(id);
        edits.extend([
            insert(json!({"kind":"let","name":format!("local_{i}"),"ty":"i32","value":id+1})),
            insert(json!({"kind":"i32","value":i})),
        ]);
    }
    edits.push(json!({"op":"replace","id":2,"node":{"kind":"block","statements":statements}}));
    let built = tool(session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!built.0, "{built:?}");
    statements
}

#[test]
fn mcp_incoming_filters_before_paging() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    create_paged_graph(&mut session);
    let edits: Vec<_> = (0..22)
        .map(|i| insert(json!({"kind":"requirement","targets":[1],"statement":format!("R{i}")})))
        .collect();
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":1,"edits":edits}));
    assert!(!failed, "{receipt}");

    let (_, mixed) = tool(&mut session, "nodes", json!({"incoming_to":1}));
    assert!(
        mixed["incoming"]["sources"]
            .as_array()
            .unwrap()
            .iter()
            .all(|source| source["kind"] == "call")
    );
    let (_, first) = tool(
        &mut session,
        "nodes",
        json!({"incoming_to":1,"incoming_kind":"requirement"}),
    );
    assert_eq!(first["incoming"]["sources"].as_array().unwrap().len(), 20);
    assert_eq!(first["incoming"]["sources"][0]["id"], 133);
    assert_eq!(first["incoming"]["next_after"], 152);
    let (_, last) = tool(
        &mut session,
        "nodes",
        json!({"incoming_to":1,"incoming_kind":"requirement",
               "after":first["incoming"]["next_after"],"incoming_context":true}),
    );
    let tail = last["incoming"]["sources"].as_array().unwrap();
    assert_eq!(tail.len(), 2);
    assert_eq!(tail[0]["id"], 153);
    assert_eq!(tail[1]["node"]["statement"], "R21");
    assert!(last["incoming"]["next_after"].is_null());

    let (failed, response) = tool(
        &mut session,
        "nodes",
        json!({"ids":[1],"incoming_kind":"requirement"}),
    );
    assert!(failed && diagnostic(&response, "invalid_arguments"));
    session.close();
}

#[test]
fn mcp_queries_use_stable_bounded_pages() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    create_paged_graph(&mut session);
    let found = tool(
        &mut session,
        "overview",
        json!({"names":["caller_20","caller_2","unavailable"]}),
    )
    .1;
    let names: Vec<_> = found["roots"]
        .as_array()
        .unwrap()
        .iter()
        .map(|root| root["name"].as_str().unwrap())
        .collect();
    assert_eq!(names, ["caller_2", "caller_20"]);
    assert_eq!(found["next_after"], Value::Null);
    assert_eq!(found["revision"], 1);
    let empty = tool(&mut session, "overview", json!({"names":["caller"]})).1;
    assert_eq!(empty["roots"], json!([]));
    for (name, args, scope, items, last_size) in [
        ("overview", json!({}), None, "roots", 2),
        (
            "nodes",
            json!({"incoming_to":1}),
            Some("incoming"),
            "sources",
            1,
        ),
    ] {
        let first = tool(&mut session, name, args.clone()).1;
        let page = if let Some(scope) = scope {
            &first[scope]
        } else {
            &first
        };
        assert_eq!(page[items].as_array().unwrap().len(), 20);
        let mut continuation = args;
        continuation["after"] = page["next_after"].clone();
        let second = tool(&mut session, name, continuation).1;
        let page = if let Some(scope) = scope {
            &second[scope]
        } else {
            &second
        };
        assert_eq!(page[items].as_array().unwrap().len(), last_size);
        assert_eq!(page["next_after"], Value::Null);
    }
    let first = tool(&mut session, "nodes", json!({"subtree":1})).1;
    let first_page = &first["subtree"];
    assert_eq!(first_page["nodes"].as_array().unwrap().len(), 64);
    let second = tool(
        &mut session,
        "nodes",
        json!({"subtree":1,"after":first_page["next_after"]}),
    )
    .1;
    assert_eq!(second["subtree"]["nodes"].as_array().unwrap().len(), 5);
    assert_eq!(second["subtree"]["next_after"], Value::Null);
    let (failed, full) = tool(
        &mut session,
        "nodes",
        json!({"subtree":1,"subtree_limit":128}),
    );
    assert!(!failed, "{full}");
    let mut expected = first_page["nodes"].as_array().unwrap().clone();
    expected.extend_from_slice(second["subtree"]["nodes"].as_array().unwrap());
    assert_eq!(full["subtree"]["nodes"], json!(expected));
    assert_eq!(full["subtree"]["next_after"], Value::Null);
    let (failed, preview) = tool(
        &mut session,
        "nodes",
        json!({"subtree":1,"max_depth":1,"subtree_limit":2}),
    );
    assert!(!failed, "{preview}");
    assert_eq!(preview["subtree"]["nodes"], json!(expected[..2]));
    assert_eq!(preview["subtree"]["next_after"], 2);
    let (failed, continuation) = tool(
        &mut session,
        "nodes",
        json!({"subtree":1,"max_depth":1,"subtree_limit":2,"after":2}),
    );
    assert!(!failed, "{continuation}");
    assert_eq!(continuation["subtree"]["nodes"], json!(expected[2..3]));
    assert_eq!(continuation["subtree"]["next_after"], Value::Null);
    let (failed, scoped) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":1,"max_depth":0},{"root":4,"max_depth":1}],"incoming_to":1}),
    );
    assert!(!failed, "{scoped}");
    assert_eq!(scoped["subtrees"][0]["nodes"], json!(expected[..1]));
    assert_eq!(scoped["subtrees"][0]["next_after"], Value::Null);
    assert_eq!(scoped["subtrees"][1]["nodes"].as_array().unwrap().len(), 3);
    assert_eq!(scoped["incoming"]["target"], 1);
    assert!(tool(&mut session, "nodes", json!({"ids":[1],"max_depth":0})).0);
    let (failed, excessive) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":1,"max_depth":129}]}),
    );
    assert!(failed && diagnostic(&excessive, "invalid_subtree_depth"));
    let (failed, matching) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":1,"matching":{"name":"local_32"}},
            {"root":1,"matching":{"literal":0},"after":3},
            {"root":1,"matching":{"literal":false}},
            {"root":1,"matching":{"name":"callee"},"max_depth":0},
            {"root":1,"matching":{"literal":0},"max_depth":1}]}),
    );
    assert!(!failed, "{matching}");
    let pages = matching["subtrees"].as_array().unwrap();
    let local = &pages[0]["nodes"][0];
    assert_eq!(local["id"], 131);
    assert_eq!(local["parent"]["id"], 2);
    assert_eq!(local["parent"]["node"]["kind"], "block");
    let literal = &pages[1]["nodes"][0];
    assert_eq!(literal["id"], 68);
    assert_eq!(literal["parent"]["id"], 67);
    assert_eq!(pages[2]["nodes"], json!([]));
    assert_eq!(pages[3]["nodes"][0]["id"], 1);
    assert!(pages[3]["nodes"][0].get("parent").unwrap().is_null());
    assert_eq!(pages[4]["nodes"].as_array().unwrap().len(), 1);
    assert_eq!(pages[4]["nodes"][0]["id"], 3);
    assert_eq!(pages[4]["nodes"][0]["parent"]["id"], 1);
    let filter = json!({"subtree":1,"matching":{"literal":0},"subtree_limit":1});
    let (failed, match_page) = tool(&mut session, "nodes", filter.clone());
    assert!(!failed, "{match_page}");
    assert_eq!(match_page["subtree"]["next_after"], 3);
    let mut filter = filter;
    filter["after"] = match_page["subtree"]["next_after"].clone();
    let (failed, next) = tool(&mut session, "nodes", filter);
    assert!(!failed, "{next}");
    assert_eq!(next["subtree"]["nodes"], pages[1]["nodes"]);
    assert!(next["subtree"]["next_after"].is_null());
    for request in [
        json!({"ids":[1],"matching":{"name":"callee"}}),
        json!({"subtree":1,"matching":{}}),
        json!({"subtree":1,"matching":{"name":"callee","literal":0}}),
        json!({"subtree":1,"matching":{"literal":2147483648_i64}}),
    ] {
        let (failed, report) = tool(&mut session, "nodes", request);
        assert!(
            failed && diagnostic(&report, "invalid_arguments"),
            "{report}"
        );
    }
    let (failed, batch) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":4},{"root":1}],"subtree_limit":4}),
    );
    assert!(!failed, "{batch}");
    for page in batch["subtrees"].as_array().unwrap() {
        assert_eq!(page["nodes"].as_array().unwrap().len(), 2);
        assert_eq!(page["next_after"], page["nodes"][1]["id"]);
    }
    let (failed, batch) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":1},{"root":4}],"subtree_limit":72}),
    );
    assert!(!failed, "{batch}");
    assert_eq!(batch["subtrees"][0], full["subtree"]);
    assert_eq!(batch["subtrees"][1]["root"], 4);
    assert_eq!(batch["subtrees"][1]["nodes"].as_array().unwrap().len(), 3);
    assert_eq!(batch["subtrees"][1]["next_after"], Value::Null);
    let (failed, batch) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":4,"after":6},{"root":1}],"subtree_limit":2}),
    );
    assert!(!failed, "{batch}");
    assert_eq!(batch["subtrees"][0]["nodes"], json!([]));
    assert_eq!(batch["subtrees"][0]["next_after"], Value::Null);
    assert_eq!(batch["subtrees"][1]["nodes"].as_array().unwrap().len(), 2);
    assert_eq!(batch["subtrees"][1]["next_after"], 2);
    for request in [
        json!({"subtree":1,"subtree_limit":0}),
        json!({"subtree":1,"subtree_limit":129}),
        json!({"subtrees":[{"root":4},{"root":1}],"subtree_limit":1}),
    ] {
        let (failed, report) = tool(&mut session, "nodes", request);
        assert!(failed, "{report}");
        assert_eq!(report["diagnostics"][0]["code"], "invalid_subtree_limit");
    }
    assert!(tool(&mut session, "nodes", json!({"ids":[1],"subtree_limit":4})).0);
    let caller = tool(&mut session, "nodes", json!({"subtree":4})).1;
    let ids: Vec<_> = caller["subtree"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .map(|entry| entry["id"].as_u64().unwrap())
        .collect();
    assert_eq!(ids, [4, 5, 6]);
    assert!(tool(&mut session, "nodes", json!({"subtree":1,"incoming_to":1})).0);
    let (failed, batch) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":4},{"root":1}],"incoming_to":1,"ids":[3]}),
    );
    assert!(!failed, "{batch}");
    assert_eq!(batch["revision"], 1);
    assert_eq!(batch["nodes"][0]["id"], 3);
    let pieces = batch["subtrees"].as_array().unwrap();
    assert_eq!(pieces[0], caller["subtree"]);
    assert_eq!(pieces[1]["root"], 1);
    assert_eq!(
        pieces[1]["nodes"],
        json!(first_page["nodes"].as_array().unwrap()[..32])
    );
    let (failed, continuation) = tool(
        &mut session,
        "nodes",
        json!({"subtrees":[{"root":1,"after":pieces[1]["next_after"]}],
            "incoming_to":1,"after":batch["incoming"]["next_after"]}),
    );
    assert!(!failed, "{continuation}");
    assert_eq!(
        continuation["subtrees"][0]["nodes"]
            .as_array()
            .unwrap()
            .len(),
        37
    );
    assert!(continuation["subtrees"][0]["next_after"].is_null());
    assert_eq!(
        continuation["incoming"]["sources"],
        json!([{"id":66,"kind":"call"}])
    );
    assert!(continuation["incoming"]["next_after"].is_null());
    let (failed, contextual) = tool(
        &mut session,
        "nodes",
        json!({"incoming_to":1,"after":63,"incoming_context":true}),
    );
    assert!(!failed, "{contextual}");
    let source = &contextual["incoming"]["sources"][0];
    assert_eq!(source["id"], 66);
    assert_eq!(
        source["node"],
        json!({"kind":"call","function":1,"args":[]})
    );
    assert_eq!(source["parent"]["id"], 64);
    assert_eq!(source["parent"]["node"]["result"], 66);
    assert!(tool(&mut session, "nodes", json!({"subtrees":[] })).0);
    assert!(
        tool(
            &mut session,
            "nodes",
            json!({"subtrees":vec![json!({"root":1});9]})
        )
        .0
    );
    assert!(
        tool(
            &mut session,
            "nodes",
            json!({"subtrees":[{"root":4,"after":0}]})
        )
        .0
    );
    session.close();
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
fn mcp_binds_a_c_scalar_argument_without_changing_the_original_signature() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits = [
        insert(json!({"kind":"parameter","name":"data","ty":"byte_view"})),
        insert(json!({"kind":"parameter","name":"seed","ty":"i32"})),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"read","binding":2})),
        insert(
            json!({"kind":"function","name":"seeded","params":[1,2],"body":3,"returns":"i32","result":4}),
        ),
        insert(json!({"kind":"module","name":"api","functions":[5],"exports":[5]})),
        insert(
            json!({"kind":"c_export","symbol":"seeded","function":5,"signature":{"params":["const_bytes","u32"],"returns":"u32"}}),
        ),
        insert(
            json!({"kind":"requirement","retained":true,"statement":"Keep all seed bits","targets":[5],"inputs":[[], -1],"expected_result":-1}),
        ),
        insert(
            json!({"kind":"requirement","retained":true,"statement":"Observe the same C bits",
            "targets":[7],"inputs":[[], -1],"expected_result":-1}),
        ),
        insert(
            json!({"kind":"requirement","retained":true,"statement":"Observe a different seed",
            "targets":[5],"inputs":[[], 3],"expected_result":3}),
        ),
    ];
    let initial = tool(
        &mut session,
        "apply",
        json!({"revision":0,"verify":true,"edits":edits}),
    );
    assert!(!initial.0, "{initial:?}");
    let mut binding =
        json!({"op":"bind_c_argument","symbol":"seeded","variant":"bound","argument":0,"value":-1});
    let before = fs::read(&path).unwrap();
    let rejected = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[binding]}),
    );
    assert!(
        rejected.0 && diagnostic(&rejected.1, "invalid_bound_argument"),
        "{rejected:?}"
    );
    assert_eq!(fs::read(&path).unwrap(), before);

    binding["argument"] = json!(1);
    binding["inherit_examples"] = json!(true);
    let (failed, result) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":[binding]}),
    );
    assert!(!failed, "{result}");
    let export = result["inserted"][0]["id"].clone();
    assert_eq!(result["refactorings"][0]["inherited_examples"], 1);
    let read = tool(&mut session, "nodes", json!({"ids":[7,export]})).1;
    assert_eq!(
        read["nodes"][0]["node"]["signature"]["params"],
        json!(["const_bytes", "u32"])
    );
    assert_eq!(
        read["nodes"][1]["node"]["signature"]["params"],
        json!(["const_bytes"])
    );
    let report = tool(&mut session, "verify", json!({"summary":true})).1;
    assert_eq!(report["native_checks"], 4);
    assert_eq!(report["failed"], 0);
    assert!(report.get("function_checks").is_none());
    let verified = tool(&mut session, "verify", json!({})).1;
    let inherited = &verified["function_checks"][3];
    assert_eq!(inherited["actual"], -1);
    assert_eq!(inherited["c_export"], export);
    session.close();
}

#[test]
fn mcp_named_overview_projects_signatures_and_keeps_large_details_on_demand() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let long_name = "\"".repeat(1100);
    let edits = [
        insert(
            json!({"kind":"function","name":"large","params":[2],"body":3,"returns":"bool","result":4}),
        ),
        insert(json!({"kind":"parameter","name":long_name,"ty":"bool"})),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"bool","value":true})),
        insert(
            json!({"kind":"function","name":"process_packet","params":[6,7],"body":8,"returns":"bool","result":9}),
        ),
        insert(json!({"kind":"parameter","name":"buffer","ty":"byte_view"})),
        insert(json!({"kind":"parameter","name":"enabled","ty":"bool"})),
        insert(json!({"kind":"block","statements":[]})),
        insert(json!({"kind":"bool","value":true})),
    ];
    let (failed, committed) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{committed}");

    let query = json!({"names":["large","process_packet"]});
    let summary = tool(&mut session, "overview", query.clone()).1;
    assert_eq!(summary["revision"], 1);
    assert_eq!(
        summary["roots"],
        json!([
            {"id":1,"kind":"function","name":"large","returns":"bool","parameter_count":1},
            {"id":5,"kind":"function","name":"process_packet","returns":"bool","parameter_count":2,
             "parameters":[{"name":"buffer","type":"byte_view"},{"name":"enabled","type":"bool"}]}
        ])
    );
    assert!(summary.get("nodes").is_none());
    assert!(summary.get("partial").is_none());

    let unfocused = tool(&mut session, "overview", json!({})).1;
    assert!(unfocused["roots"][1].get("parameters").is_none());
    let body = tool(&mut session, "nodes", json!({"subtree":1})).1;
    assert_eq!(body["subtree"]["nodes"][1]["node"]["name"], long_name);

    let mut explicit = query;
    explicit["include_nodes"] = json!(true);
    let expanded = tool(&mut session, "overview", explicit).1;
    assert_eq!(expanded["nodes"]["2"]["name"], long_name);
    assert!(expanded["roots"][1].get("parameters").is_none());

    let (failed, renamed) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[{"op":"replace","id":5,"node":{
            "kind":"function","name":"check_packet","params":[6,7],"body":8,"returns":"bool","result":9
        }}]}),
    );
    assert!(!failed, "{renamed}");
    let names = json!(["process_packet", "check_packet", "large"]);
    let (failed, current) = tool(&mut session, "overview", json!({"names":names,"after":1}));
    assert!(!failed, "{current}");
    assert_eq!(current["roots"].as_array().unwrap().len(), 1);
    assert_eq!(current["roots"][0]["name"], "check_packet");
    assert_eq!(current["roots"][0]["id"], 5);
    session.close();
}

#[test]
fn component_reports_only_requested_symbols_after_reallocation() {
    let dir = tempfile::tempdir().unwrap();
    let component = json!({"format":1,"entry":50,"nodes":{
        "10":{"kind":"parameter","name":"value","ty":"i32"},
        "20":{"kind":"block","statements":[]},
        "30":{"kind":"read","binding":10},
        "50":{"kind":"function","name":"main","params":[10],"body":20,"result":30,"returns":"i32"}
    }});
    for (suffix, preallocate) in [("first", false), ("second", true)] {
        let project = dir.path().join(suffix);
        fs::create_dir(&project).unwrap();
        fs::write(project.join("main.component.json"), component.to_string()).unwrap();
        let path = project.join("project.spg.json");
        let mut agent = Session::open_as("mcp", &path);
        initialize(&mut agent, "2025-06-18");
        let assemble = |symbols| json!({"op":"assemble_component","component":"main.component.json","symbols":symbols});
        let (error, invalid) = tool(
            &mut agent,
            "apply",
            json!({"revision":0,"edits":[assemble([10,40])]}),
        );
        assert!(
            error && diagnostic(&invalid, "unresolved_component_symbol"),
            "{invalid}"
        );
        assert!(!path.exists());
        let mut edits = Vec::new();
        if preallocate {
            edits.push(insert(
                json!({"kind":"module","name":"independent","functions":[],"exports":[]}),
            ));
        }
        edits.push(assemble([10, 50]));
        let (error, result) = tool(
            &mut agent,
            "apply",
            json!({"revision":0,"edits":edits,"receipt":"summary"}),
        );
        assert!(!error, "{result}");
        let report = &result["refactorings"][0]["assembled_component"];
        let first = 1 + u32::from(preallocate);
        assert_eq!(report["symbols"], json!({"10":first,"50":first+3}));
        let (error, entry) = tool(&mut agent, "overview", json!({"view":"entry_contract"}));
        assert!(!error, "{entry}");
        assert_eq!(entry["entry"], report["symbols"]["50"]);
        assert_eq!(
            entry["positionals"][0]["parameter"],
            report["symbols"]["10"]
        );
    }
}

#[test]
fn component_dependencies_check_transitive_pins_and_share_equal_modules() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-06-18");
    let leaf = |value| {
        json!({"format":1,"nodes":{
            "10":{"kind":"module","name":"leaf","functions":[20],"exports":[20]},
            "20":{"kind":"function","name":"value","params":[],"body":30,"result":40,"returns":"i32"},
            "30":{"kind":"block","statements":[]},
            "40":{"kind":"i32","value":value}
        }})
    };
    let write = |file, source: &Value| write_component(dir.path(), file, source);
    let pin = write("leaf.component.json", &leaf(7));
    let dependency = |module: &str, source: &Value| json!({"module":module,"source":source,"bindings":{"100":{"kind":"function","name":"value"}}});
    let bridge = write(
        "bridge.component.json",
        &json!({"format":1,"dependencies":[dependency("leaf",&pin)],"nodes":{
            "4":{"kind":"module","name":"bridge","functions":[5],"exports":[5]},
            "5":{"kind":"function","name":"run","params":[],"body":6,"result":7,"returns":"i32"},
            "6":{"kind":"block","statements":[]},
            "7":{"kind":"call","function":100,"args":[]}
        }}),
    );
    let root = |direct: &Value| {
        json!({"format":1,"dependencies":[
            {"module":"bridge","source":bridge,"bindings":{}}, dependency("leaf",direct)
        ],"nodes":{}})
    };
    let assemble = json!({"revision":0,"edits":[{"op":"assemble_component","component":"root.component.json","symbols":[100]}]});
    write("root.component.json", &root(&pin));
    write("leaf.component.json", &leaf(8));
    let (error, rejected) = tool(&mut session, "apply", assemble.clone());
    assert!(
        error && diagnostic(&rejected, "component_source_changed"),
        "{rejected}"
    );
    assert!(!path.exists());

    write("leaf.component.json", &leaf(7));
    let alternative = write("alternative.component.json", &leaf(8));
    write("root.component.json", &root(&alternative));
    let (error, conflicting) = tool(&mut session, "apply", assemble.clone());
    assert!(
        error && diagnostic(&conflicting, "module_base_mismatch"),
        "{conflicting}"
    );
    assert!(!path.exists());

    let mut draft = Session::open(&dir.path().join("working.spg.json"));
    draft.ok(json!({"op":"begin","revision":0}));
    let before = draft.ok(json!({"op":"inspect","view":"draft"}));
    let rejected = draft.ask(json!({"op":"assemble_component","component":"root.component.json"}));
    assert!(diagnostic(&rejected, "module_base_mismatch"), "{rejected}");
    assert_eq!(draft.ok(json!({"op":"inspect","view":"draft"})), before);
    draft.close();

    write("root.component.json", &root(&pin));
    let (error, report) = tool(&mut session, "apply", assemble);
    assert!(!error, "{report}");
    let state: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    let nodes = state["nodes"].as_object().unwrap();
    let [call]: [&Value; 1] = nodes
        .values()
        .filter(|node| node["kind"] == "call")
        .collect::<Vec<_>>()
        .try_into()
        .unwrap();
    assert_eq!(
        call["function"],
        report["refactorings"][0]["assembled_component"]["symbols"]["100"]
    );
    session.close();
}

fn write_component(directory: &std::path::Path, file: &str, source: &Value) -> Value {
    let bytes = serde_json::to_vec(source).unwrap();
    fs::write(directory.join(file), &bytes).unwrap();
    json!({"component":file,"sha256":super::sha256(&bytes)})
}

#[test]
fn component_updates_follow_authored_ids_and_keep_caller_references() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut agent = Session::open_as("mcp", &path);
    initialize(&mut agent, "2025-06-18");
    let write = |file, source: &Value| write_component(dir.path(), file, source);
    let base = json!({"format":1,"nodes":{
        "10":{"kind":"module","name":"library","functions":[20],"exports":[20]},
        "20":{"kind":"function","name":"value","params":[21,22],"body":30,"result":40,"returns":"i32"},
        "21":{"kind":"parameter","name":"first","ty":"bool","role":61},
        "22":{"kind":"parameter","name":"second","ty":"bool"},
        "30":{"kind":"block","statements":[]},
        "40":{"kind":"i32","value":7},
        "61":{"kind":"parameter_role","key":"test.library/first","name":"first value","ty":"bool"}
    }});
    let from = write("old.component.json", &base);
    let root = json!({"format":1,"dependencies":[{
        "module":"library","source":from,"bindings":{
            "100":{"kind":"function","name":"value"},
            "101":{"kind":"parameter_role","function":"value","key":"test.library/first"}}
    }],"entry":1,"nodes":{
        "1":{"kind":"function","name":"main","params":[6],"body":2,"result":3,"returns":"i32"},
        "2":{"kind":"block","statements":[]},
        "3":{"kind":"call","function":100,"args":[4,5]},
        "4":{"kind":"read","binding":6},
        "5":{"kind":"bool","value":false},
        "6":{"kind":"parameter","name":"flag","ty":"bool","role":101}
    }});
    write("main.component.json", &root);
    let (error, assembled) = tool(
        &mut agent,
        "apply",
        json!({"revision":0,"edits":[{
            "op":"assemble_component","component":"main.component.json","symbols":[1,3,6,100,101]
        }]}),
    );
    assert!(!error, "{assembled}");
    let symbols = &assembled["refactorings"][0]["assembled_component"]["symbols"];
    let saved = fs::read(&path).unwrap();
    let before: Value = serde_json::from_slice(&saved).unwrap();
    let mut newer = base;
    newer["nodes"]["10"]["functions"] = json!([20, 11]);
    newer["nodes"]["11"] = json!({"kind":"function","name":"new_internal","params":[14],"body":12,"result":13,"returns":"i32"});
    newer["nodes"]["12"] = json!({"kind":"block","statements":[]});
    newer["nodes"]["13"] = json!({"kind":"i32","value":3});
    newer["nodes"]["14"] = json!({"kind":"parameter","name":"new_flag","ty":"bool","role":6});
    newer["nodes"]["6"] = json!({"kind":"parameter_role","key":"test.library/internal","name":"internal flag","ty":"bool"});
    let to = write("new.component.json", &newer);
    let mut reordered = newer.clone();
    reordered["nodes"]["20"]["params"] = json!([22, 21]);
    let reordered = write("reordered.component.json", &reordered);
    let edit =
        |target: &Value| json!({"op":"update_module","module":"library","from":from,"to":target});
    let (error, refused) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[edit(&reordered)]}),
    );
    assert!(
        error && diagnostic(&refused, "module_api_changed"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);

    let (error, updated) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[edit(&to)]}),
    );
    assert!(!error, "{updated}");
    assert_eq!(
        updated["refactorings"][0]["updated_module"]["exports"]["value"],
        symbols["100"]
    );
    newer["nodes"]["40"]["value"] = json!(8);
    newer["nodes"]["61"]["name"] = json!("updated label");
    let next = write("next.component.json", &newer);
    let (error, updated) = tool(
        &mut agent,
        "apply",
        json!({"revision":2,"edits":[{
            "op":"update_module","module":"library","from":to,"to":next
        }]}),
    );
    assert!(!error, "{updated}");
    assert_eq!(
        updated["refactorings"][0]["updated_module"]["exports"]["value"],
        symbols["100"]
    );
    let after: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    for retained in ["1", "3", "6", "101"] {
        let node = symbols[retained].as_u64().unwrap().to_string();
        assert_eq!(after["nodes"][&node], before["nodes"][&node]);
    }
    agent.close();
}

#[test]
fn call_selection_checks_specified_boolean_inputs_and_retained_mode_guarantees() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("modes.spg.json");
    let mut draft = Session::open(&path);
    draft.ok(json!({"op":"begin","revision":0}));
    let module =
        draft.insert(json!({"kind":"module","name":"readers","functions":[],"exports":[]}));
    let roles = ["primary", "backup", "alternate", "diagnostic"].map(|name| {
        let ty = if matches!(name, "primary" | "backup") {
            "path"
        } else {
            "bool"
        };
        draft.insert(
            json!({"kind":"parameter_role","key":format!("readers/{name}"),"name":name,"ty":ty}),
        )
    });
    let mut candidates = Vec::new();
    let mut optional_paths = Vec::new();
    for (name, both) in [("both", true), ("mode_only", false)] {
        let params = [0, 1, 2, 3].map(|index| {
            let ty = if index < 2 { "path" } else { "bool" };
            draft.insert(json!({"kind":"parameter","name":format!("argument{index}"),"ty":ty,"role":roles[index]}))
        });
        let mode = draft.insert(json!({"kind":"read","binding":params[2]}));
        let condition = if both {
            let diagnostic = draft.insert(json!({"kind":"read","binding":params[3]}));
            draft.insert(json!({"kind":"binary","op":"or","left":mode,"right":diagnostic}))
        } else {
            mode
        };
        let source = draft.insert(json!({"kind":"read","binding":params[0]}));
        let substitute = draft.insert(json!({"kind":"read","binding":params[1]}));
        optional_paths.push(substitute.clone());
        let choose = draft.insert(json!({"kind":"if_value","condition":condition,
            "when_true":substitute,"when_false":source,"returns":"path"}));
        let data = draft.insert(json!({"kind":"byte_buffer","name":"data","source":choose}));
        let body = draft.insert(json!({"kind":"block","statements":[data]}));
        let result = draft.insert(json!({"kind":"byte_len","buffer":data}));
        let function = draft.insert(json!({"kind":"function","name":name,"params":params,
            "body":body,"result":result,"returns":"i32"}));
        draft.ok(json!({"op":"export_function","module":module,"function":function}));
        candidates.push(function);
    }
    let permitted = json!([{"effect":"read","role":roles[0]}]);
    let primary_mode = json!({"role":roles[2],"equals":false});
    let condition = draft.insert(
        json!({"kind":"requirement","targets":[candidates[1]],"retained":true,
        "statement":"Use only the main input in normal mode",
        "allowed_file_effects":{"when":primary_mode,"allow":permitted}}),
    );
    draft.ok(json!({"op":"commit"}));
    draft.close();

    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut query = |name, when: Value, retained| {
        let (failed, answer) = tool(
            &mut session,
            "overview",
            json!({
                "view":"public_api","module":"readers","names":[name],"for_call":{
                    "when":when,"allowed_file_effects":permitted,"require_retained":retained
                }
            }),
        );
        assert!(!failed, "{answer}");
        answer
    };
    let ordinary = json!([primary_mode,{"role":roles[3],"equals":false}]);
    assert_eq!(
        query("both", ordinary.clone(), false)["entry"]["id"],
        candidates[0]
    );
    assert_eq!(
        query("both", json!([primary_mode]), false)["coverage"]["forbidden_file_effect"],
        1
    );
    assert_eq!(
        query("both", ordinary, true)["coverage"]["missing_retained_file_policy"],
        1
    );

    let retained = query("mode_only", json!([primary_mode]), true);
    assert_eq!(retained["entry"]["file_contract"], condition);
    assert_eq!(
        retained["entry"]["file_policy_evidence"]["when"],
        primary_mode
    );
    let opposite = query("mode_only", json!([{"role":roles[2],"equals":true}]), true);
    assert_eq!(opposite["coverage"]["missing_retained_file_policy"], 1);
    let contradictory = query(
        "mode_only",
        json!([primary_mode,{"argument":2,"equals":true}]),
        false,
    );
    assert_eq!(contradictory["coverage"]["incompatible_signature"], 1);
    let (failed, saved) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[{
            "op":"replace","id":optional_paths[0],"node":{"kind":"hole","ty":"path"}
        }]}),
    );
    assert!(!failed, "{saved}");
    let (failed, incomplete) = tool(
        &mut session,
        "overview",
        json!({
            "view":"public_api","module":"readers","names":["both"],"for_call":{
                "when":[primary_mode,{"role":roles[3],"equals":false}],"allowed_file_effects":permitted
            }
        }),
    );
    assert!(!failed, "{incomplete}");
    assert_eq!(incomplete["status"], "unknown");
    assert_eq!(incomplete["unknown"][0]["reason"], "hole");
    session.close();
}

#[test]
fn entry_contract_scopes_file_roles_to_a_selected_call() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("mode.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let mut functions = Vec::new();
    for (name, reads_second) in [("copy", false), ("read_pair", true)] {
        let first = seed.insert(json!({"kind":"parameter","name":"first","ty":"path"}));
        let second = seed.insert(json!({"kind":"parameter","name":"second","ty":"path"}));
        let input = seed.insert(json!({"kind":"read","binding":first}));
        let other = seed.insert(json!({"kind":"read","binding":second}));
        let bytes = seed.insert(json!({"kind":"byte_buffer","name":"bytes","source":input}));
        let operation = if reads_second {
            json!({"kind":"byte_buffer","name":"other","source":other})
        } else {
            json!({"kind":"save_bytes","buffer":bytes,"path":other})
        };
        let end = seed.insert(operation);
        let body = seed.insert(json!({"kind":"block","statements":[bytes,end]}));
        let result = seed.insert(json!({"kind":"i32","value":0}));
        functions.push(seed.insert(
            json!({"kind":"function","name":name,"params":[first,second],
            "body":body,"result":result,"returns":"i32"}),
        ));
    }
    let left = seed.insert(json!({"kind":"parameter","name":"left","ty":"path"}));
    let right = seed.insert(json!({"kind":"parameter","name":"right","ty":"path"}));
    let mode = seed.insert(json!({"kind":"parameter","name":"mode","ty":"bool"}));
    let mut calls = Vec::new();
    for function in functions {
        let a = seed.insert(json!({"kind":"read","binding":left}));
        let b = seed.insert(json!({"kind":"read","binding":right}));
        calls.push(seed.insert(json!({"kind":"call","function":function,"args":[a,b]})));
    }
    let condition = seed.insert(json!({"kind":"read","binding":mode}));
    let result = seed.insert(json!({"kind":"if_value","condition":condition,
        "when_false":calls[0],"when_true":calls[1],"returns":"i32"}));
    let body = empty_block(&mut seed);
    let entry = seed.insert(
        json!({"kind":"function","name":"entry","params":[left,mode,right],
        "body":body,"result":result,"returns":"i32"}),
    );
    let candidate = seed.insert(json!({"kind":"parameter","name":"candidate","ty":"path"}));
    let accepted = seed.insert(json!({"kind":"bool","value":true}));
    let verifier_body = empty_block(&mut seed);
    let verifier = seed.insert(json!({"kind":"function","name":"verify_output",
        "params":[candidate],"body":verifier_body,"returns":"bool","result":accepted}));
    seed.insert(
        json!({"kind":"command_line","entry":entry,"positionals":[left,right],
        "help":"choose LEFT RIGHT\n","choice":{"parameter":mode,"option":"--mode",
        "when_false":"copy","when_true":"read","default":false}}),
    );
    seed.ok(json!({"op":"set_entry","entry":entry}));
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut agent = Session::open_as("mcp", &path);
    initialize(&mut agent, "2025-06-18");
    let request =
        |mode| json!({"view":"entry_contract","include_file_paths":true,"option_value":mode});
    let no_wrapper_diagnostic_in_calls = |agent: &mut Session| {
        let (error, function) = tool(
            agent,
            "overview",
            json!({"names":["entry"],"include_file_effects":true}),
        );
        assert!(!error, "{function}");
        assert_eq!(function["roots"][0]["id"], entry);
        assert!(
            function["roots"][0]["file_effects"]["stream_write"].is_null(),
            "{function}"
        );
    };
    let (error, copy) = tool(&mut agent, "overview", request("copy"));
    assert!(!error, "{copy}");
    assert_eq!(copy["effect_scope"]["scope"], "selected_call");
    assert_eq!(copy["file_paths"]["read"]["count"], 1);
    assert_eq!(copy["file_paths"]["read"]["origins"][0]["parameter"], left);
    assert_eq!(
        copy["file_paths"]["write"]["origins"][0]["parameter"],
        right
    );
    assert_eq!(copy["file_effects"]["write"]["first_call"], calls[0]);
    let (error, read) = tool(&mut agent, "overview", request("read"));
    assert!(!error, "{read}");
    assert_eq!(read["file_paths"]["read"]["count"], 2);
    assert_eq!(read["file_paths"]["write"]["count"], 0);
    assert_eq!(read["file_effects"]["read"]["first_call"], calls[1]);
    let (error, same) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","include_file_paths":true,
               "option_value":read["effect_scope"]["argument"]}),
    );
    assert!(!error, "{same}");
    assert_eq!(read["effect_scope"]["argument"], true);
    assert_eq!(same, read);
    let (error, unknown) = tool(&mut agent, "overview", request("unknown"));
    assert!(
        error && diagnostic(&unknown, "unknown_cli_option_value"),
        "{unknown}"
    );
    let graph: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let next = graph["next_id"].as_u64().unwrap();
    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[
            insert(json!({"kind":"byte_buffer","name":"prefix"})),
            insert(json!({"kind":"read","binding":left})),
            insert(json!({"kind":"save_bytes","buffer":next,"path":next+1})),
            {"op":"replace","id":body,"node":{"kind":"block","statements":[next,next+2]}}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, both) = tool(&mut agent, "overview", request("read"));
    assert!(!error, "{both}");
    assert_eq!(both["effect_scope"]["scope"], "whole_entry");
    assert_eq!(both["file_paths"]["write"]["count"], 2);

    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":body,"node":{"kind":"block","statements":[]}},
            {"op":"remove","id":next+2},
            {"op":"remove","id":next+1},
            {"op":"remove","id":next},
            insert(json!({
                "kind":"requirement","targets":[entry],
                "statement":"Protect inputs that were read",
                "publish_output_on_success":{"destination":right,"protect_completed_input_reads":true}
            }))
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, copy) = tool(&mut agent, "overview", request("copy"));
    assert!(!error, "{copy}");
    assert_eq!(copy["effect_scope"]["scope"], "selected_call");
    assert_eq!(copy["file_paths"]["read"]["count"], 1);
    assert_eq!(copy["file_paths"]["read"]["origins"][0]["parameter"], left);
    assert!(copy["file_effects"]["stream_write"].is_object(), "{copy}");
    no_wrapper_diagnostic_in_calls(&mut agent);

    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":3,"edits":[
            {"op":"replace","id":next+3,"node":{
                "kind":"requirement","targets":[entry],
                "statement":"Protect inputs that were read and require a candidate",
                "publish_output_on_success":{"destination":right,"protect_completed_input_reads":true,
                                             "verify_candidate":{"function":verifier}}
            }}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, read) = tool(&mut agent, "overview", request("read"));
    assert!(!error, "{read}");
    assert_eq!(read["effect_scope"]["scope"], "selected_call");
    assert!(read["file_effects"]["stream_write"].is_object(), "{read}");
    assert_eq!(read["file_paths"]["write"]["count"], 0);

    let (error, applied) = tool(
        &mut agent,
        "apply",
        json!({"revision":4,"edits":[
            {"op":"replace","id":next+3,"node":{
                "kind":"requirement","targets":[entry],
                "statement":"Require a candidate",
                "publish_output_on_success":{"destination":right,
                                             "verify_candidate":{"function":verifier}}
            }}
        ]}),
    );
    assert!(!error, "{applied}");
    let (error, executable) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","include_file_effects":true}),
    );
    assert!(!error, "{executable}");
    assert!(
        executable["file_effects"]["stream_write"].is_object(),
        "{executable}"
    );
    no_wrapper_diagnostic_in_calls(&mut agent);
}

#[test]
fn mcp_public_api_groups_saved_examples_and_keeps_their_details_available() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = Vec::new();
    for (module, exported) in [("atlas", true), ("birch", true), ("cedar", false)] {
        let parameter = edits.len() + 1;
        let body = parameter + 1;
        let result = parameter + 2;
        let function = parameter + 3;
        let exports = if exported { vec![function] } else { Vec::new() };
        for node in [
            json!({"kind":"parameter","name":"n","ty":"i32"}),
            json!({"kind":"block","statements":[]}),
            json!({"kind":"read","binding":parameter}),
            json!({"kind":"function","name":"normalize","params":[parameter],
                   "body":body,"result":result,"returns":"i32"}),
            json!({"kind":"module","name":module,"functions":[function],"exports":exports}),
        ] {
            edits.push(insert(node));
        }
    }
    for input in [-7, 27] {
        edits.push(insert(json!({"kind":"requirement","targets":[4],
                                 "statement":"Preserve the input","retained":true,
                                 "inputs":[input],"expected_result":input})));
    }
    edits.push(insert(json!({"kind":"requirement","targets":[4],
                             "statement":"詳".repeat(481)})));
    edits.push(insert(json!({"kind":"requirement","targets":[4,9],
                             "statement":"A shared requirement"})));
    for statement in ["Third", "Fourth", "Fifth"] {
        edits.push(insert(
            json!({"kind":"requirement","targets":[4],"statement":statement}),
        ));
    }
    edits.push(insert(
        json!({"kind":"requirement","targets":[4],"statement":"No file I/O",
                             "allowed_file_effects":[],"retained":true}),
    ));
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");

    let by_name = json!({"view":"public_api","names":["normalize"]});
    assert_eq!(
        tool(&mut session, "overview", by_name).1,
        json!({"revision":1,"next_after":null,
            "file_contracts":{"count":1,"items":[{
                "id":23,"retained":true,"selected_targets":[4],"permission_count":0,"allowed_file_effects":[]
            }]},
            "functions":[
            {"id":4,"module":{"id":5,"name":"atlas"},"name":"normalize",
             "parameters":[{"name":"n","type":"i32"}],"returns":"i32",
              "shared_requirements":[19],"requirements_omitted":true,"requirements":[
                 {"id":23,"retained":true,"evidence":"saved_condition","occurrences":1,
                  "statement":"No file I/O"},
                 {"id":16,"retained":true,"evidence":"saved_example","occurrences":2,
                  "statement":"Preserve the input"},
                 {"id":18,"retained":false,"evidence":"statement","occurrences":1,
                  "statement_omitted":true},
                 {"id":20,"retained":false,"evidence":"statement","occurrences":1,"statement":"Third"}
             ]},
            {"id":9,"module":{"id":10,"name":"birch"},"name":"normalize",
             "parameters":[{"name":"n","type":"i32"}],"returns":"i32","requirements":[],
             "shared_requirements":[19]}
        ]}),
    );
    let exact = tool(&mut session, "nodes", json!({"ids":[16]})).1;
    assert_eq!(exact["nodes"][0]["node"]["expected_result"], -7);
    let by_module = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":10}),
    )
    .1;
    assert_eq!(by_module["functions"].as_array().unwrap().len(), 1);
    assert_eq!(by_module["functions"][0]["id"], 9);
    assert_eq!(by_module["functions"][0]["requirements"], json!([]));
    assert_eq!(
        by_module["functions"][0]["shared_requirements"],
        json!([19])
    );
    assert!(by_module.get("file_contracts").is_none(), "{by_module}");
    assert_eq!(
        by_module,
        tool(
            &mut session,
            "overview",
            json!({"view":"public_api","module":"birch"})
        )
        .1
    );
    let (failed, missing) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"unknown"}),
    );
    assert!(failed && diagnostic(&missing, "name_not_found"));
    let regular = tool(&mut session, "overview", json!({"names":["normalize"]})).1;
    assert_eq!(regular["roots"].as_array().unwrap().len(), 3);

    for query in [
        json!({"view":"public_api"}),
        json!({"view":"public_api","names":["normalize"],"include_nodes":true}),
    ] {
        let (failed, diagnostics) = tool(&mut session, "overview", query);
        assert!(failed && diagnostic(&diagnostics, "invalid_arguments"));
    }
    session.close();
}

#[test]
fn mcp_public_c_api_keeps_alias_requirements_at_the_abi_boundary() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits = [
        json!({"kind":"function","name":"identity","params":[2],"body":3,"returns":"i32","result":4}),
        json!({"kind":"parameter","name":"n","ty":"i32"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"read","binding":2}),
        json!({"kind":"module","name":"codec","functions":[1],"exports":[1]}),
        json!({"kind":"c_export","symbol":"normalize","function":1,
               "signature":{"params":["u32"],"returns":"u32"}}),
        json!({"kind":"c_export","symbol":"normalize_legacy","function":1,"arity":1}),
        json!({"kind":"requirement","targets":[6],"statement":"Unsigned C result","expected_result":-1,
               "inputs":[-1],"retained":true}),
        json!({"kind":"requirement","targets":[1],"statement":"Function-level requirement"}),
        json!({"kind":"requirement","targets":[7],"statement":"Legacy signed result","expected_result":-1,
               "inputs":[-1]}),
    ]
    .map(insert);
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");

    let (_, selected) = tool(
        &mut session,
        "overview",
        json!({"view":"public_c_api","names":["normalize"]}),
    );
    assert_eq!(
        selected,
        json!({"revision":1,"next_after":null,"exports":[
            {"id":6,"module":{"id":5,"name":"codec"},"symbol":"normalize","function":1,
             "signature":{"params":["u32"],"returns":"u32"},"requirements":[
                 {"id":8,"retained":true,"evidence":"saved_example","occurrences":1,
                  "statement":"Unsigned C result"}
             ]}
        ]}),
    );
    let (_, all) = tool(
        &mut session,
        "overview",
        json!({"view":"public_c_api","module":"codec","include_file_effects":true}),
    );
    assert_eq!(all["exports"].as_array().unwrap().len(), 2);
    assert_eq!(all["exports"][1]["requirements"][0]["id"], 10);
    assert_eq!(all["exports"][1]["arity"], 1);
    assert_eq!(all["exports"][1]["file_effects"], json!({}));
    let (_, spg) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"codec"}),
    );
    assert_eq!(spg["functions"][0]["requirements"][0]["id"], 9);
    let lookup = |session: &mut Session, input: i32, result: i32| {
        tool(
            session,
            "overview",
            json!({"view":"public_c_api","module":"codec",
                   "case":{"inputs":[input],"expected_result":result}}),
        )
        .1
    };
    let matched = lookup(&mut session, -1, -1);
    assert_eq!(
        matched["exports"][0]["saved_example"],
        json!({"status":"matches","id":8})
    );
    assert_eq!(
        matched["exports"][1]["saved_example"],
        json!({"status":"matches","id":10})
    );
    assert!(matched["exports"][0].get("requirements").is_none());
    assert_eq!(
        lookup(&mut session, -1, 0)["exports"][0]["saved_example"],
        json!({"status":"differs","id":8}),
    );
    assert_eq!(
        lookup(&mut session, 0, 0)["exports"][0]["saved_example"],
        json!({"status":"unrecorded"}),
    );
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[insert(json!({
            "kind":"requirement","targets":[6],"statement":"Conflicting saved example",
            "expected_result":0,"inputs":[-1]
        }))]}),
    );
    assert!(!failed, "{receipt}");
    let conflicted = lookup(&mut session, -1, -1);
    assert_eq!(
        conflicted["exports"][0]["saved_example"],
        json!({"status":"conflicting","matching":8,"different":11}),
    );
    assert_eq!(
        conflicted["exports"][1]["saved_example"],
        json!({"status":"matches","id":10})
    );
    let (_, wrong_type) = tool(
        &mut session,
        "overview",
        json!({"view":"public_c_api","module":"codec","case":{"inputs":[-1],"expected_result":true}}),
    );
    assert_eq!(
        wrong_type["exports"][0]["saved_example"],
        json!({"status":"incompatible"}),
    );
    session.close();
}

#[test]
fn mcp_api_case_decision_checks_candidates_beyond_the_first_page() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = vec![
        json!({"kind":"function","name":"ordinary","params":[],"body":2,"returns":"i32","result":3}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":7}),
        json!({"kind":"function","name":"distinct","params":[],"body":5,"returns":"i32","result":6}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":8}),
        json!({"kind":"module","name":"api","functions":[1,4],"exports":[1,4]}),
    ];
    for index in 0..26 {
        let function = if index == 25 { 4 } else { 1 };
        edits.push(
            json!({"kind":"c_export","symbol":format!("candidate_{index:02}"),
                          "function":function,"arity":0}),
        );
    }
    for index in 0..26 {
        let result = if index == 25 { 8 } else { 7 };
        edits.push(
            json!({"kind":"requirement","targets":[8+index],"statement":"Keep result",
                          "expected_result":result}),
        );
    }
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":0,
        "edits":edits.into_iter().map(insert).collect::<Vec<_>>() }),
    );
    assert!(!failed, "{receipt}");
    let mut query =
        json!({"view":"public_c_api","module":"api","case":{"inputs":[],"expected_result":8}});
    let (_, first_page) = tool(&mut session, "overview", query.clone());
    assert_eq!(first_page["exports"].as_array().unwrap().len(), 20);
    assert!(!first_page["next_after"].is_null());
    assert!(
        first_page["exports"]
            .as_array()
            .unwrap()
            .iter()
            .all(|entry| entry["saved_example"]["status"] == "differs")
    );

    let mut continuation = query.clone();
    continuation["after"] = first_page["next_after"].clone();
    let (failed, last_page) = tool(&mut session, "overview", continuation.clone());
    assert!(!failed && last_page["next_after"].is_null(), "{last_page}");
    continuation["after"] = last_page["next_after"].clone();
    for (name, request) in [
        ("overview", continuation),
        ("nodes", json!({"incoming_to":1,"after":null})),
        ("nodes", json!({"subtrees":[{"root":1,"after":null}]})),
        ("review", json!({"section":"functions","after":null})),
    ] {
        let (failed, ended) = tool(&mut session, name, request);
        assert!(failed && diagnostic(&ended, "invalid_arguments"), "{ended}");
        assert!(
            ended["diagnostics"][0]["message"]
                .as_str()
                .unwrap()
                .contains("ends pagination")
        );
    }

    query["case_decision"] = json!(true);
    let (failed, decision) = tool(&mut session, "overview", query.clone());
    assert!(!failed, "{decision}");
    assert_eq!(
        decision,
        json!({"revision":1,"status":"unique",
        "coverage":{"matches":1,"differs":25,"conflicting":0,"unrecorded":0,"incompatible":0},
        "entry":{"id":33,"symbol":"candidate_25","function":4,"arity":0,
                 "module":{"id":7,"name":"api"},"saved_example":{"status":"matches","id":59}}})
    );
    assert!(decision.to_string().len() < first_page.to_string().len());

    let mut invalid = query.clone();
    invalid["names"] = json!(["candidate_25", "misspelled"]);
    let (failed, mismatch) = tool(&mut session, "overview", invalid);
    assert!(failed && diagnostic(&mismatch, "name_not_found"));
    let mut invalid = query.clone();
    invalid["after"] = first_page["next_after"].clone();
    let (failed, mismatch) = tool(&mut session, "overview", invalid);
    assert!(failed && diagnostic(&mismatch, "invalid_arguments"));

    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
        insert(json!({"kind":"c_export","symbol":"unknown","function":1,"arity":0}))]}),
    );
    assert!(!failed, "{receipt}");
    let (_, blocked) = tool(&mut session, "overview", query.clone());
    assert_eq!(blocked["status"], "unrecorded");
    assert_eq!(blocked["coverage"]["matches"], 1);
    assert_eq!(blocked["coverage"]["unrecorded"], 1);
    assert_eq!(blocked["export"], 60);
    assert!(blocked.get("entry").is_none());

    query["view"] = json!("public_api");
    let (_, spg) = tool(&mut session, "overview", query);
    assert_eq!(spg["status"], "unrecorded");
    assert_eq!(spg["coverage"]["unrecorded"], 2);
    session.close();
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
fn mcp_alias_c_export_accepts_only_a_unique_verified_case() {
    let _processes = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits = [
        json!({"kind":"function","name":"alpha","params":[],"body":2,"returns":"i32","result":3}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":7}),
        json!({"kind":"c_export","symbol":"alpha","function":1,"arity":0}),
        json!({"kind":"function","name":"beta","params":[],"body":6,"returns":"i32","result":7}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":8}),
        json!({"kind":"c_export","symbol":"beta","function":5,"arity":0}),
        json!({"kind":"module","name":"api","functions":[1,5],"exports":[1,5]}),
        json!({"kind":"requirement","targets":[4],"statement":"Alpha returns 7",
               "expected_result":7,"retained":true}),
        json!({"kind":"requirement","targets":[8],"statement":"Beta returns 8",
               "expected_result":8,"retained":true}),
        json!({"kind":"c_export","symbol":"uncovered","function":1,"arity":0}),
    ]
    .map(insert);
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");
    let first = fs::read(&path).unwrap();
    let mut req = json!({"module":"api","case":{"from_requirement":10},"symbol":"renamed"});
    assert_eq!(
        tool(&mut session, "alias_c_export", req.clone()).1,
        json!({"status":"unrecorded","revision":1,"export":12}),
    );
    assert_eq!(fs::read(&path).unwrap(), first);
    req["names"] = json!(["alpha", "beta"]);
    req["inherit_examples"] = json!(true);
    let (_, aliased) = tool(&mut session, "alias_c_export", req.clone());
    assert_eq!(
        aliased,
        json!({"status":"applied","revision":2,"export":13,"source":4,
               "example":10,"verified_requirements_count":3,"verified_alias_examples_count":1,
               "verified_change":{"preserved_nodes":12,"entry_preserved":true,
                                  "exact_c_alias":true,"inherited_examples":1}}),
    );
    let committed = fs::read(&path).unwrap();
    let snapshot: Value = serde_json::from_slice(&committed).unwrap();
    let prior: Value = serde_json::from_slice(&first).unwrap();
    for (id, node) in prior["nodes"].as_object().unwrap() {
        assert_eq!(&snapshot["nodes"][id], node);
    }
    assert_eq!(
        snapshot["nodes"]["13"],
        json!({"kind":"c_export","symbol":"renamed","function":1,"arity":0})
    );
    assert_eq!(snapshot["nodes"]["14"]["targets"], json!([13]));
    assert_eq!(snapshot["nodes"]["14"]["expected_result"], 7);
    let (_, ambiguous) = tool(
        &mut session,
        "alias_c_export",
        json!({"module":9,"names":["alpha","renamed"],
               "case":{"inputs":[],"expected_result":7},"symbol":"again"}),
    );
    assert_eq!(
        ambiguous,
        json!({"status":"ambiguous","revision":2,"exports":[4,13]})
    );
    assert_eq!(fs::read(&path).unwrap(), committed);

    req["revision"] = json!(1);
    let (failed, stale) = tool(&mut session, "alias_c_export", req.clone());
    assert!(failed && diagnostic(&stale, "stale_revision"));
    let mut edits = vec![json!({"op":"replace","id":3,"node":{"kind":"i32","value":8}})];
    for index in 0..12 {
        edits.push(insert(json!({"kind":"requirement","targets":[4],
            "statement":format!("Preserve alpha result ({index})"),"expected_result":7,"retained":true})));
    }
    let (failed, drifted) = tool(&mut session, "apply", json!({"revision":2,"edits":edits}));
    assert!(!failed, "{drifted}");
    let before = fs::read(&path).unwrap();
    req["symbol"] = json!("unverified");
    req["revision"] = json!(3);
    req["inherit_examples"] = json!(false);
    let (failed, rejected) = tool(&mut session, "alias_c_export", req.clone());
    assert!(
        failed && diagnostic(&rejected, "function_example_failed"),
        "{rejected}"
    );
    let diagnostics = rejected["diagnostics"].as_array().unwrap();
    assert_eq!(diagnostics.len(), 4);
    assert_eq!(
        diagnostics[0]["native_failure_summary"]["total_examples"],
        15
    );
    let saved: Value = serde_json::from_slice(&before).unwrap();
    assert!(
        diagnostics
            .iter()
            .any(|issue| issue["function_result"]["c_export"] == saved["next_id"])
    );
    assert_eq!(fs::read(&path).unwrap(), before);
    req["diagnostics"] = json!("full");
    let (failed, rejected) = tool(&mut session, "alias_c_export", req);
    assert!(failed, "{rejected}");
    assert_eq!(rejected["diagnostics"].as_array().unwrap().len(), 15);
    assert_eq!(fs::read(&path).unwrap(), before);
    session.close();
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
fn mcp_api_case_selects_an_alias_by_output_bytes() {
    let _processes = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = Vec::new();
    for (first, symbol, byte) in [(1, "alpha", 65), (10, "beta", 66)] {
        edits.extend([
            json!({"kind":"function","name":symbol,"params":[first+1],"body":first+2,
                   "returns":"i32","result":first+7}),
            json!({"kind":"parameter","name":"output","ty":"byte_output"}),
            json!({"kind":"block","statements":[first+3]}),
            json!({"kind":"let","name":"wrote","ty":"bool","value":first+4}),
            json!({"kind":"view_write_byte","view":first+5,"index":first+6,"value":first+8}),
            json!({"kind":"read","binding":first+1}),
            json!({"kind":"size","value":0}),
            json!({"kind":"i32","value":1}),
            json!({"kind":"i32","value":byte}),
        ]);
    }
    let export = |name, function| {
        json!({"kind":"c_export","symbol":name,"function":function,
        "signature":{"params":["mutable_bytes"],"returns":"i32"}})
    };
    let example = |target, initial_byte, result, byte: Option<u8>| {
        let mut initial = vec![0u8; 1024];
        initial[0] = initial_byte;
        let fixture = match byte {
            Some(byte) => {
                let mut expected = initial.clone();
                expected[0] = byte;
                json!({"initial":initial,"expected":expected})
            }
            None => json!({"initial":initial}),
        };
        json!({"kind":"requirement","statement":"Keep format result","targets":[target],
               "retained":true,"inputs":[{"output":fixture}],"expected_result":result})
    };
    edits.extend([
        json!({"kind":"module","name":"api","functions":[1,10],"exports":[1,10]}),
        export("alpha", 1),
        export("beta", 10),
        export("incomplete", 10),
        example(20, 0, 1, Some(65)),
        example(21, 0, 1, Some(66)),
        example(22, 0, 1, None),
        example(22, 9, 1, Some(66)),
    ]);
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits.into_iter().map(insert).collect::<Vec<_>>()}),
    );
    assert!(!failed, "{receipt}");

    let query = json!({"view":"public_c_api","module":"api","case":{"from_requirement":23}});
    let (failed, view) = tool(&mut session, "overview", query.clone());
    assert!(!failed, "{view}");
    let verdicts = |view: &Value| {
        view["exports"]
            .as_array()
            .unwrap()
            .iter()
            .map(|entry| entry["saved_example"].clone())
            .collect::<Vec<_>>()
    };
    assert_eq!(
        verdicts(&view),
        [
            json!({"status":"matches","id":23}),
            json!({"status":"differs","id":24}),
            json!({"status":"unrecorded"}),
        ]
    );
    assert!(view.to_string().len() < 750);
    let before = fs::read(&path).unwrap();
    let mut args =
        json!({"module":"api","case":{"from_requirement":23},"symbol":"format_requested"});
    assert_eq!(
        tool(&mut session, "alias_c_export", args.clone()).1,
        json!({"status":"unrecorded","revision":1,"export":22})
    );
    assert_eq!(fs::read(&path).unwrap(), before);
    args["names"] = json!(["alpha", "beta"]);
    args["inherit_examples"] = json!(true);
    let (failed, alias) = tool(&mut session, "alias_c_export", args);
    assert!(!failed, "{alias}");
    assert_eq!(
        alias,
        json!({"status":"applied","revision":2,"export":27,"source":20,
               "example":23,"verified_requirements_count":5,"verified_alias_examples_count":1,
               "verified_change":{"preserved_nodes":26,"entry_preserved":true,
                                  "exact_c_alias":true,"inherited_examples":1}})
    );

    let (failed, conflict) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[insert(example(20,0,1,Some(66))),
            insert(example(22,0,7,None))]}),
    );
    assert!(!failed, "{conflict}");
    let (_, projected) = tool(&mut session, "overview", query);
    assert_eq!(
        verdicts(&projected),
        [
            json!({"status":"conflicting","matching":23,"different":29}),
            json!({"status":"differs","id":24}),
            json!({"status":"differs","id":30}),
            json!({"status":"matches","id":28}),
        ]
    );
    session.close();
}

#[test]
fn mcp_api_case_compares_scalar_types_without_rounding_sizes() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let size = json!({"size":"9007199254740993"});
    let edits = [
        json!({"kind":"function","name":"measure","params":[2,3],"body":4,
               "returns":"size","result":5}),
        json!({"kind":"parameter","name":"n","ty":"size"}),
        json!({"kind":"parameter","name":"flag","ty":"bool"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"read","binding":2}),
        json!({"kind":"module","name":"api","functions":[1],"exports":[1]}),
        json!({"kind":"requirement","targets":[1],"statement":"Preserve the size",
               "inputs":[size,true],"expected_result":size}),
    ]
    .map(insert);
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");

    let committed = fs::read(&path).unwrap();
    let (failed, rejection) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[{
            "op":"replace","id":5,"node":{"kind":"size","value":9007199254740992_u64}
        }]}),
    );
    assert!(failed, "{rejection}");
    assert_eq!(rejection["diagnostics"][0]["code"], "inexact_json_integer");
    assert_eq!(fs::read(&path).unwrap(), committed);

    let schema = tool(&mut session, "describe", json!({"tool":"overview"})).1;
    assert!(
        schema["inputSchema"]["properties"]["case"]["description"]
            .as_str()
            .unwrap()
            .contains("output buffer initial bytes")
    );
    for (inputs, expected, verdict) in [
        (
            json!([size, true]),
            size.clone(),
            json!({"status":"matches","id":7}),
        ),
        (
            json!([size, true]),
            json!({"size":"9007199254740992"}),
            json!({"status":"differs","id":7}),
        ),
        (
            json!([size, 1]),
            size.clone(),
            json!({"status":"incompatible"}),
        ),
    ] {
        let (failed, view) = tool(
            &mut session,
            "overview",
            json!({"view":"public_api","names":["measure"],
                   "case":{"inputs":inputs,"expected_result":expected}}),
        );
        assert!(!failed, "{view}");
        assert_eq!(view["functions"][0]["saved_example"], verdict);
    }
    session.close();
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
fn mcp_api_case_combines_saved_observations_before_an_alias() {
    let _processes = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = Vec::new();
    for (first, symbol, result) in [
        (1, "low", json!({"kind":"i32","value":1})),
        (6, "identity", json!({"kind":"read","binding":7})),
        (11, "high", json!({"kind":"i32","value":2})),
    ] {
        edits.extend([
            json!({"kind":"function","name":symbol,"params":[first+1],"body":first+2,
                   "returns":"i32","result":first+3}),
            json!({"kind":"parameter","name":"n","ty":"i32"}),
            json!({"kind":"block","statements":[]}),
            result,
            json!({"kind":"c_export","symbol":symbol,"function":first,"arity":1}),
        ]);
    }
    edits.push(json!({"kind":"module","name":"api","functions":[1,6,11],"exports":[1,6,11]}));
    for (target, input, expected) in [(5, 1, 1), (5, 2, 1), (10, 1, 1), (10, 2, 2), (15, 1, 2)] {
        edits.push(
            json!({"kind":"requirement","statement":"Keep this result","retained":true,
                          "targets":[target],"inputs":[input],"expected_result":expected}),
        );
    }
    let (failed, receipt) = tool(
        &mut session,
        "apply",
        json!({"revision":0,
        "edits":edits.into_iter().map(insert).collect::<Vec<_>>() }),
    );
    assert!(!failed, "{receipt}");

    let first = json!({"from_requirement":17});
    let second = json!({"from_requirement":20});
    let alias = |case| json!({"module":"api","symbol":"combined","case":case});
    let combined = json!({"all_of":[first,second]});
    let (failed, view) = tool(
        &mut session,
        "overview",
        json!({"view":"public_c_api","module":"api","case":combined}),
    );
    assert!(!failed, "{view}");
    let observations: Vec<_> = view["exports"]
        .as_array()
        .unwrap()
        .iter()
        .map(|export| export["saved_example"].clone())
        .collect();
    assert_eq!(
        observations,
        [
            json!({"status":"differs","id":18,"case_index":1}),
            json!({"status":"matches","ids":[19,20]}),
            json!({"status":"differs","id":21,"case_index":0}),
        ]
    );
    let before = fs::read(&path).unwrap();
    let (failed, observed) = tool(
        &mut session,
        "verify",
        json!({"api_case":{"target":15,"revision":1,"case":combined}}),
    );
    assert!(!failed, "{observed}");
    assert_eq!(
        observed,
        json!({"revision":1,"target":15,"status":"checked","cases":[
            {"case_index":0,"status":"differs","actual_result":2},
            {"case_index":1,"status":"matches"}
        ]})
    );
    for (case, wanted) in [
        (json!({"all_of":[]}), "invalid_case_count"),
        (
            json!({"all_of":vec![first.clone(); 9]}),
            "invalid_case_count",
        ),
        (
            json!({"all_of":[first,{"inputs":[true],"expected_result":1}]}),
            "inconsistent_case_types",
        ),
        (
            json!({"all_of":[first,{"from_requirement":21}]}),
            "duplicate_case_inputs",
        ),
    ] {
        let (failed, response) = tool(&mut session, "alias_c_export", alias(case));
        assert!(failed && diagnostic(&response, wanted), "{response}");
    }
    let undecided = json!({"all_of":[{"from_requirement":21},second]});
    assert_eq!(
        tool(&mut session, "alias_c_export", alias(undecided)).1,
        json!({"status":"unrecorded","revision":1,"export":15,"case_index":1})
    );
    assert_eq!(fs::read(&path).unwrap(), before);
    let (failed, response) = tool(&mut session, "alias_c_export", alias(combined));
    assert!(!failed, "{response}");
    assert_eq!(response["status"], "applied");
    assert_eq!(response["source"], 10);
    assert_eq!(response["examples"], json!([19, 20]));
    assert_eq!(response["verified_requirements_count"], 5);
    assert_eq!(response["verified_alias_examples_count"], 2);
    session.close();
}

#[test]
fn mcp_native_case_marks_incomplete_implementations_as_blocked() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits = [
        json!({"kind":"function","name":"unfilled","params":[],"body":2,"returns":"i32","result":3}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"hole","ty":"i32"}),
        json!({"kind":"module","name":"api","functions":[1],"exports":[1]}),
    ].map(insert);
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");
    let before = fs::read(&path).unwrap();
    let mut query = json!({"api_case":{"target":1,"case":{"inputs":[],"expected_result":8}}});
    let (failed, observed) = tool(&mut session, "verify", query.clone());
    assert!(!failed, "{observed}");
    assert_eq!(observed["status"], "blocked_effects");
    assert_eq!(observed["effects"]["pending"]["operation"], 3);
    query["api_case"]["revision"] = json!(0);
    let (failed, stale) = tool(&mut session, "verify", query);
    assert!(failed && diagnostic(&stale, "stale_revision"));
    assert_eq!(fs::read(&path).unwrap(), before);
    session.close();
}

#[test]
fn mcp_api_case_reuses_bytes_from_a_saved_example_id() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let input = vec![42u8; 128 * 1024];
    let edits = [
        json!({"kind":"function","name":"reference","params":[2],"body":3,"returns":"i32","result":4}),
        json!({"kind":"parameter","name":"data","ty":"byte_view"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":7}),
        json!({"kind":"function","name":"different","params":[6],"body":7,"returns":"i32","result":8}),
        json!({"kind":"parameter","name":"data","ty":"byte_view"}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"i32","value":8}),
        json!({"kind":"module","name":"api","functions":[1,5],"exports":[1,5]}),
        json!({"kind":"requirement","targets":[1],"statement":"Approve the input","retained":true,
               "inputs":[input],"expected_result":7}),
        json!({"kind":"requirement","targets":[5],"statement":"Different result for the same input",
               "inputs":[input],"expected_result":8}),
    ]
    .map(insert);
    let (failed, receipt) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");
    let (failed, view) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"api","case":{"from_requirement":10}}),
    );
    assert!(!failed, "{view}");
    assert_eq!(
        view["functions"][0]["saved_example"],
        json!({"status":"matches","id":10}),
    );
    assert_eq!(
        view["functions"][1]["saved_example"],
        json!({"status":"differs","id":11}),
    );
    assert!(view.to_string().len() < 600);
    let (failed, alternative) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"api",
            "case":{"from_requirement":10,"expected_result":8}}),
    );
    assert!(!failed, "{alternative}");
    assert_eq!(
        alternative["functions"][0]["saved_example"],
        json!({"status":"differs","id":10})
    );
    assert_eq!(
        alternative["functions"][1]["saved_example"],
        json!({"status":"matches","id":11})
    );
    let (failed, invalid) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"api",
            "case":{"from_requirement":10,"expected_result":true}}),
    );
    assert!(failed && diagnostic(&invalid, "invalid_case_result"));
    let (failed, source) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"api","case":{"from_requirement":3}}),
    );
    assert!(failed && diagnostic(&source, "invalid_case_source"));

    let (failed, saved) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"derive_example","from_requirement":10,"function":5,"statement":"Same bytes, revised outcome",
             "expected_result":8,"retained":true},
            {"op":"derive_example","from_requirement":10,"function":1,"statement":"Repeat approved behavior",
             "retained":true}
        ]}),
    );
    assert!(!failed, "{saved}");
    let (failed, view) = tool(
        &mut session,
        "nodes",
        json!({"ids":[12,13],"file_sizes_only":true}),
    );
    assert!(!failed, "{view}");
    for (row, result) in view["nodes"].as_array().unwrap().iter().zip([8, 7]) {
        assert_eq!(row["node"]["inputs"], json!([{"byte_count":128*1024}]));
        assert_eq!(row["node"]["expected_result"], result);
        assert_eq!(row["node"]["retained"], true);
    }
    session.close();
}

#[test]
fn mcp_overview_keeps_complete_subtrees_within_its_byte_budget() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut statements = create_paged_graph(&mut session);
    let caller = tool(&mut session, "nodes", json!({"subtree":4})).1;
    let filtered = tool(
        &mut session,
        "overview",
        json!({"include_nodes":true,"names":["caller_0"]}),
    )
    .1;
    let selected = filtered["nodes"].as_object().unwrap();
    assert_eq!(selected.len(), 3);
    for item in caller["subtree"]["nodes"].as_array().unwrap() {
        assert_eq!(selected[&item["id"].to_string()], item["node"]);
    }
    let page = tool(&mut session, "overview", json!({"include_nodes":true})).1;
    assert_eq!(page["nodes"].as_object().unwrap().len(), 126);
    let last = tool(
        &mut session,
        "overview",
        json!({"include_nodes":true,"after":page["next_after"]}),
    )
    .1;
    assert_eq!(last["nodes"].as_object().unwrap().len(), 6);

    for offset in 0..2 {
        let id = 133 + offset * 2;
        statements.push(id);
        let edits = json!([
            {"op":"replace","id":2,"node":{"kind":"block","statements":statements}},
            insert(json!({"kind":"let","name":format!("extra_{offset}"),"ty":"i32","value":id+1})),
            insert(json!({"kind":"i32","value":0}))
        ]);
        assert!(
            !tool(
                &mut session,
                "apply",
                json!({"revision":1+offset,"edits":edits})
            )
            .0
        );
        let result = tool(&mut session, "overview", json!({"include_nodes":true})).1;
        let nodes = result["nodes"].as_object().unwrap();
        assert_eq!(nodes.len(), 128 + offset * 2);
        assert!(result.get("nodes_omitted").is_none());
        assert_eq!(result["roots"], page["roots"]);
        let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        for (id, node) in nodes {
            assert_eq!(node, &saved["nodes"][id]);
        }
    }
    let large_requirement =
        insert(json!({"kind":"requirement","targets":[1],"statement":"x".repeat(12*1024)}));
    assert!(
        !tool(
            &mut session,
            "apply",
            json!({"revision":3,"edits":[large_requirement]})
        )
        .0
    );
    let last = tool(
        &mut session,
        "overview",
        json!({"after":66,"include_nodes":true}),
    )
    .1;
    assert_eq!(last["roots"].as_array().unwrap().len(), 1);
    assert_eq!(last["nodes_omitted"], "byte_limit");
    assert!(last.get("nodes").is_none() && last.get("partial").is_none());
    let small = json!({"kind":"requirement","statement":"small","targets":[1]});
    assert!(
        !tool(
            &mut session,
            "apply",
            json!({"revision":4,"edits":[insert(small)]})
        )
        .0
    );
    let query = json!({"after":66,"include_nodes":true});
    let overflow = tool(&mut session, "overview", query.clone()).1;
    assert_eq!(overflow["nodes_omitted"], "byte_limit");
    assert_eq!(overflow["partial"]["roots"], json!([138]));
    let snapshot: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let small = &snapshot["nodes"]["138"];
    assert_eq!(overflow["partial"]["nodes"], json!({"138":small}));
    let mut big = snapshot["nodes"]["137"].clone();
    big["statement"] = json!("x");
    let extra = 12 * 1024
        - serde_json::to_vec(&json!({"137":big, "138":small}))
            .unwrap()
            .len();
    for offset in 0..2 {
        big["statement"] = json!("x".repeat(1 + extra + offset));
        assert!(
            !tool(
                &mut session,
                "apply",
                json!({"revision":5+offset,"edits":[
                    {"op":"replace","id":137,"node":big}
                ]})
            )
            .0
        );
        let result = tool(&mut session, "overview", query.clone()).1;
        if offset == 0 {
            assert_eq!(
                serde_json::to_vec(&result["nodes"]).unwrap().len(),
                12 * 1024
            );
            assert!(result.get("partial").is_none());
        } else {
            assert_eq!(result["nodes_omitted"], "byte_limit");
            assert_eq!(result["partial"]["nodes"], json!({"137":big}));
        }
    }
    let large_local = json!({"kind":"let","name":"x".repeat(12*1024),"ty":"i32","value":134});
    assert!(
        !tool(
            &mut session,
            "apply",
            json!({"revision":7,"edits":[
                {"op":"replace","id":133,"node":large_local}
            ]})
        )
        .0
    );
    let overflow = tool(&mut session, "overview", json!({"include_nodes":true})).1;
    assert_eq!(overflow["nodes_omitted"], "byte_limit");
    let skipped = &overflow["partial"];
    assert_eq!(skipped["roots"].as_array().unwrap().len(), 19);
    assert!(!skipped["roots"].as_array().unwrap().contains(&json!(1)));
    assert_eq!(skipped["nodes"].as_object().unwrap().len(), 57);
    assert!(skipped["nodes"].get("133").is_none());
    session.close();
}

#[test]
#[cfg(unix)]
fn shell_apply_keeps_the_commit_when_the_caller_closes_stdout() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("lost-response.spg.json");
    let mut child = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(&path)
        .args(["apply", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    drop(child.stdout.take());
    write!(
        child.stdin.take().unwrap(),
        "{}",
        json!({"revision":0,"edits":[insert(json!({
            "kind":"module","name":"accepted","functions":[],"exports":[]
        }))]})
    )
    .unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&output.stderr).starts_with("Mizume response I/O failed:"));
    let snapshot: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(snapshot["revision"], 1);
    assert_eq!(snapshot["nodes"]["1"]["name"], "accepted");
}

#[test]
fn shell_calls_share_mcp_bodies_revision_guards_and_diagnostics() {
    let temp = tempfile::tempdir().unwrap();
    let left = temp.path().join("rpc.spg.json");
    let right = temp.path().join("shell.spg.json");
    let shell = |name: &str, args: &str| {
        let output = Command::new(env!("CARGO_BIN_EXE_mizume"))
            .arg("call")
            .arg(&right)
            .args([name, args])
            .output()
            .unwrap();
        (
            output.status.success(),
            serde_json::from_slice::<Value>(&output.stdout).unwrap(),
        )
    };
    let edit = json!({"revision":0,"edits":[{"op":"insert","node":{"kind":"block","statements":[]}},
        {"op":"insert","node":{"kind":"i32","value":7}},{"op":"insert","node":{
            "kind":"function","name":"fee","params":[],"body":1,"result":2,"returns":"i32"}}]});
    let mut rpc_project = Session::open_as("mcp", &left);
    initialize(&mut rpc_project, "2025-06-18");
    let catalog = rpc(&mut rpc_project, "tools/list", json!({}))["result"]["tools"].clone();
    let cli_catalog = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("tools")
        .output()
        .unwrap();
    assert_eq!(
        catalog,
        serde_json::from_slice::<Value>(&cli_catalog.stdout).unwrap()
    );
    // Sessions lock their parent directory. Release the server before each independent call.
    rpc_project.close();
    for (name, args, success) in [
        ("apply", edit.clone(), true),
        ("overview", json!({"names":["fee"]}), true),
        ("describe", json!({"tool":"apply"}), true),
        (
            "describe",
            json!({"reference":"FILE_FOLDS.md#固定幅のブロックを借りる"}),
            true,
        ),
        ("apply", edit, false),
    ] {
        let mut mcp = Session::open_as("mcp", &left);
        initialize(&mut mcp, "2025-06-18");
        let (error, expected) = tool(&mut mcp, name, args.clone());
        mcp.close();
        assert_eq!(!error, success);
        assert_eq!(shell(name, &args.to_string()), (success, expected));
    }
    assert_eq!(fs::read(&left).unwrap(), fs::read(&right).unwrap());
    for args in ["[]", "{", "{} {}"] {
        let (ok, body) = shell("overview", args);
        assert!(!ok && diagnostic(&body, "invalid_arguments"));
    }
    let (ok, body) = shell("undefined_tool", "{}");
    assert!(!ok && diagnostic(&body, "unknown_tool"));
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(&right)
        .args(["overview", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    process
        .stdin
        .take()
        .unwrap()
        .write_all(br#"{"names":["fee"]}"#)
        .unwrap();
    let output = process.wait_with_output().unwrap();
    assert!(output.status.success());
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout).unwrap(),
        shell("overview", r#"{"names":["fee"]}"#).1
    );
}

#[test]
fn api_cases_treat_an_omitted_default_as_the_same_typed_input() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("signals.spg.json");
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let implicit = json!({"record":1,"fields":{}});
    let explicit = json!({"record":1,"fields":{"2":500}});
    let nodes = [
        json!({"kind":"record_type","name":"settings","fields":[2]}),
        json!({"kind":"record_field","name":"quota","ty":"i32","default":500}),
        json!({"kind":"parameter","name":"configuration","ty":{"record":1}}),
        json!({"kind":"read","binding":3}),
        json!({"kind":"record_get","value":4,"field":2}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"quota","params":[3],"body":6,"result":5,"returns":"i32"}),
        json!({"kind":"module","name":"settings_api","functions":[7,14],"exports":[7,14]}),
        json!({"kind":"requirement","targets":[7],"retained":true,"statement":"Observe a default quota",
            "inputs":[explicit],"expected_result":500}),
        json!({"kind":"parameter","name":"configuration","ty":{"record":1}}),
        json!({"kind":"read","binding":10}),
        json!({"kind":"record_get","value":11,"field":2}),
        json!({"kind":"block","statements":[]}),
        json!({"kind":"function","name":"read_quota","params":[10],"body":13,"result":12,"returns":"i32"}),
        json!({"kind":"requirement","targets":[14],"retained":true,"statement":"Observe the quota when its field is omitted",
            "inputs":[implicit],"expected_result":500}),
    ];
    let edits = nodes.map(insert);
    let (failed, receipt) = tool(&mut mcp, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{receipt}");
    let (failed, view) = tool(
        &mut mcp,
        "overview",
        json!({"view":"public_api","names":["quota"],"case":{"from_requirement":15}}),
    );
    assert!(!failed, "{view}");
    assert_eq!(
        view["functions"][0]["saved_example"],
        json!({"status":"matches","id":9})
    );
    let (failed, duplicate) = tool(
        &mut mcp,
        "overview",
        json!({"view":"public_api","names":["quota"],"case":{"all_of":[
            {"from_requirement":15},
            {"from_requirement":9}
        ]}}),
    );
    assert!(
        failed && diagnostic(&duplicate, "duplicate_case_inputs"),
        "{duplicate}"
    );
}

#[test]
fn independent_components_share_one_public_record_declaration() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let write_component = |file: &str, component: &Value| {
        let bytes = serde_json::to_vec(component).unwrap();
        fs::write(dir.path().join(file), &bytes).unwrap();
        json!({"component":file,"sha256":super::sha256(&bytes)})
    };
    let schema = write_component(
        "schema.component.json",
        &json!({"format":1,"nodes":{
            "1":{"kind":"module","name":"limits","functions":[],"exports":[],"records":[2]},
            "2":{"kind":"record_type","name":"limits","fields":[3,4,5]},
            "3":{"kind":"record_field","name":"days","ty":"i32"},
            "4":{"kind":"record_field","name":"quota","ty":"i32"},
            "5":{"kind":"record_field","name":"mode","ty":{"choice":6}},
            "6":{"kind":"choice_type","name":"mode","variants":[7,8]},
            "7":{"kind":"choice_variant","name":"preview","code":0},
            "8":{"kind":"choice_variant","name":"live","code":1}
        }}),
    );
    let amendment = |file: &str, module: &str, field: &str| {
        write_component(
            file,
            &json!({"format":1,"dependencies":[{
                "module":"limits","source":schema,"bindings":{
                    "100":{"kind":"record","name":"limits"},
                    "101":{"kind":"record_field","record":"limits","name":field}
                }
            }],"nodes":{
                "1":{"kind":"module","name":module,"functions":[2],"exports":[2]},
                "2":{"kind":"function","name":"amend","params":[3,4],"body":5,"result":6,"returns":{"record":100}},
                "3":{"kind":"parameter","name":"settings","ty":{"record":100}},
                "4":{"kind":"parameter","name":"value","ty":"i32"},
                "5":{"kind":"block","statements":[]},
                "6":{"kind":"record_update","record":100,"base":7,"fields":[{"field":101,"value":8}]},
                "7":{"kind":"read","binding":3},
                "8":{"kind":"read","binding":4}
            }}),
        )
    };
    let retention = amendment("retention.component.json", "retention", "days");
    let quota = amendment("quota.component.json", "quota", "quota");
    write_component(
        "application.component.json",
        &json!({"format":1,"dependencies":[
            {"module":"retention","source":retention,"bindings":{
                "100":{"kind":"return_record","function":"amend"},
                "101":{"kind":"function","name":"amend"}
            }},
            {"module":"quota","source":quota,"bindings":{
                "110":{"kind":"return_record","function":"amend"},
                "111":{"kind":"function","name":"amend"}
            }},
            {"module":"limits","source":schema,"bindings":{
                "120":{"kind":"record_field_type","record":"limits","field":"mode"},
                "121":{"kind":"record_field_variant","record":"limits","field":"mode","name":"live"}
            }}
        ],"nodes":{}}),
    );
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"application.component.json","symbols":[100,110,120,121]}
        ]}),
    );
    assert!(!error, "{receipt}");
    let symbols = &receipt["refactorings"][0]["assembled_component"]["symbols"];
    assert!(symbols["100"].is_number(), "{receipt}");
    assert_eq!(symbols["100"], symbols["110"]);
    let graph: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let choice = &graph["nodes"][symbols["120"].to_string()];
    assert_eq!(choice["variants"][1], symbols["121"]);
    assert_eq!(graph["nodes"][symbols["121"].to_string()]["name"], "live");
}

#[test]
fn a_public_record_can_extend_across_a_module_dependency_cycle() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let write_schema = |file: &str, owned: bool, append: bool, enabled: bool| {
        let mut component = json!({"format":1,"nodes":{
            "1":{"kind":"module","name":"requests","functions":[10],"exports":[10]},
            "2":{"kind":"record_type","name":"request","fields":[3]},
            "3":{"kind":"record_field","name":"policy","ty":{"record":5}},
            "4":{"kind":"module","name":"policies","functions":[],"exports":[],"records":[5,6]},
            "5":{"kind":"record_type","name":"policy","fields":[9]},
            "6":{"kind":"record_type","name":"pending","fields":[7]},
            "7":{"kind":"record_field","name":"request","ty":{"record":2}},
            "9":{"kind":"record_field","name":"enabled","ty":"bool","default":enabled},
            "10":{"kind":"function","name":"retain","params":[11],"body":12,"result":13,"returns":{"record":2}},
            "11":{"kind":"parameter","name":"request","ty":{"record":2}},
            "12":{"kind":"block","statements":[]},
            "13":{"kind":"read","binding":11}
        }});
        if owned {
            component["nodes"]["1"]["records"] = json!([2]);
        }
        if append {
            component["nodes"]["2"]["fields"] = json!([3, 8]);
            component["nodes"]["8"] =
                json!({"kind":"record_field","name":"grace","ty":"i32","default":5});
        }
        let bytes = serde_json::to_vec(&component).unwrap();
        fs::write(dir.path().join(file), &bytes).unwrap();
        json!({"component":file,"sha256":super::sha256(&bytes)})
    };
    let original = write_schema("original.component.json", false, false, true);
    let owned = write_schema("owned.component.json", true, false, true);
    let next = write_schema("next.component.json", true, true, true);
    let changed_dependency = write_schema("changed.component.json", true, true, false);
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":original["component"]}
        ]}),
    );
    assert!(!error, "{receipt}");
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"update_module","module":"requests","from":original,"to":owned}
        ]}),
    );
    assert!(!error, "{receipt}");
    let before = fs::read(&path).unwrap();
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"update_module","module":"requests","from":owned,"to":changed_dependency}
        ]}),
    );
    assert!(error, "{receipt}");
    assert_eq!(receipt["diagnostics"][0]["code"], "module_base_mismatch");
    assert_eq!(fs::read(&path).unwrap(), before);
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"update_module","module":"requests","from":owned,"to":next}
        ]}),
    );
    assert!(!error, "{receipt}");
    assert_eq!(
        receipt["refactorings"][0]["updated_module"]["reused_nodes"],
        12
    );
    let before: Value = serde_json::from_slice(&before).unwrap();
    let after: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let request = receipt["refactorings"][0]["updated_module"]["records"]["request"].to_string();
    assert_eq!(
        after["nodes"][&request]["fields"].as_array().unwrap().len(),
        2
    );
    for (id, node) in before["nodes"].as_object().unwrap() {
        if id != &request {
            assert_eq!(*node, after["nodes"][id]);
        }
    }
}

#[test]
fn unrelated_modules_can_export_distinct_types_with_the_same_display_names() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let schema = |file: &str, module: &str, field: &str| {
        let bytes = serde_json::to_vec(&json!({"format":1,"nodes":{
            "1":{"kind":"module","name":module,"functions":[],"exports":[],"records":[2]},
            "2":{"kind":"record_type","name":"Settings","fields":[3,4]},
            "3":{"kind":"record_field","name":field,"ty":{"choice":5}},
            "4":{"kind":"record_field","name":"decision","ty":{"sum":7}},
            "5":{"kind":"choice_type","name":"Status","variants":[6]},
            "6":{"kind":"choice_variant","name":"Ready","code":1},
            "7":{"kind":"sum_type","name":"Decision","variants":[8]},
            "8":{"kind":"sum_variant","name":"Valid","payload":"i32"}
        }}))
        .unwrap();
        fs::write(dir.path().join(file), &bytes).unwrap();
        json!({"component":file,"sha256":super::sha256(&bytes)})
    };
    let left = schema("retention.component.json", "retention", "audit");
    let right = schema("admissions.component.json", "admissions", "priority");
    let application = json!({"format":1,"nodes":{},"dependencies":[
        {"module":"retention","source":left,"bindings":{
            "100":{"kind":"record","name":"Settings"},
            "101":{"kind":"record_field_type","record":"Settings","field":"audit"},
            "102":{"kind":"record_field_type","record":"Settings","field":"decision"}
        }},
        {"module":"admissions","source":right,"bindings":{
            "110":{"kind":"record","name":"Settings"},
            "111":{"kind":"record_field_type","record":"Settings","field":"priority"},
            "112":{"kind":"record_field_type","record":"Settings","field":"decision"}
        }}
    ]});
    fs::write(
        dir.path().join("application.component.json"),
        serde_json::to_vec(&application).unwrap(),
    )
    .unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"application.component.json","symbols":[100,101,102,110,111,112]}
        ]}),
    );
    assert!(!error, "{receipt}");
    let symbols = &receipt["refactorings"][0]["assembled_component"]["symbols"];
    for (left, right) in [("100", "110"), ("101", "111"), ("102", "112")] {
        assert!(
            symbols[left].is_number() && symbols[right].is_number(),
            "{symbols}"
        );
        assert_ne!(symbols[left], symbols[right]);
    }
    let before = fs::read(&path).unwrap();
    let graph: Value = serde_json::from_slice(&before).unwrap();
    let module = graph["nodes"]
        .as_object()
        .unwrap()
        .iter()
        .find_map(|(id, node)| {
            (node["kind"] == "module" && node["name"] == "retention")
                .then(|| id.parse::<u32>().unwrap())
        })
        .unwrap();
    let duplicate = graph["next_id"].as_u64().unwrap();
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"insert","node":{"kind":"record_type","name":"Settings","fields":[duplicate+1]}},
            {"op":"insert","node":{"kind":"record_field","name":"another","ty":"i32"}},
            {"op":"replace","id":module,"node":{"kind":"module","name":"retention","functions":[],"exports":[],"records":[symbols["100"],duplicate]}}
        ]}),
    );
    assert!(
        error && super::diagnostic(&receipt, "duplicate_public_record"),
        "{receipt}"
    );
    assert_eq!(fs::read(&path).unwrap(), before);
}
