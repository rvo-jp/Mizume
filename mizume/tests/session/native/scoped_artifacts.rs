use super::{Command, Session, diagnostic, json, native_process_guard};

#[test]
fn scoped_artifacts_stage_large_content_and_deny_reads_after_a_failed_build() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("scope.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let bytes = session.insert(json!({"kind":"byte_buffer","name":"chunk"}));
    let fill = session.insert(json!({"kind":"i32","value":113}));
    let chunk_size = session.insert(json!({"kind":"i32","value":65536}));
    let write_fill = session.insert(
        json!({"kind":"append_repeated_byte","buffer":bytes,"value":fill,"count":chunk_size}),
    );
    let placeholder = session.insert(json!({"kind":"discard","value":fill}));
    let current = session.insert(json!({"kind":"buffer_view","buffer":bytes}));
    let stream_chunk =
        session.insert(json!({"kind":"append_artifact","artifact":placeholder,"view":current}));
    let lower = session.insert(json!({"kind":"size","value":0}));
    let upper = session.insert(json!({"kind":"size","value":129}));
    let index = session.insert(json!({"kind":"parameter","name":"index","ty":"size"}));
    let step = session.insert(json!({"kind":"block","statements":[stream_chunk]}));
    let repeat = session
        .insert(json!({"kind":"for_range","index":index,"start":lower,"end":upper,"body":step}));
    let tail = session.insert(json!({"kind":"byte_view_literal","bytes":[120,121,122]}));
    let write_tail =
        session.insert(json!({"kind":"append_artifact","artifact":placeholder,"view":tail}));
    let empty = session.insert(json!({"kind":"byte_view_literal","bytes":[]}));
    let last_append =
        session.insert(json!({"kind":"append_artifact","artifact":placeholder,"view":empty}));
    let trace = session.insert(json!({"kind":"byte_buffer","name":"trace"}));
    let built = session.insert(json!({"kind":"append_text","buffer":trace,"text":"built"}));
    let last_step = session.insert(json!({"kind":"write_stream","buffer":trace,"stream":"stderr"}));
    let build = session.insert(json!({"kind":"block",
        "statements":[bytes,write_fill,repeat,write_tail,last_append,trace,built,last_step]}));

    let extent = session.insert(json!({"kind":"parameter","name":"length","ty":"size"}));
    let end = session.insert(json!({"kind":"read","binding":extent}));
    let three = session.insert(json!({"kind":"size","value":3}));
    let tail_offset =
        session.insert(json!({"kind":"binary","op":"size_subtract","left":end,"right":three}));
    let tail_size = session.insert(json!({"kind":"size","value":3}));
    let final_bytes = session.insert(json!({"kind":"byte_buffer","name":"tail","range":{
        "input":placeholder,"offset":tail_offset,"length":tail_size}}));
    let zero = session.insert(json!({"kind":"size","value":0}));
    let one = session.insert(json!({"kind":"size","value":1}));
    let first_byte = session.insert(json!({"kind":"byte_buffer","name":"head","range":{
        "input":placeholder,"offset":zero,"length":one}}));
    let print_first =
        session.insert(json!({"kind":"write_stream","buffer":first_byte,"stream":"stdout"}));
    let print_last =
        session.insert(json!({"kind":"write_stream","buffer":final_bytes,"stream":"stdout"}));
    let read = session.insert(
        json!({"kind":"block","statements":[final_bytes,first_byte,print_first,print_last]}),
    );
    let status = session.insert(json!({"kind":"parameter","name":"failure","ty":"i32"}));
    let code_before = session.insert(json!({"kind":"i32","value":0}));
    let exit = session.insert(json!({"kind":"let","name":"exit","ty":"i32","value":code_before}));
    let failed_value = session.insert(json!({"kind":"read","binding":status}));
    let fail = session.insert(json!({"kind":"set","binding":exit,"value":failed_value}));
    let on_failure = session.insert(json!({"kind":"block","statements":[fail]}));
    let artifact = |max_bytes| {
        json!({"kind":"with_artifact","max_bytes":max_bytes,
        "build":build,"extent":extent,"body":read,"status":status,"on_failure":on_failure})
    };
    let length = 129 * 65536 + 3;
    session.ok(json!({"op":"replace","id":placeholder,"node":artifact(length)}));
    let body = session.insert(json!({"kind":"block","statements":[exit,placeholder]}));
    let result = session.insert(json!({"kind":"read","binding":exit}));
    let entry = session.insert(json!({"kind":"function","name":"materialize","params":[],"body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let run = |session: &mut Session, name, status, stdout: &str| {
        let binary = temp.path().join(name);
        session.ok(json!({"op":"compile","output":binary}));
        let result = Command::new(&binary).output().unwrap();
        assert_eq!(result.status.code(), Some(status), "{result:?}");
        assert_eq!(result.stdout, stdout.as_bytes());
        assert_eq!(result.stderr, b"built");
        binary
    };
    let success = run(&mut session, "success", 0, "qxyz");
    let limited = Command::new("sh")
        .args(["-c", "ulimit -f 0 && exec \"$@\"", "mizume-test"])
        .arg(success)
        .output()
        .unwrap();
    assert_eq!(limited.status.code(), Some(74), "{limited:?}");
    assert_eq!(limited.stderr, b"built");
    assert!(limited.stdout.is_empty());

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":placeholder,"node":artifact(0)}));
    session.ok(json!({"op":"commit"}));
    run(&mut session, "incomplete", 65, "");

    session.ok(json!({"op":"begin","revision":2}));
    let extra = session.insert(json!({"kind":"byte_view_literal","bytes":[1]}));
    let append =
        session.insert(json!({"kind":"append_artifact","artifact":placeholder,"view":extra}));
    session.ok(json!({"op":"replace","id":read,"node":{"kind":"block",
        "statements":[final_bytes,first_byte,append,print_first,print_last]}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "invalid_artifact_writer"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":2}));
    let offset = session.insert(json!({"kind":"size","value":0}));
    let range_length = session.insert(json!({"kind":"size","value":0}));
    let premature = session.insert(json!({"kind":"byte_buffer","name":"premature","range":{
        "input":placeholder,"offset":offset,"length":range_length}}));
    session.ok(json!({"op":"replace","id":build,"node":{"kind":"block",
        "statements":[premature,bytes,write_fill,repeat,write_tail,last_append,trace,built,last_step]}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "binding_out_of_scope"), "{rejected}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":2}));
    session.ok(json!({"op":"replace","id":placeholder,"node":artifact(length)}));
    let submitted = session.insert(json!({"kind":"submit_artifact","artifact":placeholder}));
    let again = session.insert(json!({"kind":"submit_artifact","artifact":placeholder}));
    session.ok(json!({"op":"replace","id":read,"node":{"kind":"block",
        "statements":[submitted,again,final_bytes,first_byte,print_first,print_last]}}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(json!({"kind":"command_line","entry":entry,"output":output,
        "help":"Usage: materialize OUTPUT\n"}));
    session.insert(
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"Publish only the completed artifact",
        "publish_output_on_success":{"destination":output,"regular_destination":true}}),
    );
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("publish");
    let saved = temp.path().join("product.bin");
    session.ok(json!({"op":"compile","output":binary}));
    let outcome = Command::new(binary).arg(&saved).output().unwrap();
    assert_eq!(outcome.status.code(), Some(0), "{outcome:?}");
    assert_eq!(outcome.stdout, b"qxyz");
    assert_eq!(outcome.stderr, b"built");
    let payload = std::fs::read(saved).unwrap();
    assert_eq!(payload.len(), length);
    let (body, tail) = payload.split_at(length - 3);
    assert!(body.iter().all(|&byte| byte == b'q'));
    assert_eq!(tail, b"xyz");
    session.close();
}
