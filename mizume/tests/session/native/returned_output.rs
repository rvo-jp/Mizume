use super::{Session, diagnostic, empty_block, fs, initialize, native_process_guard, tool};
use serde_json::json;
use std::{path::Path, process::Command};

#[test]
fn a_cli_publishes_the_verified_return_value_without_passing_the_destination_to_the_function() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("artifact.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));

    let input = session.insert(json!({"kind":"parameter","name":"input","ty":"byte_view"}));
    let expected = session.insert(json!({"kind":"parameter","name":"expected","ty":"byte_view"}));
    let data = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let source = session.insert(json!({"kind":"read","binding":input}));
    let copy = session.insert(json!({"kind":"append_view","buffer":data,"view":source}));
    let body = session.insert(json!({"kind":"block","statements":[data,copy]}));
    let result = session.insert(json!({"kind":"seal_bytes","buffer":data}));
    let producer = session.insert(
        json!({"kind":"function","name":"make_report","params":[input,expected],
        "body":body,"returns":"owned_bytes","result":result}),
    );
    session.insert(
        json!({"kind":"module","name":"reports","functions":[producer],"exports":[producer]}),
    );

    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":producer,"output":destination,
        "positionals":[expected,destination,input],"help":"report EXPECTED OUTPUT INPUT\n"}),
    );
    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"byte_view"}));
    let reference = session.insert(json!({"kind":"parameter","name":"reference","ty":"byte_view"}));
    let view = session.insert(json!({"kind":"read","binding":candidate}));
    let length = session.insert(json!({"kind":"view_len","view":view}));
    let ceiling = session.insert(json!({"kind":"size","value":8}));
    let fits = session
        .insert(json!({"kind":"binary","op":"size_less_than","left":length,"right":ceiling}));
    let actual = session.insert(json!({"kind":"read","binding":candidate}));
    let approved = session.insert(json!({"kind":"read","binding":reference}));
    let matches = session.insert(json!({"kind":"view_equal","left":actual,"right":approved}));
    let allowed = session.insert(json!({"kind":"binary","op":"and","left":fits,"right":matches}));
    let verifier_body = empty_block(&mut session);
    let verifier = session.insert(
        json!({"kind":"function","name":"accept","params":[candidate,reference],
        "body":verifier_body,"returns":"bool","result":allowed}),
    );
    let requirement = session.insert(
        json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"Publish the returned report only after accepting its length",
        "publish_output_on_success":{"destination":destination,"stdout_on_dash":true,
            "verify_candidate":{"function":verifier,"arguments":[expected]}}}),
    );
    let observation = session.insert(json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"The public destination receives the accepted bytes",
        "exit_code":0,"arguments":[{"parameter":input,"value":"saved"},{"parameter":expected,"value":"saved"},{"parameter":destination,"value":"result"}],
        "files":{"setup":{"result":"past"},"expect":{"result":"saved"}}}));
    session.ok(json!({"op":"set_entry","entry":producer}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("report");
    session.ok(json!({"op":"compile","output":binary}));
    let verification = session.ok(json!({"op":"verify","strict":true}));
    let checks = verification["checks"].as_array().unwrap();
    assert_eq!(checks.len(), 1);
    assert_eq!(checks[0]["requirement"], observation);
    assert_eq!(checks[0]["files"], json!([{"name":"result","passed":true}]));

    let path = temp.path().join("out");
    let run_with_reference = |output: &Path, input: &str, expected: &str| {
        Command::new(&binary)
            .current_dir(temp.path())
            .arg(expected)
            .arg(output)
            .arg(input)
            .output()
            .unwrap()
    };
    let run = |output, input| run_with_reference(output, input, input);
    for input in ["", "report"] {
        let outcome = run(&path, input);
        assert!(outcome.status.success(), "{outcome:?}");
        assert_eq!(fs::read(&path).unwrap(), input.as_bytes());
    }
    let stdout = run(Path::new("-"), "report");
    assert!(stdout.status.success());
    assert_eq!(stdout.stdout, b"report");
    let refused = run(Path::new("-"), "long report");
    assert_eq!(refused.status.code(), Some(65));
    assert!(refused.stdout.is_empty());
    assert_eq!(run(&path, "long report").status.code(), Some(65));
    assert_eq!(
        run_with_reference(&path, "new", "old").status.code(),
        Some(65)
    );
    assert_eq!(fs::read(&path).unwrap(), b"report");
    let absent_parent = temp.path().join("absent");
    let inaccessible = absent_parent.join("result");
    assert_eq!(run(&inaccessible, "long report").status.code(), Some(65));
    assert_eq!(run(&inaccessible, "report").status.code(), Some(74));
    assert!(!absent_parent.exists());

    let mut agent = Session::open_as("mcp", &snapshot);
    initialize(&mut agent, "2025-11-25");
    let (error, contract) = tool(
        &mut agent,
        "overview",
        json!({"view":"entry_contract","include_file_paths":true}),
    );
    assert!(!error, "{contract}");
    assert_eq!(contract["returned_output"], destination);
    assert_eq!(contract["output_stdout_on_dash"], true);
    assert_eq!(contract["positionals"][0]["parameter"], expected);
    assert_eq!(contract["positionals"][1]["parameter"], destination);
    assert_eq!(
        contract["publication_verification"]["arguments"],
        json!([expected])
    );
    assert_eq!(
        contract["file_paths"]["write"]["origins"][0]["parameter"],
        destination
    );
    assert_eq!(contract["file_effects"]["write"]["operation"], requirement);
    assert!(contract["file_effects"]["read"].is_null());
    agent.close();

    session.ok(json!({"op":"begin","revision":1}));
    let escaped_path = session.insert(json!({"kind":"read","binding":destination}));
    let manual_save =
        session.insert(json!({"kind":"save_bytes","buffer":data,"path":escaped_path}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[data,copy,manual_save]}}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "binding_out_of_scope"
    ));
    session.ok(json!({"op":"rollback"}));
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(
        json!({"op":"replace","id":destination,"node":{"kind":"parameter","name":" ","ty":"path"}}),
    );
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "empty_name"
    ));
    session.ok(json!({"op":"rollback"}));
    session.close();
}

#[test]
fn returned_output_keeps_protected_names_and_excludes_its_cli_port_from_read_budgets() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("count.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let source_path = session.insert(json!({"kind":"read","binding":source}));
    let previous = session.insert(json!({"kind":"parameter","name":"count","ty":"i32"}));
    let read_count = session.insert(json!({"kind":"read","binding":previous}));
    let next_byte = session.insert(json!({"kind":"parameter","name":"byte","ty":"i32"}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let one = session.insert(json!({"kind":"i32","value":1}));
    let step = session.insert(json!({"kind":"binary","op":"add","left":read_count,"right":one}));
    let length = session.insert(json!({"kind":"fold_file","path":source_path,"initial":zero,
        "state":previous,"byte":next_byte,"update":step,"max_buffer_bytes":32,"stdin_max_bytes":16}));
    let bytes = session.insert(json!({"kind":"byte_buffer","name":"answer"}));
    let append = session.insert(json!({"kind":"append_i32","buffer":bytes,"value":length}));
    let seal = session.insert(json!({"kind":"seal_bytes","buffer":bytes}));
    let body = session.insert(json!({"kind":"block","statements":[bytes,append]}));
    let entry = session.insert(json!({"kind":"function","name":"count","params":[source],
        "body":body,"result":seal,"returns":"owned_bytes"}));

    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"byte_view"}));
    let body = empty_block(&mut session);
    let yes = session.insert(json!({"kind":"bool","value":true}));
    let verifier = session.insert(
        json!({"kind":"function","name":"accept","params":[candidate],
        "body":body,"result":yes,"returns":"bool"}),
    );
    let output = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    session.insert(json!({"kind":"command_line","entry":entry,"output":output,"help":"count SOURCE DESTINATION\n"}));
    session.insert(
        json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Read the named protected source and publish its count",
        "publish_output_on_success":{"destination":output,"protect_inputs":[source],
            "verify_candidate":{"function":verifier}}}),
    );
    let mut read_limit = json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Read at most four bytes from the source in one invocation",
        "file_read_limits":[{"scope":"per_invocation","max_bytes":4}]});
    let limit = session.insert(read_limit.clone());
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("count");
    session.ok(json!({"op":"compile","output":binary}));

    fs::write(temp.path().join("-"), b"abc").unwrap();
    let stdin = temp.path().join("provided-stdin");
    fs::write(&stdin, b"q").unwrap();
    let completed = Command::new(binary)
        .current_dir(temp.path())
        .args(["--", "-", "reported"])
        .stdin(fs::File::open(stdin).unwrap())
        .status()
        .unwrap();
    assert!(completed.success());
    assert_eq!(fs::read(temp.path().join("reported")).unwrap(), b"3");
    fs::copy(&snapshot, temp.path().join("base.spg.json")).unwrap();

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"set_requirement_retained","id":limit,"retained":false}));
    read_limit["file_read_limits"][0]["parameter"] = source;
    session.ok(json!({"op":"replace","id":limit,"node":read_limit}));
    session.ok(json!({"op":"commit"}));
    session.close();
    let mut agent = Session::open_as("mcp", &snapshot);
    initialize(&mut agent, "2025-11-25");
    let (error, review) = tool(
        &mut agent,
        "review",
        json!({"base":"base.spg.json","section":"prior_rules"}),
    );
    assert!(!error, "{review}");
    let row = review["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == limit)
        .unwrap_or_else(|| panic!("missing read limit: {review}"));
    assert_eq!(row["read_limits"]["total"], 1);
    assert_eq!(row["read_limits"]["unavailable"], 0, "{review}");
    assert_eq!(row["read_limits"]["widened"], 0, "{review}");
    agent.close();
}
