use super::{Session, diagnostic, empty_block, fs, native_process_guard};
use serde_json::{Value, json};
use std::{path::Path, process::Command};

fn read(session: &mut Session, binding: &Value) -> Value {
    session.insert(json!({"kind":"read","binding":binding}))
}

#[test]
fn a_returned_outcome_publishes_only_its_success_and_can_be_read_inside_a_match() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("report.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let accepted =
        session.insert(json!({"kind":"sum_variant","name":"Ready","payload":"owned_bytes"}));
    let declined = session.insert(json!({"kind":"sum_variant","name":"Declined","payload":"i32"}));
    let outcome = session
        .insert(json!({"kind":"sum_type","name":"ReportOutcome","variants":[accepted,declined]}));
    let outcome_type = json!({"sum":outcome});

    let path = session.insert(json!({"kind":"parameter","name":"path","ty":"path"}));
    let input = read(&mut session, &path);
    let buffer = session.insert(json!({"kind":"byte_buffer","name":"report","source":input}));
    let result = session.insert(json!({"kind":"seal_bytes","buffer":buffer}));
    let body = session.insert(json!({"kind":"block","statements":[buffer]}));
    let load = session.insert(json!({"kind":"function","name":"load","params":[path],
        "body":body,"result":result,"returns":"owned_bytes"}));

    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let eligible = session.insert(json!({"kind":"parameter","name":"eligible","ty":"bool"}));
    let input = read(&mut session, &source);
    let call = session.insert(json!({"kind":"call","function":load,"args":[input]}));
    let yes =
        session.insert(json!({"kind":"sum_value","sum":outcome,"variant":accepted,"payload":call}));
    let reason = session.insert(json!({"kind":"i32","value":17}));
    let no = session
        .insert(json!({"kind":"sum_value","sum":outcome,"variant":declined,"payload":reason}));
    let decision = read(&mut session, &eligible);
    let result = session.insert(json!({"kind":"if_value","condition":decision,
        "when_true":yes,"when_false":no,"returns":outcome_type}));
    let body = empty_block(&mut session);
    let producer = session.insert(
        json!({"kind":"function","name":"produce","params":[source,eligible],
        "body":body,"result":result,"returns":outcome_type}),
    );

    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    let cli = session.insert(
        json!({"kind":"command_line","entry":producer,"output":destination,
        "help":"report SOURCE ELIGIBLE DESTINATION\n"}),
    );
    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"byte_view"}));
    let view = read(&mut session, &candidate);
    let length = session.insert(json!({"kind":"view_len","view":view}));
    let maximum = session.insert(json!({"kind":"size","value":8}));
    let accepts = session
        .insert(json!({"kind":"binary","op":"size_less_than","left":length,"right":maximum}));
    let body = empty_block(&mut session);
    let verifier = session.insert(
        json!({"kind":"function","name":"verify_report","params":[candidate],
        "body":body,"result":accepts,"returns":"bool"}),
    );
    let publication = session.insert(
        json!({"kind":"requirement","targets":[producer],"retained":true,
        "statement":"Publish only the accepted report",
        "publish_output_on_success":{"destination":destination,"protect_completed_input_reads":true,
            "verify_candidate":{"function":verifier}}}),
    );
    session.ok(json!({"op":"set_entry","entry":producer}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("report");
    session.ok(json!({"op":"compile","output":binary}));

    let source_path = temp.path().join("source");
    let output = temp.path().join("output");
    fs::write(&output, b"past").unwrap();
    let run = |eligible: &str, output: &Path| {
        Command::new(&binary)
            .arg(&source_path)
            .arg(eligible)
            .arg(output)
            .output()
            .unwrap()
    };
    assert_eq!(run("false", &output).status.code(), Some(65));
    assert_eq!(run("true", &output).status.code(), Some(74));
    assert_eq!(fs::read(&output).unwrap(), b"past");
    fs::write(&source_path, b"report").unwrap();
    assert!(run("true", &output).status.success());
    assert_eq!(fs::read(&output).unwrap(), b"report");
    assert_eq!(run("true", &source_path).status.code(), Some(65));
    fs::write(&source_path, b"report too long").unwrap();
    assert_eq!(run("true", &output).status.code(), Some(65));
    assert_eq!(fs::read(&output).unwrap(), b"report");

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"set_requirement_retained","id":publication,"retained":false}));
    session.ok(json!({"op":"remove","id":publication}));
    session.ok(json!({"op":"remove","id":cli}));
    session.ok(json!({"op":"remove","id":destination}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let eligible = session.insert(json!({"kind":"parameter","name":"eligible","ty":"bool"}));
    let argument = read(&mut session, &source);
    let decision = read(&mut session, &eligible);
    let completed =
        session.insert(json!({"kind":"call","function":producer,"args":[argument,decision]}));
    let borrowed = session.insert(json!({"kind":"parameter","name":"data","ty":"byte_view"}));
    let data = read(&mut session, &borrowed);
    let length = session.insert(json!({"kind":"view_len","view":data}));
    let length = session.insert(json!({"kind":"size_low_i32","value":length}));
    let reason = session.insert(json!({"kind":"parameter","name":"reason","ty":"i32"}));
    let reason_value = read(&mut session, &reason);
    let inspected = session.insert(
        json!({"kind":"match_sum","sum":outcome,"value":completed,"returns":"i32",
        "arms":[{"variant":accepted,"binding":borrowed,"result":length},
            {"variant":declined,"binding":reason,"result":reason_value}]}),
    );
    let body = empty_block(&mut session);
    let consumer = session.insert(
        json!({"kind":"function","name":"inspect","params":[source,eligible],
        "body":body,"result":inspected,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":consumer}));
    session.ok(json!({"op":"commit"}));
    let inspect = temp.path().join("inspect");
    session.ok(json!({"op":"compile","output":inspect}));
    assert_eq!(
        Command::new(&inspect)
            .arg(&source_path)
            .arg("true")
            .status()
            .unwrap()
            .code(),
        Some(15)
    );
    assert_eq!(
        Command::new(&inspect)
            .arg(&source_path)
            .arg("false")
            .status()
            .unwrap()
            .code(),
        Some(17)
    );

    session.ok(json!({"op":"begin","revision":2}));
    let argument = read(&mut session, &source);
    let decision = read(&mut session, &eligible);
    let unreceived =
        session.insert(json!({"kind":"call","function":producer,"args":[argument,decision]}));
    let discard = session.insert(json!({"kind":"discard","value":unreceived}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[discard]}}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "unbound_owned_outcome"
    ));
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":2}));
    let stored = session.insert(json!({"kind":"record_field","name":"copy","ty":outcome_type}));
    session.insert(json!({"kind":"record_type","name":"Storage","fields":[stored]}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "owned_outcome_type"
    ));
    session.ok(json!({"op":"rollback"}));
    session.close();
}

#[test]
fn library_lowering_diagnoses_owned_outcomes_before_invoking_the_backend() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("report.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let ready =
        session.insert(json!({"kind":"sum_variant","name":"Ready","payload":"owned_bytes"}));
    let refused = session.insert(json!({"kind":"sum_variant","name":"Refused"}));
    let sum = session.insert(json!({"kind":"sum_type","name":"Report","variants":[ready,refused]}));
    let result = session.insert(json!({"kind":"sum_value","sum":sum,"variant":refused}));
    let body = empty_block(&mut session);
    let producer = session.insert(json!({"kind":"function","name":"produce","params":[],
        "body":body,"result":result,"returns":{"sum":sum}}));
    let value = session.insert(json!({"kind":"call","function":producer,"args":[]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let failure = session.insert(json!({"kind":"i32","value":17}));
    let matched = session.insert(
        json!({"kind":"match_sum","sum":sum,"value":value,"returns":"i32",
        "arms":[{"variant":ready,"result":success},{"variant":refused,"result":failure}]}),
    );
    let body = empty_block(&mut session);
    let consumer = session.insert(json!({"kind":"function","name":"consume","params":[],
        "body":body,"result":matched,"returns":"i32"}));
    session.insert(
        json!({"kind":"module","name":"reports","functions":[producer,consumer],
        "exports":[consumer]}),
    );
    session.ok(json!({"op":"set_entry","entry":consumer}));
    session.ok(json!({"op":"commit"}));

    let binary = temp.path().join("report");
    session.ok(json!({"op":"compile","output":binary}));
    assert_eq!(Command::new(binary).status().unwrap().code(), Some(17));

    session.ok(json!({"op":"begin","revision":1}));
    session.insert(
        json!({"kind":"requirement","statement":"Observe rejection","targets":[consumer],
        "inputs":[],"expected_result":17,"retained":true}),
    );
    session.ok(json!({"op":"commit"}));
    let result = session.ask(json!({"op":"verify"}));
    assert!(
        diagnostic(&result, "unsupported_library_effect"),
        "{result}"
    );
    session.ok(json!({"op":"begin","revision":2}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":producer,"output":output,
        "help":"report OUTPUT\n"}),
    );
    session.insert(
        json!({"kind":"requirement","statement":"Only publish a ready report",
        "targets":[producer],"retained":true,
        "publish_output_on_success":{"destination":output,"regular_destination":true}}),
    );
    session.ok(json!({"op":"set_entry","entry":producer}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("publish");
    session.ok(json!({"op":"compile","output":binary}));
    let output = temp.path().join("out");
    fs::write(&output, b"past").unwrap();
    assert_eq!(
        Command::new(binary).arg(&output).status().unwrap().code(),
        Some(65)
    );
    assert_eq!(fs::read(output).unwrap(), b"past");
    session.close();
}

#[test]
fn a_late_choice_can_return_either_already_loaded_buffer() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("report.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let [primary, secondary] = ["primary", "secondary"]
        .map(|name| session.insert(json!({"kind":"parameter","name":name,"ty":"path"})));
    let [first, second] = [&primary, &secondary].map(|parameter| {
        let source = read(&mut session, parameter);
        session.insert(json!({"kind":"byte_buffer","name":"candidate","source":source}))
    });
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let marker = session.insert(json!({"kind":"byte_at","buffer":second,"index":zero}));
    let reject = session.insert(json!({"kind":"i32","value":33}));
    let use_primary =
        session.insert(json!({"kind":"binary","op":"equal","left":marker,"right":reject}));
    let first_value = session.insert(json!({"kind":"seal_bytes","buffer":first}));
    let second_value = session.insert(json!({"kind":"seal_bytes","buffer":second}));
    let select = session.insert(json!({"kind":"if_value","condition":use_primary,
        "when_true":first_value,"when_false":second_value,"returns":"owned_bytes"}));
    let body = session.insert(json!({"kind":"block","statements":[first,second]}));
    let generate = session.insert(
        json!({"kind":"function","name":"generate","params":[primary,secondary],
        "body":body,"result":select,"returns":"owned_bytes"}),
    );
    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    session.insert(
        json!({"kind":"command_line","entry":generate,"output":destination,
        "help":"report PRIMARY SECONDARY DESTINATION\n"}),
    );
    session.insert(json!({"kind":"requirement","targets":[generate],"retained":true,
        "statement":"Publish the selected report and protect both observed inputs",
        "publish_output_on_success":{"destination":destination,"protect_completed_input_reads":true}}));
    session.ok(json!({"op":"set_entry","entry":generate}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("select");
    session.ok(json!({"op":"compile","output":binary}));
    let primary_path = temp.path().join("primary");
    let secondary_path = temp.path().join("secondary");
    let output_path = temp.path().join("output");
    let run = |destination: &Path| {
        Command::new(&binary)
            .args([&primary_path, &secondary_path, destination])
            .output()
            .unwrap()
    };
    fs::write(&primary_path, b"primary report").unwrap();
    for (second_bytes, chosen) in [
        (
            b"secondary report".as_slice(),
            b"secondary report".as_slice(),
        ),
        (b"!declined".as_slice(), b"primary report".as_slice()),
    ] {
        fs::write(&secondary_path, second_bytes).unwrap();
        let outcome = run(&output_path);
        assert!(outcome.status.success(), "{outcome:?}");
        assert_eq!(fs::read(&output_path).unwrap(), chosen);
        assert_eq!(run(&secondary_path).status.code(), Some(65));
        assert_eq!(fs::read(&secondary_path).unwrap(), second_bytes);
    }

    session.ok(json!({"op":"begin","revision":1}));
    let drop_late_choice = session.insert(json!({"kind":"discard","value":select}));
    let replacement = session.insert(json!({"kind":"seal_bytes","buffer":first}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[first,second,drop_late_choice]}}));
    session.ok(
        json!({"op":"replace","id":generate,"node":{"kind":"function","name":"generate",
        "params":[primary,secondary],"body":body,"result":replacement,"returns":"owned_bytes"}}),
    );
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "unbound_owned_bytes"
    ));
    session.ok(json!({"op":"rollback"}));
    session.close();
}
