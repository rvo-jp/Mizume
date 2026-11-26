use serde_json::{Value, json};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
};

struct Session {
    child: Child,
    input: Option<ChildStdin>,
    output: BufReader<ChildStdout>,
}

impl Session {
    fn open(path: &Path) -> Self {
        Self::open_as("session", path)
    }

    fn open_as(command: &str, path: &Path) -> Self {
        Self::start(
            &mut Command::new(env!("CARGO_BIN_EXE_mizume")),
            command,
            path,
        )
    }

    fn start(process: &mut Command, command: &str, path: &Path) -> Self {
        let mut child = process
            .arg(command)
            .arg(path)
            .current_dir(path.parent().unwrap())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let input = child.stdin.take();
        let output = BufReader::new(child.stdout.take().unwrap());
        Self {
            child,
            input,
            output,
        }
    }

    fn response(&mut self) -> Value {
        let mut line = String::new();
        assert_ne!(self.output.read_line(&mut line).unwrap(), 0);
        serde_json::from_str(&line).unwrap()
    }

    fn raw(&mut self, request: &[u8]) -> Value {
        self.send(request);
        self.response()
    }

    fn send(&mut self, request: &[u8]) {
        let input = self.input.as_mut().unwrap();
        input.write_all(request).unwrap();
        input.write_all(b"\n").unwrap();
    }

    fn ask(&mut self, request: Value) -> Value {
        self.raw(&serde_json::to_vec(&request).unwrap())
    }

    fn ok(&mut self, request: Value) -> Value {
        let response = self.ask(request);
        assert_eq!(response["ok"], true, "{response}");
        response["result"].clone()
    }

    fn insert(&mut self, node: Value) -> Value {
        self.ok(json!({"op":"insert","node":node}))["id"].clone()
    }

    fn close(mut self) {
        self.input.take();
        assert!(self.child.wait().unwrap().success());
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn diagnostic(response: &Value, code: &str) -> bool {
    response["diagnostics"]
        .as_array()
        .unwrap()
        .iter()
        .any(|d| d["code"] == code)
}

fn entry(session: &mut Session, body: Value, result: Value) -> Value {
    let main = session.insert(json!({
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":result
    }));
    session.ok(json!({"op":"set_entry","entry":main}));
    main
}

fn empty_block(session: &mut Session) -> Value {
    session.insert(json!({"kind":"block","statements":[]}))
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
fn native_process_guard() -> std::sync::MutexGuard<'static, ()> {
    // Exercise the real two-second timeout without contention from other
    // tests launching and validating fresh native executables.
    static NATIVE: std::sync::Mutex<()> = std::sync::Mutex::new(());
    NATIVE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
#[test]
fn llm_operations_replay_across_sessions() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("demo.spg.json");
    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("../examples/create.jsonl"));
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
    let report = replay(&mut session, include_str!("../examples/update.jsonl"));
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
fn replay(session: &mut Session, requests: &str) -> Vec<Value> {
    requests
        .lines()
        .map(|line| session.raw(line.as_bytes()))
        .collect()
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
fn failure_codes(responses: &[Value]) -> Vec<&str> {
    responses
        .iter()
        .filter(|response| response["ok"] == false)
        .flat_map(|response| response["diagnostics"].as_array().unwrap())
        .map(|diagnostic| diagnostic["code"].as_str().unwrap())
        .collect()
}

fn rpc(session: &mut Session, method: &str, params: Value) -> Value {
    session.ask(json!({"jsonrpc":"2.0","id":"request","method":method,"params":params}))
}

fn tool(session: &mut Session, name: &str, args: Value) -> (bool, Value) {
    let response = rpc(session, "tools/call", json!({"name":name,"arguments":args}));
    assert_eq!(response["id"], "request");
    let result = &response["result"];
    let error = result["isError"].as_bool().expect("tool result");
    let body = serde_json::from_str(result["content"][0]["text"].as_str().unwrap()).unwrap();
    (error, body)
}

fn initialize(session: &mut Session, version: &str) -> Value {
    let response = rpc(
        session,
        "initialize",
        json!({
            "protocolVersion":version, "capabilities":{}, "clientInfo":{"name":"mizume-test","version":"1"}
        }),
    );
    session.send(br#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#);
    response
}

fn insert(node: Value) -> Value {
    json!({"op":"insert","node":node})
}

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
    let node = &tools[3]["inputSchema"]["properties"]["edits"]["items"]["properties"]["node"];
    assert_eq!(node["required"], json!(["kind"]));
    let fields = &node["properties"];
    assert_eq!(
        fields["result"]["oneOf"][1]["required"],
        json!(["record", "returned", "lengths"])
    );
    assert!(
        fields["signature"]["properties"]["params"]["items"]["enum"]
            .as_array()
            .unwrap()
            .contains(&json!("mutable_u8_bytes"))
    );
    assert_eq!(fields["non_null_empty"]["uniqueItems"], true);
    let files = &fields["files"]["properties"];
    for (field, types) in [
        ("setup", json!(["string", "array"])),
        ("expect", json!(["string", "array", "null"])),
    ] {
        let options = &files[field]["additionalProperties"]["oneOf"];
        assert_eq!(
            options[1]["properties"]["count"]["maximum"],
            8 * 1024 * 1024
        );
        let contents = &options[0];
        assert_eq!(contents["type"], types);
        assert_eq!(
            contents["items"],
            json!({"type":"integer","minimum":0,"maximum":255})
        );
        assert_eq!(contents["maxItems"], 8 * 1024 * 1024);
    }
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
            "inspect_c_header"
        ]
    );
    assert_eq!(
        rpc(&mut session, "tools/call", json!({"name":"unknown"}))["error"]["code"],
        -32602
    );
    assert!(
        tool(&mut session, "describe", json!({})).1["nodes"]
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
    assert_eq!(guide, tool(&mut session, "describe", json!({})).1["nodes"]);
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

    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
#[test]
fn native_tally_initializes_arrays_and_checks_element_access() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("tally.spg.json");
    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("../examples/tally.jsonl"));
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
exec /usr/bin/clang "$@"
"#,
    )
    .unwrap();
    fs::set_permissions(&compiler, fs::Permissions::from_mode(0o755)).unwrap();
    let mut paths = vec![root.to_owned()];
    paths.extend(std::env::split_paths(&std::env::var_os("PATH").unwrap()));
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process
        .env("PATH", std::env::join_paths(paths).unwrap())
        .env("DELIVERY_TEST_DIR", root);
    let mut session = Session::start(&mut process, "mcp", &snapshot);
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
    let (failed, result) = tool(&mut session, "build", json!({"output":"recovered"}));
    assert!(!failed && result["revision"] == 2, "{result}");
    assert_eq!(
        Command::new(root.join("recovered"))
            .status()
            .unwrap()
            .code(),
        Some(43)
    );
    session.close();
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
    let git = |args: &[&str]| {
        let output = Command::new("git")
            .current_dir(root)
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .args([
                "-c",
                "user.name=Mizume Test",
                "-c",
                "user.email=test@example.invalid",
            ])
            .args(args)
            .output()
            .unwrap();
        assert!(output.status.success(), "{output:?}");
        String::from_utf8(output.stdout).unwrap().trim().to_owned()
    };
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[test]
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    assert_eq!(
        after.ok(json!({"op":"verify"}))["checks"][0]["passed"],
        true
    );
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
    let git = |args: &[&str]| {
        let output = Command::new("git")
            .current_dir(dir.path())
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .args([
                "-c",
                "user.name=Mizume Test",
                "-c",
                "user.email=test@example.invalid",
            ])
            .args(args)
            .output()
            .unwrap();
        assert!(output.status.success(), "{output:?}");
        String::from_utf8(output.stdout).unwrap().trim().to_owned()
    };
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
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
