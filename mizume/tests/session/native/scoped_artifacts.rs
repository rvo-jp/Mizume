use super::{
    Command, Session, diagnostic, fs, initialize, json, native_process_guard, sha256, tool,
};

#[test]
fn the_pinned_archive_module_emits_a_portable_member_and_refuses_invalid_names() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let library = include_bytes!("../../../stdlib/archive.spg.json");
    fs::write(temp.path().join("archive.spg.json"), library).unwrap();
    let nodes: serde_json::Value = serde_json::from_str(r#"{
        "1":{"kind":"parameter","name":"name","ty":"byte_view"},
        "2":{"kind":"parameter","name":"destination","ty":"path"},
        "3":{"kind":"let","name":"status","ty":"i32","value":4},
        "4":{"kind":"i32","value":0},
        "5":{"kind":"with_artifact","max_bytes":2048,"build":6,"extent":7,"body":8,"status":9,"on_failure":10},
        "6":{"kind":"block","statements":[11,35]},
        "7":{"kind":"parameter","name":"length","ty":"size"},
        "8":{"kind":"block","statements":[12]},
        "9":{"kind":"parameter","name":"failure","ty":"i32"},
        "10":{"kind":"block","statements":[13]},
        "11":{"kind":"with_artifact","max_bytes":4,"build":14,"extent":15,"body":16,"status":17,"on_failure":18},
        "12":{"kind":"submit_artifact","artifact":5},
        "13":{"kind":"set","binding":3,"value":19},
        "14":{"kind":"block","statements":[20]},
        "15":{"kind":"parameter","name":"length","ty":"size"},
        "16":{"kind":"block","statements":[21]},
        "17":{"kind":"parameter","name":"failure","ty":"i32"},
        "18":{"kind":"block","statements":[22]},
        "19":{"kind":"read","binding":9},
        "20":{"kind":"append_artifact","artifact":11,"view":23},
        "21":{"kind":"if","condition":24,"then_block":25,"else_block":26},
        "22":{"kind":"set","binding":3,"value":27},
        "23":{"kind":"byte_view_literal","bytes":[0,1,255,10]},
        "24":{"kind":"call","function":1000,"args":[28,29,30]},
        "25":{"kind":"block","statements":[]},
        "26":{"kind":"block","statements":[31]},
        "27":{"kind":"read","binding":17},
        "28":{"kind":"artifact_borrow","artifact":5,"writable":true},
        "29":{"kind":"artifact_borrow","artifact":11},
        "30":{"kind":"read","binding":1},
        "31":{"kind":"set","binding":3,"value":32},
        "32":{"kind":"i32","value":65},
        "33":{"kind":"block","statements":[3,5]},
        "34":{"kind":"read","binding":3},
        "35":{"kind":"with_bytes","value":36,"body":37},
        "36":{"kind":"call","function":1001,"args":[]},
        "37":{"kind":"block","statements":[38]},
        "38":{"kind":"append_artifact","artifact":5,"view":39},
        "39":{"kind":"buffer_view","buffer":35},
        "40":{"kind":"function","name":"pack","params":[1],"body":33,"result":34,"returns":"i32"},
        "41":{"kind":"command_line","entry":40,"output":2,"help":"Usage: pack NAME OUTPUT\n"},
        "42":{"kind":"requirement","retained":true,"targets":[40],"statement":"Publish a portable archive",
              "publish_output_on_success":{"destination":2,"regular_destination":true}},
        "43":{"kind":"requirement","retained":true,"targets":[40],"statement":"Preserve the old archive when a name is outside the portable profile",
              "argv":[".local","product.tar"],"exit_code":65,
              "files":{"setup":{"product.tar":"old"},"expect":{"product.tar":"old"}}}
    }"#).unwrap();
    let component = json!({"format":1,"entry":40,"nodes":nodes,
        "dependencies":[{"module":"ustar","source":{"snapshot":"archive.spg.json","sha256":sha256(library)},
        "bindings":{"1000":{"kind":"function","name":"append_regular_member"},
                    "1001":{"kind":"function","name":"end_of_archive"}}}]});
    fs::write(
        temp.path().join("product.component.json"),
        component.to_string(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &temp.path().join("product.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, report) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"pack",
        "edits":[{"op":"assemble_component","component":"product.component.json"}]}),
    );
    assert!(!failed, "{report}");
    session.close();

    let destination = temp.path().join("product.tar");
    let run = |name: &str, exit| {
        let execution = Command::new(temp.path().join("pack"))
            .arg(name)
            .arg(&destination)
            .output()
            .unwrap();
        assert_eq!(execution.status.code(), Some(exit), "{execution:?}");
        fs::read(&destination).unwrap()
    };
    let full_name = "Z".repeat(100);
    let archived = run(&full_name, 0);
    assert_eq!(archived.len(), 2048);
    assert_eq!(&archived[..100], full_name.as_bytes());
    assert_eq!(&archived[124..136], b"00000000004\0");
    assert_eq!(&archived[257..265], b"ustar\x0000");
    let declared =
        u32::from_str_radix(std::str::from_utf8(&archived[148..154]).unwrap(), 8).unwrap();
    let checksum = archived[..148]
        .iter()
        .chain(&archived[156..512])
        .map(|&byte| u32::from(byte))
        .sum::<u32>()
        + 8 * u32::from(b' ');
    assert_eq!(declared, checksum);
    assert_eq!(&archived[512..516], &[0, 1, 255, 10]);
    assert!(archived[516..].iter().all(|&byte| byte == 0));
    for rejected in ["", ".local", "nested/file", &"Z".repeat(101)] {
        assert_eq!(run(rejected, 65), archived);
    }
}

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
    let preliminary = session.insert(json!({"kind":"discard","value":fill}));
    let small_bytes = session.insert(json!({"kind":"byte_view_literal","bytes":[112]}));
    let small_append =
        session.insert(json!({"kind":"append_artifact","artifact":preliminary,"view":small_bytes}));
    let small_build = session.insert(json!({"kind":"block","statements":[small_append]}));
    let small_extent = session.insert(json!({"kind":"parameter","name":"size","ty":"size"}));
    let small_status = session.insert(json!({"kind":"parameter","name":"status","ty":"i32"}));
    let small_submit = session.insert(json!({"kind":"submit_artifact","artifact":preliminary}));
    let small_read = session.insert(json!({"kind":"block","statements":[small_submit]}));
    let small_failure = session.insert(json!({"kind":"block","statements":[]}));
    session.ok(json!({"op":"replace","id":preliminary,"node":{"kind":"with_artifact","max_bytes":1,
        "build":small_build,"extent":small_extent,"body":small_read,"status":small_status,"on_failure":small_failure}}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[exit,preliminary,placeholder]}}));
    let submitted = session.insert(json!({"kind":"submit_artifact","artifact":placeholder}));
    let again = session.insert(json!({"kind":"submit_artifact","artifact":placeholder}));
    session.ok(json!({"op":"replace","id":read,"node":{"kind":"block",
        "statements":[submitted,again,final_bytes,first_byte,print_first,print_last]}}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    session.insert(json!({"kind":"command_line","entry":entry,"output":output,
        "help":"Usage: materialize OUTPUT\n"}));
    let candidate =
        session.insert(json!({"kind":"parameter","name":"candidate","ty":"artifact_view"}));
    let view = session.insert(json!({"kind":"read","binding":candidate}));
    let expected = session.insert(json!({"kind":"size","value":length}));
    let actual = session.insert(json!({"kind":"parameter","name":"actual","ty":"size"}));
    let observed = session.insert(json!({"kind":"read","binding":actual}));
    let matches =
        session.insert(json!({"kind":"binary","op":"size_equal","left":expected,"right":observed}));
    let initial = session.insert(json!({"kind":"bool","value":false}));
    let valid = session.insert(json!({"kind":"let","name":"valid","ty":"bool","value":initial}));
    let decide = session.insert(json!({"kind":"set","binding":valid,"value":matches}));
    let probe = session.insert(json!({"kind":"discard","value":fill}));
    let mut copied = Vec::new();
    for offset in [0, 2] {
        let start = session.insert(json!({"kind":"size","value":offset}));
        let width = session.insert(json!({"kind":"size","value":2}));
        let source = session.insert(json!({"kind":"read","binding":candidate}));
        copied.push(
            session.insert(json!({"kind":"append_artifact_range","artifact":probe,
            "source":source,"offset":start,"length":width})),
        );
    }
    let build_probe = session.insert(json!({"kind":"block","statements":copied}));
    let probe_size = session.insert(json!({"kind":"parameter","name":"size","ty":"size"}));
    let probe_status = session.insert(json!({"kind":"parameter","name":"status","ty":"i32"}));
    let probe_ready = session.insert(json!({"kind":"block","statements":[decide]}));
    let probe_failed = session.insert(json!({"kind":"block","statements":[]}));
    session.ok(
        json!({"op":"replace","id":probe,"node":{"kind":"with_artifact","max_bytes":4,
        "build":build_probe,"extent":probe_size,"body":probe_ready,
        "status":probe_status,"on_failure":probe_failed}}),
    );
    let open_body = session.insert(json!({"kind":"block","statements":[probe]}));
    let opened = session
        .insert(json!({"kind":"with_file_input","artifact":view,"extent":actual,"body":open_body}));
    let verify_body = session.insert(json!({"kind":"block","statements":[valid,opened]}));
    let verdict = session.insert(json!({"kind":"read","binding":valid}));
    let verify = session.insert(
        json!({"kind":"function","name":"verify","params":[candidate],
        "body":verify_body,"result":verdict,"returns":"bool"}),
    );
    session.insert(
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"Publish only the completed artifact",
        "publish_output_on_success":{"destination":output,"regular_destination":true,"verify_candidate":{"function":verify}}}),
    );
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("publish");
    let saved = temp.path().join("product.bin");
    session.ok(json!({"op":"compile","output":binary}));
    let outcome = Command::new(binary).arg(&saved).output().unwrap();
    assert_eq!(outcome.status.code(), Some(0), "{outcome:?}");
    assert_eq!(outcome.stdout, b"qxyz");
    assert_eq!(outcome.stderr, b"built");
    let payload = std::fs::read(&saved).unwrap();
    assert_eq!(payload.len(), length);
    let (body, tail) = payload.split_at(length - 3);
    assert!(body.iter().all(|&byte| byte == b'q'));
    assert_eq!(tail, b"xyz");

    session.ok(json!({"op":"begin","revision":3}));
    session.insert(
        json!({"kind":"module","name":"inspection","functions":[verify],"exports":[verify]}),
    );
    let inspect = session.insert(json!({"kind":"artifact_borrow","artifact":placeholder}));
    let inspected = session.insert(json!({"kind":"call","function":verify,"args":[inspect]}));
    let replacement = session.insert(json!({"kind":"discard","value":fill}));
    let writer = session.insert(json!({"kind":"parameter","name":"output","ty":"artifact_output"}));
    let reader = session.insert(json!({"kind":"parameter","name":"input","ty":"artifact_view"}));
    let prefix = session.insert(json!({"kind":"byte_view_literal","bytes":[114]}));
    let prefix = session.insert(json!({"kind":"append_artifact","artifact":writer,"view":prefix}));
    let suffix = session.insert(json!({"kind":"byte_view_literal","bytes":[33]}));
    let suffix = session.insert(json!({"kind":"append_artifact","artifact":writer,"view":suffix}));
    let copy_offset = session.insert(json!({"kind":"size","value":1}));
    let copy_length = session.insert(json!({"kind":"size","value":length-2}));
    let read_source = session.insert(json!({"kind":"read","binding":reader}));
    let copy = session.insert(json!({"kind":"append_artifact_range","artifact":writer,
        "source":read_source,"offset":copy_offset,"length":copy_length}));
    let append = session.insert(json!({"kind":"block","statements":[prefix,copy,suffix]}));
    let appended = session.insert(json!({"kind":"i32","value":0}));
    let formatter = session.insert(
        json!({"kind":"function","name":"decorate","params":[writer,reader],
        "body":append,"result":appended,"returns":"i32"}),
    );
    let public_sink =
        session.insert(json!({"kind":"parameter","name":"output","ty":"artifact_output"}));
    let public_source =
        session.insert(json!({"kind":"parameter","name":"input","ty":"artifact_view"}));
    let onward_sink =
        session.insert(json!({"kind":"artifact_borrow","artifact":public_sink,"writable":true}));
    let onward_source = session.insert(json!({"kind":"read","binding":public_source}));
    let onward_call = session
        .insert(json!({"kind":"call","function":formatter,"args":[onward_sink,onward_source]}));
    let onward_body = session.insert(json!({"kind":"block","statements":[]}));
    let export = |params| {
        json!({"kind":"function","name":"format","params":params,
        "body":onward_body,"result":onward_call,"returns":"i32"})
    };
    let public_formatter = session.insert(export(vec![public_sink.clone(), public_source.clone()]));
    session.insert(json!({"kind":"module","name":"formatting","functions":[formatter,public_formatter],"exports":[public_formatter]}));
    let source = session.insert(json!({"kind":"artifact_borrow","artifact":placeholder}));
    let sink =
        session.insert(json!({"kind":"artifact_borrow","artifact":replacement,"writable":true}));
    let call =
        session.insert(json!({"kind":"call","function":public_formatter,"args":[sink,source]}));
    let format = session.insert(json!({"kind":"discard","value":call}));
    let assemble = session.insert(json!({"kind":"block","statements":[format]}));
    let written = session.insert(json!({"kind":"parameter","name":"written","ty":"size"}));
    let publish = session.insert(json!({"kind":"submit_artifact","artifact":replacement}));
    let publish = session.insert(json!({"kind":"block","statements":[publish]}));
    let copy_status = session.insert(json!({"kind":"parameter","name":"copy_status","ty":"i32"}));
    let local_status = session.insert(json!({"kind":"read","binding":copy_status}));
    let refuse = session.insert(json!({"kind":"set","binding":exit,"value":local_status}));
    let refuse = session.insert(json!({"kind":"block","statements":[refuse]}));
    session.ok(
        json!({"op":"replace","id":replacement,"node":{"kind":"with_artifact",
        "max_bytes":length,"build":assemble,"extent":written,"body":publish,
        "status":copy_status,"on_failure":refuse}}),
    );
    let ready = session.insert(json!({"kind":"block","statements":[replacement]}));
    let invalid = session.insert(json!({"kind":"i32","value":65}));
    let set = session.insert(json!({"kind":"set","binding":exit,"value":invalid}));
    let denied = session.insert(json!({"kind":"block","statements":[set]}));
    let stage = session
        .insert(json!({"kind":"if","condition":inspected,"then_block":ready,"else_block":denied}));
    session.ok(json!({"op":"replace","id":read,"node":{"kind":"block",
        "statements":[stage,final_bytes,first_byte,print_first,print_last]}}));
    for old in [submitted, again] {
        session.ok(json!({"op":"remove","id":old}));
    }
    session.ok(json!({"op":"commit"}));
    let copy_program = temp.path().join("copy_range");
    session.ok(json!({"op":"compile","output":copy_program}));
    let outcome = Command::new(&copy_program).arg(&saved).output().unwrap();
    assert!(outcome.status.success(), "{outcome:?}");
    let mut expected = payload;
    expected[0] = b'r';
    expected[length - 1] = b'!';
    assert_eq!(std::fs::read(&saved).unwrap(), expected);

    session.ok(json!({"op":"begin","revision":4}));
    let other = session.insert(json!({"kind":"parameter","name":"other","ty":"artifact_output"}));
    let alias =
        session.insert(json!({"kind":"artifact_borrow","artifact":replacement,"writable":true}));
    session.ok(json!({"op":"replace","id":public_formatter,
        "node":export(vec![public_sink.clone(),public_source.clone(),other])}));
    session.ok(
        json!({"op":"replace","id":call,"node":{"kind":"call","function":public_formatter,
        "args":[sink,source,alias]}}),
    );
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "aliased_artifact_outputs"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":4}));
    session.ok(json!({"op":"replace","id":public_formatter,"node":{
        "kind":"function","name":"format","params":[public_sink,public_source],
        "body":onward_body,"result":onward_sink,"returns":"artifact_output"}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "escaping_artifact_output"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":4}));
    session.ok(json!({"op":"replace","id":source,"node":{"kind":"artifact_borrow","artifact":replacement}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "invalid_artifact_reader"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));

    let check = |session: &mut Session, name, code| {
        let program = temp.path().join(name);
        session.ok(json!({"op":"compile","output":program}));
        let outcome = Command::new(program).arg(&saved).output().unwrap();
        assert_eq!(outcome.status.code(), Some(code), "{outcome:?}");
        assert_eq!(std::fs::read(&saved).unwrap(), expected);
    };
    session.ok(json!({"op":"begin","revision":4}));
    session.ok(json!({"op":"replace","id":copy_offset,"node":{"kind":"size","value":3}}));
    session.ok(json!({"op":"commit"}));
    check(&mut session, "outside_source", 65);

    session.ok(json!({"op":"begin","revision":5}));
    session.ok(json!({"op":"replace","id":copy_offset,"node":{"kind":"size","value":1}}));
    let replacement_with_capacity = |capacity| {
        json!({"kind":"with_artifact",
        "max_bytes":capacity,"build":assemble,"extent":written,"body":publish,
        "status":copy_status,"on_failure":refuse})
    };
    session.ok(json!({"op":"replace","id":replacement,"node":replacement_with_capacity(length-1)}));
    session.ok(json!({"op":"commit"}));
    check(&mut session, "outside_destination", 65);

    session.ok(json!({"op":"begin","revision":6}));
    session.ok(json!({"op":"replace","id":replacement,"node":replacement_with_capacity(length)}));
    let budget = |per_read, total| {
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"Limit how much the publication verifier may read", "file_read_limits":[
            {"max_bytes":per_read},{"max_bytes":total,"scope":"per_invocation"}]})
    };
    let limits = session.insert(budget(2, 4));
    session.ok(json!({"op":"commit"}));
    check(&mut session, "exact_read_budgets", 0);

    for (revision, per_read, total, name) in
        [(7, 1, 4, "per_read_limit"), (8, 2, 3, "total_read_limit")]
    {
        session.ok(json!({"op":"begin","revision":revision}));
        session.ok(json!({"op":"set_requirement_retained","id":limits,"retained":false}));
        session.ok(json!({"op":"replace","id":limits,"node":budget(per_read, total)}));
        session.ok(json!({"op":"commit"}));
        check(&mut session, name, 65);
    }
    session.close();
}

#[test]
fn a_sealed_file_result_transfers_ownership_across_modules() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let mut component: serde_json::Value = serde_json::from_str(r#"{
        "format":1,"entry":27,"nodes":{
        "1":{"kind":"parameter","name":"source","ty":"path"},
        "2":{"kind":"read","binding":1},
        "3":{"kind":"i32","value":0},
        "4":{"kind":"parameter","name":"state","ty":"i32"},
        "5":{"kind":"read","binding":4},
        "6":{"kind":"parameter","name":"block","ty":"byte_view"},
        "7":{"kind":"fold_file","path":2,"initial":3,"state":4,"update":5,
            "block":{"binding":6,"width":1024},"max_buffer_bytes":8192,
            "output":{"artifact":10,"max_bytes":12582912,"copy_input":true}},
        "8":{"kind":"discard","value":7},
        "9":{"kind":"block","statements":[38,8,40,42,35]},
        "10":{"kind":"build_artifact","max_bytes":10485760,"build":9},
        "11":{"kind":"block","statements":[36]},
        "12":{"kind":"function","name":"stage_file","params":[1],"body":11,"result":10,"returns":"owned_artifact"},
        "13":{"kind":"parameter","name":"source","ty":"path"},
        "14":{"kind":"read","binding":13},
        "15":{"kind":"call","function":12,"args":[14]},
        "16":{"kind":"block","statements":[]},
        "17":{"kind":"function","name":"produce_file","params":[13],"body":16,"result":15,"returns":"owned_artifact"},
        "18":{"kind":"parameter","name":"source","ty":"path"},
        "19":{"kind":"read","binding":18},
        "20":{"kind":"call","function":17,"args":[19]},
        "21":{"kind":"parameter","name":"size","ty":"size"},
        "22":{"kind":"with_artifact_value","value":20,"extent":21,"body":24},
        "23":{"kind":"submit_artifact","artifact":22},
        "24":{"kind":"block","statements":[23]},
        "25":{"kind":"block","statements":[22]},
        "26":{"kind":"i32","value":0},
        "27":{"kind":"function","name":"publish_file","params":[18],"body":25,"result":26,"returns":"i32"},
        "28":{"kind":"parameter","name":"destination","ty":"path"},
        "29":{"kind":"command_line","entry":27,"output":28,"help":"Usage: publish-file SOURCE OUTPUT"},
        "30":{"kind":"module","name":"staging","functions":[12],"exports":[12]},
        "31":{"kind":"module","name":"forwarding","functions":[17],"exports":[17]},
        "32":{"kind":"requirement","statement":"The producer owns the staging limit and the entry owns publication",
            "targets":[27],"retained":true,"file_read_limits":[{"parameter":18,"max_bytes":12582912}],
            "publish_output_on_success":{"destination":28,"protect_inputs":[18],"regular_destination":true}},
        "33":{"kind":"requirement","statement":"Publish the input and the preserved outer value","targets":[27],"retained":true,"exit_code":0,
            "argv":["source","output"],"files":{"setup":{"source":"a test"},"expect":{"output":"a test7"}}},
        "34":{"kind":"i32","value":0},
        "35":{"kind":"append_artifact","artifact":10,"view":43},
        "36":{"kind":"array","name":"outer","ty":"i32","elements":[37],"repeat":32},
        "37":{"kind":"i32","value":7},
        "38":{"kind":"array","name":"scratch","ty":"i32","elements":[39],"repeat":64},
        "39":{"kind":"i32","value":9},
        "40":{"kind":"byte_buffer","name":"trailer"},
        "41":{"kind":"load_element","array":36,"index":34},
        "42":{"kind":"append_i32","buffer":40,"value":41},
        "43":{"kind":"buffer_view","buffer":40}
    }}"#).unwrap();
    fs::write(
        root.join("artifact.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"publish-file",
        "edits":[{"op":"assemble_component","component":"artifact.component.json"}]}),
    );
    assert!(!failed, "{result}");

    let mut bytes: Vec<_> = (0..256_u16)
        .map(|n| n as u8)
        .collect::<Vec<_>>()
        .repeat(36_000);
    let run = |data: &[u8]| {
        fs::write(root.join("source"), data).unwrap();
        Command::new(root.join("publish-file"))
            .current_dir(root)
            .args(["source", "output"])
            .output()
            .unwrap()
    };
    let success = run(&bytes);
    assert!(success.status.success(), "{success:?}");
    let mut prior = bytes.clone();
    prior.push(b'7');
    assert_eq!(fs::read(root.join("output")).unwrap(), prior);
    // The fold fits exactly. The final direct append makes sealing fail.
    bytes.resize(10 << 20, 0);
    let overflow = run(&bytes);
    assert_eq!(overflow.status.code(), Some(65), "{overflow:?}");
    assert_eq!(fs::read(root.join("output")).unwrap(), prior);
    session.close();

    let mut budget = component.clone();
    for id in ["36", "38"] {
        budget["nodes"][id]["inline"] = json!(true);
        budget["nodes"][id]["repeat"] = json!(600);
    }
    fs::write(
        root.join("budget.component.json"),
        serde_json::to_vec(&budget).unwrap(),
    )
    .unwrap();
    component["nodes"]["22"] = json!({"kind":"discard","value":20});
    for id in ["21", "23", "24"] {
        component["nodes"].as_object_mut().unwrap().remove(id);
    }
    fs::write(
        root.join("discard.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut invalid = Session::open_as("mcp", &root.join("invalid.spg.json"));
    initialize(&mut invalid, "2025-11-25");
    let (failed, rejected) = tool(
        &mut invalid,
        "apply",
        json!({"revision":0,
        "edits":[{"op":"assemble_component","component":"discard.component.json"}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "unbound_owned_artifact"),
        "{rejected}"
    );
    let (failed, rejected) = tool(
        &mut invalid,
        "apply",
        json!({"revision":0,
        "edits":[{"op":"assemble_component","component":"budget.component.json"}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "inline_array_limit"),
        "{rejected}"
    );
    invalid.close();
}

#[test]
fn a_failed_artifact_build_is_a_recoverable_outcome() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let graph: serde_json::Value = serde_json::from_str(r#"{
        "format":1,"entry":46,"nodes":{
        "1":{"kind":"sum_type","name":"FileResult","variants":[2,3]},
        "2":{"kind":"sum_variant","name":"sealed","payload":"owned_artifact"},
        "3":{"kind":"sum_variant","name":"failed","payload":"i32"},
        "4":{"kind":"parameter","name":"enough_space","ty":"bool"},
        "5":{"kind":"read","binding":4},
        "6":{"kind":"byte_view_literal","bytes":[112,255,0]},
        "7":{"kind":"append_artifact","artifact":9,"view":6},
        "8":{"kind":"block","statements":[7]},
        "9":{"kind":"build_artifact","max_bytes":3,"build":8,"outcome":1,"finish_status":94},
        "10":{"kind":"byte_view_literal","bytes":[112,255,0]},
        "11":{"kind":"append_artifact","artifact":13,"view":10},
        "12":{"kind":"block","statements":[11,86]},
        "13":{"kind":"build_artifact","max_bytes":2,"build":12,"outcome":1,"finish_status":87},
        "14":{"kind":"if_value","condition":5,"when_true":9,"when_false":13,"returns":{"sum":1}},
        "15":{"kind":"function","name":"try_stage","params":[4],"body":16,"result":14,"returns":{"sum":1}},
        "16":{"kind":"block","statements":[]},
        "17":{"kind":"parameter","name":"closed","ty":"artifact_view"},
        "18":{"kind":"read","binding":17},
        "19":{"kind":"parameter","name":"extent","ty":"size"},
        "20":{"kind":"size","value":0},
        "21":{"kind":"size","value":1},
        "22":{"kind":"byte_buffer","name":"first","range":{"input":23,"offset":20,"length":21}},
        "23":{"kind":"with_file_input","artifact":18,"extent":19,"body":24},
        "24":{"kind":"block","statements":[22,25]},
        "25":{"kind":"set","binding":26,"value":29},
        "26":{"kind":"let","name":"tag","ty":"i32","value":27},
        "27":{"kind":"i32","value":0},
        "28":{"kind":"i32","value":0},
        "29":{"kind":"byte_at","buffer":22,"index":28},
        "30":{"kind":"function","name":"first_byte","params":[17],"body":31,"result":32,"returns":"i32"},
        "31":{"kind":"block","statements":[26,23]},
        "32":{"kind":"read","binding":26},
        "33":{"kind":"parameter","name":"enough_space","ty":"bool"},
        "34":{"kind":"read","binding":33},
        "35":{"kind":"call","function":15,"args":[34]},
        "36":{"kind":"parameter","name":"file","ty":"artifact_view"},
        "37":{"kind":"read","binding":36},
        "38":{"kind":"call","function":30,"args":[37]},
        "39":{"kind":"parameter","name":"error","ty":"i32"},
        "40":{"kind":"read","binding":39},
        "41":{"kind":"match_sum","sum":1,"value":35,"returns":"i32","arms":[
            {"variant":2,"binding":36,"result":38},{"variant":3,"binding":39,"result":40}]},
        "42":{"kind":"byte_buffer","name":"receipt"},
        "43":{"kind":"append_i32","buffer":42,"value":41},
        "44":{"kind":"write_stream","buffer":42,"stream":"stdout"},
        "45":{"kind":"i32","value":0},
        "46":{"kind":"function","name":"show_result","params":[33],"body":47,"result":45,"returns":"i32"},
        "47":{"kind":"block","statements":[42,43,50,53,66,68,44]},
        "48":{"kind":"requirement","statement":"Observe the sealed payload","targets":[46],"retained":true,
            "inputs":[true],"exit_code":0,"streams":{"stdout":"112|112","stderr":"FF"}},
        "49":{"kind":"requirement","statement":"Continue after the stage exceeds its capacity","targets":[46],"retained":true,
            "inputs":[false],"exit_code":0,"streams":{"stdout":"65|65","stderr":""}},
        "50":{"kind":"let","name":"scoped_observation","ty":"i32","value":51},
        "51":{"kind":"i32","value":0},
        "52":{"kind":"call","function":15,"args":[54]},
        "53":{"kind":"with_artifact_value","value":52,"extent":55,"body":56,
            "failure":{"status":61,"body":62}},
        "54":{"kind":"read","binding":33},
        "55":{"kind":"parameter","name":"extent","ty":"size"},
        "56":{"kind":"block","statements":[57]},
        "57":{"kind":"set","binding":50,"value":58},
        "58":{"kind":"call","function":30,"args":[59]},
        "59":{"kind":"artifact_borrow","artifact":53},
        "61":{"kind":"parameter","name":"status","ty":"i32"},
        "62":{"kind":"block","statements":[63]},
        "63":{"kind":"set","binding":50,"value":64},
        "64":{"kind":"read","binding":61},
        "66":{"kind":"append_text","buffer":42,"text":"|"},
        "67":{"kind":"read","binding":50},
        "68":{"kind":"append_i32","buffer":42,"value":67},
        "70":{"kind":"parameter","name":"enough_space","ty":"bool"},
        "71":{"kind":"read","binding":70},
        "72":{"kind":"call","function":46,"args":[71]},
        "73":{"kind":"block","statements":[83]},
        "74":{"kind":"function","name":"forward_result","params":[70],"body":73,"result":72,"returns":"i32"},
        "75":{"kind":"size","value":0},
        "76":{"kind":"size","value":64},
        "77":{"kind":"parameter","name":"attempt","ty":"size"},
        "78":{"kind":"read","binding":70},
        "79":{"kind":"call","function":15,"args":[78]},
        "80":{"kind":"i32","value":0},
        "81":{"kind":"match_sum","sum":1,"value":79,"returns":"i32","arms":[
            {"variant":2,"alternatives":[3],"result":80}]},
        "82":{"kind":"discard","value":81},
        "83":{"kind":"for_range","index":77,"start":75,"end":76,"body":84},
        "84":{"kind":"block","statements":[82]},
        "85":{"kind":"i32","value":92},
        "86":{"kind":"let","name":"completion","ty":"i32","value":85},
        "87":{"kind":"read","binding":86},
        "88":{"kind":"byte_buffer","name":"completion_trace"},
        "89":{"kind":"append_text","buffer":88,"text":"F"},
        "90":{"kind":"write_stream","buffer":88,"stream":"stderr"},
        "91":{"kind":"block","statements":[88,89,90]},
        "92":{"kind":"i32","value":0},
        "93":{"kind":"function","name":"approve_completion","params":[],"body":91,"result":92,"returns":"i32"},
        "94":{"kind":"call","function":93,"args":[]}
    }}"#).unwrap();
    fs::write(
        root.join("outcome.component.json"),
        serde_json::to_vec(&graph).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"show-result",
        "edits":[{"op":"assemble_component","component":"outcome.component.json","symbols":[1,2,3,13,48,49,74]}]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(result["verified_requirements"].as_array().unwrap().len(), 2);
    let ids = &result["refactorings"][0]["assembled_component"]["symbols"];
    let failed_variant = ids["3"].clone();
    let changed = json!({"kind":"sum_variant","name":"failed","payload":"size"});
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,
        "edits":[{"op":"replace","id":failed_variant,"node":changed}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "invalid_artifact_outcome"),
        "{rejected}"
    );
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":1,
        "edits":[{"op":"replace","id":ids["1"],"node":{"kind":"sum_type","name":"FileResult",
            "variants":[999999,ids["2"]]}}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "missing_child"),
        "{rejected}"
    );

    let saved: serde_json::Value =
        serde_json::from_slice(&fs::read(root.join("project.spg.json")).unwrap()).unwrap();
    let mut enough_storage = saved["nodes"][ids["13"].as_u64().unwrap().to_string()].clone();
    enough_storage["max_bytes"] = json!(3);
    let (failed, prepared) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"set_requirement_retained","id":ids["48"],"retained":false},
            {"op":"set_requirement_retained","id":ids["49"],"retained":false},
            {"op":"remove","id":ids["48"]},{"op":"remove","id":ids["49"]},
        {"op":"replace","id":ids["13"],"node":enough_storage}
        ]}),
    );
    assert!(!failed, "{prepared}");
    let (failed, original) = tool(&mut session, "build", json!({"output":"original-result"}));
    assert!(!failed, "{original}");
    let refused = Command::new(root.join("original-result"))
        .arg("false")
        .output()
        .unwrap();
    assert!(refused.status.success(), "{refused:?}");
    assert_eq!(refused.stdout, b"92|92");
    let unavailable = Command::new(root.join("original-result"))
        .env("TMPDIR", root.join("missing"))
        .arg("true")
        .output()
        .unwrap();
    assert!(unavailable.status.success(), "{unavailable:?}");
    assert_eq!(unavailable.stdout, b"74|74");
    assert!(unavailable.stderr.is_empty(), "{unavailable:?}");
    let (failed, changed) = tool(
        &mut session,
        "apply",
        json!({"revision":2,
        "edits":[{"op":"set_entry","entry":ids["74"]}]}),
    );
    assert!(!failed, "{changed}");
    let (failed, built) = tool(&mut session, "build", json!({"output":"forward-result"}));
    assert!(!failed, "{built}");
    // A grouped match without a binding must still release every successful artifact.
    let forwarded = Command::new("sh")
        .args(["-c", "ulimit -n 24 && exec \"$@\"", "mizume-test"])
        .arg(root.join("forward-result"))
        .arg("true")
        .output()
        .unwrap();
    assert!(forwarded.status.success(), "{forwarded:?}");
    assert_eq!(forwarded.stdout, b"112|112");
    assert_eq!(forwarded.stderr, [b'F'; 66]);
    session.close();
}
