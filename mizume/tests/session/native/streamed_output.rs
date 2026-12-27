use super::{Session, diagnostic, empty_block, fs, initialize, native_process_guard, tool};
use serde_json::{Value, json};
use std::{path::Path, process::Command};

fn fold_with_rejection(
    session: &mut Session,
    path: &Value,
    marker: i32,
    candidate_limit: Option<u64>,
    stdin_max_bytes: Option<u32>,
) -> Value {
    let input = session.insert(json!({"kind":"read","binding":path}));
    let state = session.insert(json!({"kind":"parameter","name":"found","ty":"bool"}));
    let byte = session.insert(json!({"kind":"parameter","name":"byte","ty":"i32"}));
    let current = session.insert(json!({"kind":"read","binding":byte}));
    let rejected = session.insert(json!({"kind":"i32","value":marker}));
    let marker =
        session.insert(json!({"kind":"binary","op":"equal","left":current,"right":rejected}));
    let previous = session.insert(json!({"kind":"read","binding":state}));
    let update = session.insert(json!({"kind":"binary","op":"or","left":previous,"right":marker}));
    let initial = session.insert(json!({"kind":"bool","value":false}));
    let mut fold = json!({"kind":"fold_file","path":input,"initial":initial,
        "state":state,"byte":byte,"update":update,"max_buffer_bytes":32768});
    if let Some(maximum) = stdin_max_bytes {
        fold["stdin_max_bytes"] = json!(maximum);
    }
    if let Some(max_bytes) = candidate_limit {
        let found = session.insert(json!({"kind":"read","binding":state}));
        let no = session.insert(json!({"kind":"bool","value":false}));
        let yes = session.insert(json!({"kind":"bool","value":true}));
        let accept = session.insert(json!({"kind":"if_value","condition":found,
            "when_true":no,"when_false":yes,"returns":"bool"}));
        let value = session.insert(json!({"kind":"read","binding":byte}));
        fold["output"] = json!({"candidate":true,"max_bytes":max_bytes,"accept":accept,
            "on_byte":[{"value":value}]});
    }
    session.insert(fold)
}

#[test]
fn a_streamed_artifact_is_verified_in_full_and_bound_to_the_cli_only() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("report.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let generate = session.insert(json!({"kind":"parameter","name":"generate","ty":"bool"}));
    let max_bytes = 9 * 1024 * 1024;
    let fold = fold_with_rejection(
        &mut session,
        &source,
        i32::from(b'!'),
        Some(max_bytes),
        None,
    );
    let store = session.insert(json!({"kind":"discard","value":fold}));
    let selected = session.insert(json!({"kind":"read","binding":generate}));
    let on = session.insert(json!({"kind":"block","statements":[store]}));
    let off = empty_block(&mut session);
    let branch =
        session.insert(json!({"kind":"if","condition":selected,"then_block":on,"else_block":off}));
    let body = session.insert(json!({"kind":"block","statements":[branch]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"generate_report","params":[source,generate],
        "body":body,"result":result,"returns":"i32"}),
    );

    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"path"}));
    let rejected = fold_with_rejection(&mut session, &candidate, i32::from(b'Z'), None, None);
    let yes = session.insert(json!({"kind":"bool","value":true}));
    let no = session.insert(json!({"kind":"bool","value":false}));
    let accepted = session.insert(json!({"kind":"if_value","condition":rejected,
        "when_true":no,"when_false":yes,"returns":"bool"}));
    let body = empty_block(&mut session);
    let verifier = session.insert(
        json!({"kind":"function","name":"accept_report","params":[candidate],
        "body":body,"result":accepted,"returns":"bool"}),
    );

    session.ok(json!({"op":"set_entry","entry":entry}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "invalid_candidate_output"
    ));

    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(json!({"kind":"command_line","entry":entry,"output":output,
        "help":"make-report SOURCE GENERATE OUTPUT\n"}));
    let publication = session.insert(
        json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Publish the verified stream",
        "publish_output_on_success":{"destination":output,"protect_completed_input_reads":true,
            "verify_candidate":{"function":verifier}},
        "file_read_limits":[{"parameter":source,"max_bytes":max_bytes}]}),
    );
    session.ok(json!({"op":"commit"}));

    let binary = temp.path().join("report");
    session.ok(json!({"op":"compile","output":binary}));
    let source_path = temp.path().join("data");
    let output_path = temp.path().join("result");
    let absent = temp.path().join("absent/result");
    fs::write(&output_path, b"previous").unwrap();
    let run = |enabled: bool, destination: &Path| {
        Command::new(&binary)
            .arg(&source_path)
            .arg(enabled.to_string())
            .arg(destination)
            .output()
            .unwrap()
    };
    let nothing = run(false, &output_path);
    assert_eq!(nothing.status.code(), Some(65));
    assert_eq!(
        nothing.stderr,
        b"{\"error\":\"output_candidate_missing\"}\n"
    );
    fs::write(&source_path, b"reject on the last byte!").unwrap();
    assert_eq!(run(true, &absent).status.code(), Some(65));
    fs::write(&source_path, b"Z").unwrap();
    assert_eq!(run(true, &output_path).status.code(), Some(65));
    assert_eq!(fs::read(&output_path).unwrap(), b"previous");

    fs::File::create(&source_path)
        .unwrap()
        .set_len(max_bytes)
        .unwrap();
    assert_eq!(run(true, &absent).status.code(), Some(74));
    assert!(run(true, &output_path).status.success());
    assert_eq!(fs::metadata(&output_path).unwrap().len(), max_bytes);
    let alias = temp.path().join("alias");
    fs::hard_link(&source_path, &alias).unwrap();
    let refused = run(true, &alias);
    assert_eq!(refused.status.code(), Some(65));
    assert_eq!(refused.stderr, b"{\"error\":\"output_input_alias\"}\n");

    let mut agent = Session::open_as("mcp", &snapshot);
    initialize(&mut agent, "2025-11-25");
    let (error, contract) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","include_file_paths":true}),
    );
    assert!(!error, "{contract}");
    assert_eq!(contract["streamed_output"], output);
    assert_eq!(
        contract["file_effects"]["candidate_write"]["operation"],
        fold
    );
    assert_eq!(contract["file_effects"]["write"]["operation"], publication);
    agent.close();
    session.ok(json!({"op":"begin","revision":1}));
    let mut budgets = json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Source and candidate share this invocation budget",
        "file_read_limits":[{"scope":"per_invocation","max_bytes":1}]});
    let budget = session.insert(budgets.clone());
    session.ok(json!({"op":"commit"}));
    fs::copy(&snapshot, temp.path().join("with-budget.spg.json")).unwrap();
    let limited = temp.path().join("limited");
    session.ok(json!({"op":"compile","output":limited}));
    fs::write(&source_path, b"a").unwrap();
    fs::write(&output_path, b"previous").unwrap();
    let result = Command::new(limited)
        .arg(&source_path)
        .arg("true")
        .arg(&output_path)
        .output()
        .unwrap();
    assert_eq!(result.status.code(), Some(65));
    assert_eq!(fs::read(&output_path).unwrap(), b"previous");

    session.ok(json!({"op":"begin","revision":2}));
    session.ok(json!({"op":"set_requirement_retained","id":budget,"retained":false}));
    budgets["file_read_limits"][0]["parameter"] = source;
    session.ok(json!({"op":"replace","id":budget,"node":budgets}));
    session.ok(json!({"op":"commit"}));
    session.close();

    let mut agent = Session::open_as("mcp", &snapshot);
    initialize(&mut agent, "2025-11-25");
    let (error, review) = tool(
        &mut agent,
        "review",
        json!({"base":"with-budget.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{review}");
    let row = review["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == budget)
        .unwrap();
    assert_eq!(row["read_limits"]["widened"], 1, "{review}");
    agent.close();
}

#[test]
fn a_block_candidate_can_patch_its_header_without_knowing_the_delivery_path() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("envelope.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let input = session.insert(json!({"kind":"read","binding":source}));
    let part = session.insert(json!({"kind":"parameter","name":"part","ty":"byte_view"}));
    let state = session.insert(json!({"kind":"parameter","name":"size","ty":"size"}));
    let prefix = session.insert(json!({"kind":"byte_buffer","name":"prefix"}));
    let byte = session.insert(json!({"kind":"i32","value":0}));
    let width = session.insert(json!({"kind":"i32","value":4}));
    let allocate = session.insert(json!({"kind":"append_repeated_byte","buffer":prefix,
        "value":byte,"count":width}));
    let current = session.insert(json!({"kind":"read","binding":part}));
    let length = session.insert(json!({"kind":"view_len","view":current}));
    let previous = session.insert(json!({"kind":"read","binding":state}));
    let advanced =
        session.insert(json!({"kind":"binary","op":"size_add","left":previous,"right":length}));
    let patch = session.insert(json!({"kind":"read","binding":state}));
    let initial = session.insert(json!({"kind":"size","value":0}));
    let mut block_fold = json!({"kind":"fold_file","path":input,"initial":initial,
        "state":state,"update":advanced,"block":{"binding":part,"width":4},"max_buffer_bytes":32,
        "output":{"candidate":true,"max_bytes":32,"copy_input":true,"copy_prefix":prefix,
            "prefix_patch":[{"offset":0,"format":"u32_le","value":patch}]}});
    let fold = session.insert(block_fold.clone());
    let performed = session.insert(json!({"kind":"discard","value":fold}));
    let body = session.insert(json!({"kind":"block","statements":[prefix,allocate,performed]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let producer = session.insert(
        json!({"kind":"function","name":"envelope","params":[source],
        "body":body,"result":success,"returns":"i32"}),
    );
    let destination = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":producer,"output":destination,
        "help":"envelope INPUT OUTPUT\n"}),
    );
    let publication = session.insert(
        json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"Publish the envelope after the final header is ready",
        "publish_output_on_success":{"destination":destination,"protect_completed_input_reads":true}}),
    );
    session.ok(json!({"op":"set_entry","entry":producer}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("envelope");
    session.ok(json!({"op":"compile","output":binary}));
    let input = temp.path().join("input");
    let output = temp.path().join("output");
    fs::write(&input, b"1234567").unwrap();
    assert!(
        Command::new(&binary)
            .args([&input, &output])
            .status()
            .unwrap()
            .success()
    );
    let packed = fs::read(&output).unwrap();
    assert_eq!(&packed[..4], &7u32.to_le_bytes());
    assert_eq!(&packed[4..], b"1234567");
    fs::write(&input, [b'a'; 29]).unwrap();
    assert_eq!(
        Command::new(binary)
            .args([&input, &output])
            .status()
            .unwrap()
            .code(),
        Some(65)
    );
    assert_eq!(fs::read(&output).unwrap(), packed);

    session.ok(json!({"op":"begin","revision":1}));
    let alternate = session.insert(json!({"kind":"parameter","name":"alternate","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":alternate}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let status = session.insert(json!({"kind":"let","name":"status","ty":"i32","value":zero}));
    let state = session.insert(json!({"kind":"parameter","name":"state","ty":"i32"}));
    let current = session.insert(json!({"kind":"read","binding":state}));
    let byte = session.insert(json!({"kind":"parameter","name":"byte","ty":"i32"}));
    let emitted = session.insert(json!({"kind":"read","binding":byte}));
    let initial = session.insert(json!({"kind":"i32","value":0}));
    let reject = session.insert(json!({"kind":"bool","value":true}));
    let mut declined_fold = json!({"kind":"fold_file","path":path,"initial":initial,"state":state,
        "byte":byte,"update":current,"status":status,"max_buffer_bytes":32,
        "output":{"candidate":true,"max_bytes":32,"reject_when":reject,"on_byte":[{"value":emitted}]}});
    let declined = session.insert(declined_fold.clone());
    let catch = session.insert(json!({"kind":"discard","value":declined}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block",
        "statements":[prefix,allocate,performed,status,catch]}}));
    session.ok(
        json!({"op":"replace","id":producer,"node":{"kind":"function","name":"envelope",
        "params":[source,alternate],"body":body,"result":success,"returns":"i32"}}),
    );
    session.ok(json!({"op":"commit"}));

    let fallback = temp.path().join("fallback");
    session.ok(json!({"op":"compile","output":fallback}));
    fs::write(&input, b"1234567").unwrap();
    let secondary = temp.path().join("alternate");
    fs::write(&secondary, b"old").unwrap();
    let alias = temp.path().join("alias");
    fs::hard_link(&secondary, &alias).unwrap();
    let run = || {
        Command::new(&fallback)
            .args([&input, &secondary, &alias])
            .output()
            .unwrap()
    };
    // The final buffered bytes are rejected after EOF. The whole input was acquired.
    let refused = run();
    assert_eq!(refused.status.code(), Some(65));
    assert_eq!(refused.stderr, b"{\"error\":\"output_input_alias\"}\n");
    assert_eq!(fs::read(&alias).unwrap(), b"old");
    // A rejection in the first full window precedes an observed EOF.
    fs::write(&secondary, [b'x'; 33]).unwrap();
    assert!(run().status.success());
    assert_eq!(fs::read(&alias).unwrap(), packed);
    assert_eq!(fs::metadata(&secondary).unwrap().len(), 33);

    session.ok(json!({"op":"begin","revision":2}));
    let owner = session.insert(json!({"kind":"discard","value":zero}));
    let banner = session.insert(json!({"kind":"byte_view_literal","bytes":b"HEAD:"}));
    let banner = session.insert(json!({"kind":"append_artifact","artifact":owner,"view":banner}));
    for operation in [&mut block_fold, &mut declined_fold] {
        let output = operation["output"].as_object_mut().unwrap();
        output.remove("candidate");
        output.insert("artifact".into(), owner.clone());
    }
    session.ok(json!({"op":"replace","id":reject,"node":{"kind":"bool","value":false}}));
    declined_fold["output"]
        .as_object_mut()
        .unwrap()
        .remove("reject_when");
    declined_fold["output"]["accept"] = reject.clone();
    session.ok(json!({"op":"replace","id":declined,"node":declined_fold}));
    session.ok(json!({"op":"replace","id":fold,"node":block_fold}));
    let build = session.insert(
        json!({"kind":"block","statements":[banner,status,catch,prefix,allocate,performed]}),
    );
    let length = session.insert(json!({"kind":"parameter","name":"length","ty":"size"}));
    let completed = session.insert(json!({"kind":"submit_artifact","artifact":owner}));
    let inspect = session.insert(json!({"kind":"block","statements":[completed]}));
    let error = session.insert(json!({"kind":"parameter","name":"error","ty":"i32"}));
    let failed = session.insert(json!({"kind":"block","statements":[]}));
    session.ok(
        json!({"op":"replace","id":owner,"node":{"kind":"with_artifact","max_bytes":32,
        "build":build,"extent":length,"body":inspect,"status":error,"on_failure":failed}}),
    );
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[owner]}}));
    session.ok(json!({"op":"set_requirement_retained","id":publication,"retained":false}));
    session.ok(json!({"op":"replace","id":publication,"node":{"kind":"requirement","targets":[producer],"retained":true,
        "statement":"Publish an independently assembled envelope",
        "publish_output_on_success":{"destination":destination,"protect_inputs":[source,alternate]}}}));
    session.ok(json!({"op":"commit"}));
    let append = temp.path().join("append");
    session.ok(json!({"op":"compile","output":append}));
    // A successful append is shorter than the rejected output it replaces.
    fs::write(&secondary, [b'x'; 18]).unwrap();
    let execute = || {
        Command::new(&append)
            .args([&input, &secondary, &output])
            .output()
            .unwrap()
    };
    let result = execute();
    assert!(result.status.success(), "{result:?}");
    let expected = [b"HEAD:".as_slice(), &packed].concat();
    assert_eq!(fs::read(&output).unwrap(), expected);
    fs::write(&input, [b'y'; 24]).unwrap();
    let result = execute();
    assert_eq!(result.status.code(), Some(65), "{result:?}");
    assert_eq!(fs::read(&output).unwrap(), expected);
    session.close();
}

#[test]
fn an_artifact_view_verifies_the_candidate_before_preparing_its_destination() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("private.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let fold = fold_with_rejection(&mut session, &source, i32::from(b'!'), Some(32), Some(32));
    let stage = session.insert(json!({"kind":"discard","value":fold}));
    let body = session.insert(json!({"kind":"block","statements":[stage]}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let generate = session.insert(
        json!({"kind":"function","name":"generate","params":[source],
        "body":body,"result":zero,"returns":"i32"}),
    );
    let candidate =
        session.insert(json!({"kind":"parameter","name":"candidate","ty":"artifact_view"}));
    let observed = session.insert(json!({"kind":"read","binding":candidate}));
    let extent = session.insert(json!({"kind":"parameter","name":"bytes","ty":"size"}));
    let inspected = empty_block(&mut session);
    let scope = session.insert(json!({"kind":"with_file_input","artifact":observed,
        "extent":extent,"body":inspected}));
    let one = session.insert(json!({"kind":"size","value":1}));
    let offset = session.insert(json!({"kind":"size","value":0}));
    let first = session.insert(json!({"kind":"byte_buffer","name":"first_byte",
        "range":{"input":scope,"offset":offset,"length":one}}));
    let offset = session.insert(json!({"kind":"i32","value":0}));
    let value = session.insert(json!({"kind":"byte_at","buffer":first,"index":offset}));
    let wanted = session.insert(json!({"kind":"i32","value":65}));
    let agrees = session.insert(json!({"kind":"binary","op":"equal","left":value,"right":wanted}));
    let initial = session.insert(json!({"kind":"bool","value":false}));
    let accepted =
        session.insert(json!({"kind":"let","name":"accepted","ty":"bool","value":initial}));
    let save = session.insert(json!({"kind":"set","binding":accepted,"value":agrees}));
    session.ok(
        json!({"op":"replace","id":inspected,"node":{"kind":"block","statements":[first,save]}}),
    );
    let body = session.insert(json!({"kind":"block","statements":[accepted,scope]}));
    let result = session.insert(json!({"kind":"read","binding":accepted}));
    let verifier = session.insert(
        json!({"kind":"function","name":"inspect","params":[candidate],
        "body":body,"result":result,"returns":"bool"}),
    );
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":generate,"output":output,
        "help":"report INPUT OUTPUT\n"}),
    );
    let publication = session.insert(
        json!({"kind":"requirement","targets":[generate],"retained":true,
        "statement":"Publish only the privately verified candidate",
        "publish_output_on_success":{"destination":output,"stdout_on_dash":true,
            "protect_completed_input_reads":true,"verify_candidate":{"function":verifier}}}),
    );
    session.ok(json!({"op":"set_entry","entry":generate}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("report");
    session.ok(json!({"op":"compile","output":binary}));
    let source_parameter = source;
    let source = temp.path().join("input");
    let missing = temp.path().join("missing/output");
    let existing = temp.path().join("existing");
    fs::write(&existing, b"past").unwrap();
    let run = |bytes: &[u8], destination: &Path| {
        fs::write(&source, bytes).unwrap();
        Command::new(&binary)
            .current_dir(temp.path())
            .args([&source, destination])
            .output()
            .unwrap()
    };
    assert_eq!(run(b"B", &missing).status.code(), Some(65));
    assert_eq!(run(b"B", &existing).status.code(), Some(65));
    assert_eq!(fs::read(&existing).unwrap(), b"past");
    assert_eq!(run(b"A", &missing).status.code(), Some(74));
    assert!(run(b"ABC", &existing).status.success());
    assert_eq!(fs::read(existing).unwrap(), b"ABC");
    let stream = Path::new("-");
    let accepted = run(b"ABC", stream);
    assert!(accepted.status.success());
    assert_eq!(accepted.stdout, b"ABC");
    let declined = run(b"B", stream);
    assert_eq!(declined.status.code(), Some(65));
    assert!(declined.stdout.is_empty());

    let receiver = fs::OpenOptions::new().write(true).open(&source).unwrap();
    fs::write(&source, b"A").unwrap();
    let protected = Command::new(&binary)
        .current_dir(temp.path())
        .arg(&source)
        .arg("-")
        .stdout(receiver)
        .output()
        .unwrap();
    assert_eq!(protected.status.code(), Some(65));
    assert_eq!(protected.stderr, b"{\"error\":\"output_input_alias\"}\n");
    assert_eq!(fs::read(&source).unwrap(), b"A");

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"set_requirement_retained","id":publication,"retained":false}));
    session.ok(json!({"op":"replace","id":publication,"node":{
        "kind":"requirement","targets":[generate],"retained":true,
        "statement":"Protect the named source on both delivery routes",
        "publish_output_on_success":{"destination":output,"stdout_on_dash":true,
            "protect_inputs":[source_parameter]}
    }}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("report-no-verifier");
    session.ok(json!({"op":"compile","output":binary}));
    fs::write(temp.path().join("-"), b"named").unwrap();
    let input = fs::File::open(&source).unwrap();
    let receiver = fs::OpenOptions::new().append(true).open(&source).unwrap();
    let delivered = Command::new(&binary)
        .current_dir(temp.path())
        .args(["-", "-"])
        .stdin(input)
        .stdout(receiver)
        .output()
        .unwrap();
    assert!(delivered.status.success());
    assert_eq!(fs::read(&source).unwrap(), b"Anamed");
    assert_eq!(fs::read(temp.path().join("-")).unwrap(), b"named");
    session.close();

    let mut mcp = Session::open_as("mcp", &temp.path().join("private.spg.json"));
    initialize(&mut mcp, "2025-11-25");
    let (failed, summary) = tool(
        &mut mcp,
        "overview",
        json!({"names":["inspect"],"include_file_effects":true}),
    );
    assert!(!failed, "{summary}");
    assert_eq!(
        summary["roots"][0]["file_effects"]["candidate_read"]["operation"],
        scope
    );
    mcp.close();
}

#[test]
fn byte_transforms_distinguish_predicate_rejection_from_capacity() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let mut component: Value = serde_json::from_str(r#"{
        "format":1,"entry":31,"nodes":{
        "1":{"kind":"parameter","name":"source","ty":"path"},
        "2":{"kind":"parameter","name":"destination","ty":"path"},
        "3":{"kind":"read","binding":1},
        "4":{"kind":"read","binding":2},
        "5":{"kind":"i32","value":0},
        "6":{"kind":"parameter","name":"last","ty":"i32"},
        "7":{"kind":"parameter","name":"byte","ty":"i32"},
        "8":{"kind":"read","binding":7},
        "9":{"kind":"read","binding":6},
        "10":{"kind":"i32","value":33},
        "11":{"kind":"binary","op":"equal","left":9,"right":10},
        "12":{"kind":"read","binding":6},
        "13":{"kind":"i32","value":63},
        "14":{"kind":"binary","op":"equal","left":12,"right":13},
        "15":{"kind":"bool","value":false},
        "16":{"kind":"bool","value":true},
        "17":{"kind":"if_value","condition":14,"when_true":15,"when_false":16,"returns":"bool"},
        "18":{"kind":"read","binding":7},
        "19":{"kind":"i32","value":0},
        "20":{"kind":"let","name":"status","ty":"i32","value":19},
        "21":{"kind":"i32","value":-123},
        "22":{"kind":"let","name":"rejected_at","ty":"i32","value":21},
        "23":{"kind":"fold_file","path":3,"initial":5,"state":6,"byte":7,"update":8,
            "status":20,"max_buffer_bytes":4,"output":{"path":4,"max_bytes":6,"reject_when":11,
            "accept":17,"rejected_state":22,"on_byte":[{"value":18}],"on_end":[{"value":80,"when":79}],
            "validation":{"enabled":71,"initial":72,"state":73,"update":76,"accept":77,"reject_when":78}}},
        "24":{"kind":"discard","value":23},
        "25":{"kind":"byte_buffer","name":"report"},
        "26":{"kind":"read","binding":22},
        "27":{"kind":"append_i32","buffer":25,"value":26},
        "28":{"kind":"write_stream","buffer":25,"stream":"stdout"},
        "29":{"kind":"block","statements":[20,22,24,25,27,28]},
        "30":{"kind":"read","binding":20},
        "31":{"kind":"function","name":"copy_checked","params":[1,2,70],"body":29,"result":30,"returns":"i32"},
        "32":{"kind":"requirement","statement":"Bound each input", "targets":[31], "retained":true,
            "file_read_limits":[{"parameter":1,"max_bytes":16}]},
        "70":{"kind":"parameter","name":"extra_validation","ty":"bool"},
        "71":{"kind":"read","binding":70},
        "72":{"kind":"bool","value":false},
        "73":{"kind":"parameter","name":"rejected","ty":"bool"},
        "74":{"kind":"read","binding":7},
        "75":{"kind":"i32","value":64},
        "76":{"kind":"binary","op":"equal","left":74,"right":75},
        "77":{"kind":"bool","value":true},
        "78":{"kind":"read","binding":73},
        "79":{"kind":"binary","op":"equal","left":81,"right":82},
        "80":{"kind":"i32","value":256},
        "81":{"kind":"read","binding":6},
        "82":{"kind":"i32","value":37}
    }}"#).unwrap();
    let cases = [
        ("ab", false, 0, "-123", "ab"),
        ("12345!tail", false, 65, "33", "prior"),
        ("ab?", false, 65, "63", "prior"),
        ("abcdefg", false, 65, "-123", "prior"),
        ("01234567890123456", false, 65, "-123", "prior"),
        ("ab@", true, 65, "-123", "prior"),
        ("ab%", true, 65, "-123", "prior"),
        ("ab!", true, 65, "33", "prior"),
    ];
    for (index, (input, validate, code, observed, output)) in cases.into_iter().enumerate() {
        component["nodes"][(40 + index).to_string()] = json!({"kind":"requirement",
            "statement":"Report a predicate rejection without conflating it with a capacity failure",
            "targets":[31],"retained":true,"argv":["input","output",validate.to_string()],"exit_code":code,
            "streams":{"stdout":observed,"stderr":""},
            "files":{"setup":{"input":input,"output":"prior"},"expect":{"output":output}}});
    }
    fs::write(
        root.join("observed.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, output) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"copy-checked",
        "edits":[{"op":"assemble_component","component":"observed.component.json","symbols":[20,23]}]}),
    );
    assert!(!failed, "{output}");
    assert_eq!(
        output["verified_requirements"].as_array().unwrap().len(),
        cases.len()
    );
    let ids = &output["refactorings"][0]["assembled_component"]["symbols"];
    let saved: Value =
        serde_json::from_slice(&fs::read(root.join("project.spg.json")).unwrap()).unwrap();
    let mut fold = saved["nodes"][ids["23"].as_u64().unwrap().to_string()].clone();
    fold["output"]["rejected_state"] = ids["20"].clone();
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,
        "edits":[{"op":"replace","id":ids["23"],"node":fold}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "invalid_rejected_byte_state"),
        "{rejected}"
    );
    session.close();
}
