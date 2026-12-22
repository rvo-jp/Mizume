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
    let data = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let source = session.insert(json!({"kind":"read","binding":input}));
    let copy = session.insert(json!({"kind":"append_view","buffer":data,"view":source}));
    let body = session.insert(json!({"kind":"block","statements":[data,copy]}));
    let result = session.insert(json!({"kind":"seal_bytes","buffer":data}));
    let producer = session.insert(
        json!({"kind":"function","name":"make_report","params":[input],
        "body":body,"returns":"owned_bytes","result":result}),
    );
    session.insert(
        json!({"kind":"module","name":"reports","functions":[producer],"exports":[producer]}),
    );

    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":producer,"output":destination,
        "positionals":[destination,input],"help":"report OUTPUT INPUT\n"}),
    );
    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"byte_view"}));
    let view = session.insert(json!({"kind":"read","binding":candidate}));
    let length = session.insert(json!({"kind":"view_len","view":view}));
    let ceiling = session.insert(json!({"kind":"size","value":8}));
    let allowed = session
        .insert(json!({"kind":"binary","op":"size_less_than","left":length,"right":ceiling}));
    let verifier_body = empty_block(&mut session);
    let verifier = session.insert(
        json!({"kind":"function","name":"accept","params":[candidate],
        "body":verifier_body,"returns":"bool","result":allowed}),
    );
    let requirement = session.insert(json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"Publish the returned report only after accepting its length",
        "publish_output_on_success":{"destination":destination,"verify_candidate":{"function":verifier}}}));
    let observation = session.insert(json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"The public destination receives the accepted bytes",
        "exit_code":0,"arguments":[{"parameter":input,"value":"saved"},{"parameter":destination,"value":"result"}],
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
    let run = |output: &Path, input: &str| {
        Command::new(&binary)
            .arg(output)
            .arg(input)
            .output()
            .unwrap()
    };
    for input in ["", "report"] {
        let outcome = run(&path, input);
        assert!(outcome.status.success(), "{outcome:?}");
        assert_eq!(fs::read(&path).unwrap(), input.as_bytes());
    }
    assert_eq!(run(&path, "long report").status.code(), Some(65));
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
    assert_eq!(contract["positionals"][0]["parameter"], destination);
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
    session.close();
}
