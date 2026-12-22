use super::{Session, diagnostic, empty_block, fs, native_process_guard};
use serde_json::{Value, json};
use std::{path::Path, process::Command};

fn stage(session: &mut Session, buffer: &Value, destination: &Value) -> Value {
    let path = session.insert(json!({"kind":"read","binding":destination}));
    session.insert(json!({"kind":"save_bytes","buffer":buffer,"path":path}))
}

fn report(session: &mut Session, text: &str, destination: &Value) -> Value {
    let buffer = session.insert(json!({"kind":"byte_buffer","name":"diagnosis"}));
    let append = session.insert(json!({"kind":"append_text","buffer":buffer,"text":text}));
    let stage = stage(session, &buffer, destination);
    session.insert(json!({"kind":"block","statements":[buffer,append,stage]}))
}

#[test]
fn observed_file_outcomes_use_distinct_paths_and_publish_only_complete_data() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("report.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":source}));
    let available = empty_block(&mut session);
    let absent = report(&mut session, "alternate", &destination);
    let unavailable = report(&mut session, "provisional", &destination);
    let observation = session.insert(json!({"kind":"with_file_bytes","path":path,
        "body":available,"on_missing":absent,"on_unavailable":unavailable}));
    let publishing = stage(&mut session, &observation, &destination);
    session.ok(
        json!({"op":"replace","id":available,"node":{"kind":"block","statements":[publishing]}}),
    );
    let body = session.insert(json!({"kind":"block","statements":[observation]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"report","params":[source,destination],
        "body":body,"returns":"i32","result":success}),
    );
    session.insert(
        json!({"kind":"command_line","entry":entry,"positionals":[source,destination],
        "help":"report SOURCE DESTINATION\n"}),
    );
    session.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Publish without overwriting a distinct consulted input",
        "publish_output_on_success":{"destination":destination,"protect_completed_input_reads":true}}));
    session.insert(
        json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Accept no more than four source bytes",
        "file_read_limits":[{"parameter":source,"max_bytes":4}]}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let program = temp.path().join("report");
    session.ok(json!({"op":"compile","output":program}));

    let input = temp.path().join("input");
    let output = temp.path().join("output");
    let run = |source: &Path, destination: &Path| {
        Command::new(&program)
            .arg(source)
            .arg(destination)
            .output()
            .unwrap()
    };
    let missing = run(&input, &output);
    assert!(missing.status.success(), "{missing:?}");
    assert_eq!(fs::read(&output).unwrap(), b"alternate");
    let unreadable = run(temp.path(), &output);
    assert!(unreadable.status.success(), "{unreadable:?}");
    assert_eq!(fs::read(&output).unwrap(), b"provisional");
    let unnamed = run(Path::new(""), &output);
    assert!(unnamed.status.success(), "{unnamed:?}");
    assert_eq!(fs::read(&output).unwrap(), b"provisional");
    for data in [b"data".as_slice(), b"".as_slice()] {
        fs::write(&input, data).unwrap();
        let read = run(&input, &output);
        assert!(read.status.success(), "{read:?}");
        assert_eq!(fs::read(&output).unwrap(), data);
    }
    fs::write(&input, b"five!").unwrap();
    fs::write(&output, b"previous").unwrap();
    assert_eq!(run(&input, &output).status.code(), Some(65));
    assert_eq!(fs::read(&output).unwrap(), b"previous");

    fs::write(&input, b"data").unwrap();
    fs::remove_file(&output).unwrap();
    fs::hard_link(&input, &output).unwrap();
    let alias = run(&input, &output);
    assert_eq!(alias.status.code(), Some(65));
    assert_eq!(alias.stderr, b"{\"error\":\"output_input_alias\"}\n");
    assert_eq!(fs::read(&input).unwrap(), b"data");

    session.ok(json!({"op":"begin","revision":1}));
    let invalid_save = stage(&mut session, &observation, &destination);
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[observation,invalid_save]}}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "binding_out_of_scope"
    ));
    session.ok(json!({"op":"rollback"}));
    session.close();
}
