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
        let mut child = Command::new(env!("CARGO_BIN_EXE_coctra"))
            .arg("session")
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
        let input = self.input.as_mut().unwrap();
        input.write_all(request).unwrap();
        input.write_all(b"\n").unwrap();
        self.response()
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
    assert!(diagnostic(
        &session.ask(json!({"op":"begin","revision":1})),
        "stale_revision"
    ));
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
        br#"{"format":2,"revision":1,"next_id":0,"entry":null,"nodes":{}}"#,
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
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("demo.spg.json");
    let mut session = Session::open(&path);
    let report = replay(&mut session, include_str!("../examples/create.jsonl"));
    assert_eq!(failure_codes(&report), ["type_mismatch", "unfilled_hole"]);
    assert_eq!(
        report.last().unwrap()["result"]["checks"][0]["passed"],
        true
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
        true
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
