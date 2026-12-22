use super::{Session, diagnostic, empty_block, entry, fs, native_process_guard};
use serde_json::json;
use std::process::Command;

#[test]
fn owned_byte_scopes_supply_runtime_without_a_local_builder() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("scope.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let body = empty_block(&mut session);
    let result = session.insert(json!({"kind":"hole","ty":"owned_bytes"}));
    let forward = session.insert(json!({"kind":"function","name":"forward","params":[],
        "body":body,"result":result,"returns":"owned_bytes"}));
    session.ok(
        json!({"op":"replace","id":result,"node":{"kind":"call","function":forward,"args":[]}}),
    );

    let call = session.insert(json!({"kind":"call","function":forward,"args":[]}));
    let scope = empty_block(&mut session);
    let owned = session.insert(json!({"kind":"with_bytes","value":call,"body":scope}));
    let never = session.insert(json!({"kind":"bool","value":false}));
    let inactive = session.insert(json!({"kind":"block","statements":[owned]}));
    let active = empty_block(&mut session);
    let branch = session.insert(json!({"kind":"if","condition":never,
        "then_block":inactive,"else_block":active}));
    let body = session.insert(json!({"kind":"block","statements":[branch]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    entry(&mut session, body, result);
    session.ok(json!({"op":"commit"}));
    let program = temp.path().join("skip");
    session.ok(json!({"op":"compile","output":program}));
    assert!(Command::new(&program).status().unwrap().success());
}

#[test]
fn generated_bytes_cross_modules_as_a_scoped_read_only_value() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let graph = temp.path().join("frame.spg.json");
    let mut session = Session::open(&graph);
    session.ok(json!({"op":"begin","revision":0}));

    let data = session.insert(json!({"kind":"parameter","name":"data","ty":"byte_view"}));
    let contents = session.insert(json!({"kind":"read","binding":data}));
    let builder = session.insert(json!({"kind":"byte_buffer","name":"frame"}));
    let prefix = session.insert(json!({"kind":"append_text","buffer":builder,"text":"id:"}));
    let append = session.insert(json!({"kind":"append_view","buffer":builder,"view":contents}));
    let seal = session.insert(json!({"kind":"seal_bytes","buffer":builder}));
    let build = session.insert(json!({"kind":"block","statements":[builder,prefix,append]}));
    let produce = session.insert(json!({"kind":"function","name":"produce","params":[data],
        "body":build,"result":seal,"returns":"owned_bytes"}));
    let message = session.insert(json!({"kind":"parameter","name":"message","ty":"byte_view"}));
    let argument = session.insert(json!({"kind":"read","binding":message}));
    let forwarding = session.insert(json!({"kind":"call","function":produce,"args":[argument]}));
    let no_statements = empty_block(&mut session);
    let render = session.insert(json!({"kind":"function","name":"render","params":[message],
        "body":no_statements,"result":forwarding,"returns":"owned_bytes"}));
    session.insert(json!({"kind":"module","name":"formatting",
        "functions":[produce,render],"exports":[render]}));

    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"byte_view"}));
    let candidate_view = session.insert(json!({"kind":"read","binding":candidate}));
    let start = session.insert(json!({"kind":"size","value":0}));
    let end = session.insert(json!({"kind":"size","value":3}));
    let header =
        session.insert(json!({"kind":"view_slice","view":candidate_view,"start":start,"end":end}));
    let expected = session.insert(json!({"kind":"byte_view_literal","bytes":b"id:"}));
    let matches = session.insert(json!({"kind":"view_equal","left":header,"right":expected}));
    let inspect_body = empty_block(&mut session);
    let inspect = session.insert(
        json!({"kind":"function","name":"valid_header","params":[candidate],
        "body":inspect_body,"result":matches,"returns":"bool"}),
    );
    session.insert(
        json!({"kind":"module","name":"inspection","functions":[inspect],"exports":[inspect]}),
    );

    let label = session.insert(json!({"kind":"parameter","name":"label","ty":"byte_view"}));
    let target = session.insert(json!({"kind":"parameter","name":"target","ty":"path"}));
    let input = session.insert(json!({"kind":"read","binding":label}));
    let generated = session.insert(json!({"kind":"call","function":render,"args":[input]}));
    let frame_body = empty_block(&mut session);
    let frame = session.insert(json!({"kind":"with_bytes","value":generated,"body":frame_body}));
    let view = session.insert(json!({"kind":"buffer_view","buffer":frame}));
    let approved = session.insert(json!({"kind":"call","function":inspect,"args":[view]}));
    let path = session.insert(json!({"kind":"read","binding":target}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":frame,"path":path}));
    let on_approval = session.insert(json!({"kind":"block","statements":[save]}));
    let on_rejection = empty_block(&mut session);
    let publish = session.insert(json!({"kind":"if","condition":approved,
        "then_block":on_approval,"else_block":on_rejection}));
    session.ok(json!({"op":"replace","id":frame_body,
        "node":{"kind":"block","statements":[publish]}}));
    let body = session.insert(json!({"kind":"block","statements":[frame]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"entry","params":[label,target],
        "body":body,"result":success,"returns":"i32"}),
    );
    session.insert(
        json!({"kind":"command_line","entry":entry,"positionals":[label,target],
        "help":"frame LABEL TARGET\n"}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.insert(
        json!({"kind":"requirement","targets":[entry],"statement":"Publish a complete frame",
        "publish_output_on_success":target}),
    );
    session.ok(json!({"op":"commit"}));

    let program = temp.path().join("frame");
    session.ok(json!({"op":"compile","output":program}));
    let output = temp.path().join("result");
    for label in ["", "beta", "日本語"] {
        let run = Command::new(&program)
            .arg(label)
            .arg(&output)
            .output()
            .unwrap();
        assert!(run.status.success(), "{run:?}");
        assert_eq!(fs::read(&output).unwrap(), format!("id:{label}").as_bytes());
    }

    session.ok(json!({"op":"begin","revision":1}));
    let update = session.insert(json!({"kind":"append_text","buffer":frame,"text":"changed"}));
    let writable = session.insert(json!({"kind":"buffer_view","buffer":frame,"writable":true}));
    let length = session.insert(json!({"kind":"view_len","view":writable}));
    let discard = session.insert(json!({"kind":"discard","value":length}));
    session.ok(json!({"op":"replace","id":frame_body,
        "node":{"kind":"block","statements":[update,discard,publish]}}));
    let error = session.ask(json!({"op":"commit"}));
    for rejected in [update, writable] {
        assert!(
            error["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|record| {
                    record["node"] == rejected && record["code"] == "immutable_bytes"
                }),
            "{error}"
        );
    }
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    let outside_path = session.insert(json!({"kind":"read","binding":target}));
    let outside = session.insert(json!({"kind":"save_bytes","buffer":frame,"path":outside_path}));
    session
        .ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[frame,outside]}}));
    let error = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&error, "binding_out_of_scope"), "{error}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    let input = session.insert(json!({"kind":"read","binding":label}));
    let extra = session.insert(json!({"kind":"call","function":render,"args":[input]}));
    let discard = session.insert(json!({"kind":"discard","value":extra}));
    session
        .ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[frame,discard]}}));
    let error = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&error, "unbound_owned_bytes"), "{error}");
    session.close();
}
