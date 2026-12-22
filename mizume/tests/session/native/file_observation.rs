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

#[test]
fn an_explicit_read_limit_branch_releases_active_resources_in_order() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    fs::write(
        root.join("lease.c"),
        r#"#include <stdint.h>
#include <unistd.h>
struct lease { char marker; };
static struct lease leases[] = {{'a'}, {'b'}};
struct lease *begin_lease(int32_t index) {
    struct lease *lease = &leases[index];
    (void)write(1, &lease->marker, 1);
    return lease;
}
void end_lease(struct lease *lease) {
    char finished = lease->marker - ('a' - 'A');
    (void)write(1, &finished, 1);
}
"#,
    )
    .unwrap();
    let mut clang = Command::new("clang");
    clang.current_dir(root);
    if cfg!(target_os = "macos") {
        let arch = if cfg!(target_arch = "aarch64") {
            "arm64"
        } else {
            "x86_64"
        };
        clang.args(["-arch", arch]);
    }
    let object = clang
        .args(["-c", "lease.c", "-o", "lease.o"])
        .output()
        .unwrap();
    assert!(object.status.success(), "{object:?}");
    let archive = Command::new("ar")
        .current_dir(root)
        .args(["rcs", "lease.a", "lease.o"])
        .output()
        .unwrap();
    assert!(archive.status.success(), "{archive:?}");
    let archive = root.join("lease.a");
    let digest = super::sha256(&fs::read(&archive).unwrap());
    fs::rename(archive, root.join(format!("{digest}.a"))).unwrap();
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env("MIZUME_NATIVE_ARCHIVES", root.canonicalize().unwrap());
    let mut session = Session::start(&mut process, &["session"], &root.join("lease.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let lease = session.insert(
        json!({"kind":"c_resource","c_tag":"lease","acquire":"begin_lease",
        "release":"end_lease","acquire_params":["i32"],"archive":digest}),
    );
    let input = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let status = session.insert(json!({"kind":"let","name":"status","ty":"i32","value":zero}));
    let status_block = |session: &mut Session, code| {
        let value = session.insert(json!({"kind":"i32","value":code}));
        let set = session.insert(json!({"kind":"set","binding":status,"value":value}));
        session.insert(json!({"kind":"block","statements":[set]}))
    };
    let path = session.insert(json!({"kind":"read","binding":input}));
    let body = empty_block(&mut session);
    let missing = status_block(&mut session, 74);
    let unavailable = status_block(&mut session, 75);
    let mut read = json!({"kind":"with_file_bytes","path":path,"body":body,
        "on_missing":missing,"on_unavailable":unavailable});
    let observation = session.insert(read.clone());
    let mut statements = vec![observation.clone()];
    for index in [1, 0] {
        let argument = session.insert(json!({"kind":"i32","value":index}));
        let body = session.insert(json!({"kind":"block","statements":statements}));
        let unavailable = empty_block(&mut session);
        let scope = session.insert(json!({"kind":"with_c_resource","resource":lease,
            "args":[argument],"body":body,"on_unavailable":unavailable}));
        statements = vec![scope];
    }
    let body = session.insert(json!({"kind":"block","statements":[status,statements[0]]}));
    let result = session.insert(json!({"kind":"read","binding":status}));
    let entry = session.insert(json!({"kind":"function","name":"inspect","params":[input],
        "body":body,"returns":"i32","result":result}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Read at most four bytes","file_read_limits":[{"parameter":input,"max_bytes":4}]}));
    session.ok(json!({"op":"commit"}));
    let legacy = root.join("legacy");
    session.ok(json!({"op":"compile","output":legacy}));

    session.ok(json!({"op":"begin","revision":1}));
    let length = session.insert(json!({"kind":"byte_len","buffer":observation}));
    let assign = session.insert(json!({"kind":"set","binding":status,"value":length}));
    let unreachable_bytes = session.insert(json!({"kind":"block","statements":[assign]}));
    let mut invalid = read.clone();
    invalid["on_limit"] = unreachable_bytes;
    session.ok(json!({"op":"replace","id":observation,"node":invalid}));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "binding_out_of_scope"
    ));
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    read["on_limit"] = status_block(&mut session, 65);
    session.ok(json!({"op":"replace","id":observation,"node":read}));
    session.ok(json!({"op":"commit"}));
    let handled = root.join("handled");
    session.ok(json!({"op":"compile","output":handled}));
    for (file, data) in [("short", b"1234".as_slice()), ("long", b"12345".as_slice())] {
        fs::write(root.join(file), data).unwrap();
    }
    for (executable, path, code, trace) in [
        (&legacy, "long", 65, b"ab".as_slice()),
        (&handled, "long", 65, b"abBA".as_slice()),
        (&handled, "short", 0, b"abBA".as_slice()),
        (&handled, "missing", 74, b"abBA".as_slice()),
        (&handled, ".", 75, b"abBA".as_slice()),
    ] {
        let run = Command::new(executable)
            .current_dir(root)
            .arg(path)
            .output()
            .unwrap();
        assert_eq!(run.status.code(), Some(code), "{run:?}");
        assert_eq!(run.stdout, trace, "{run:?}");
    }
}
