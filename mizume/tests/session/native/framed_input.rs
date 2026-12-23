use super::{Command, Session, diagnostic, fs, json, native_process_guard};
use std::{io::Write, path::Path, process::Stdio};

#[test]
fn file_folds_find_mixed_frame_boundaries_and_discard_invalid_output() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("framed.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let field =
        session.insert(json!({"kind":"record_field","name":"number","ty":"i32","default":0}));
    let offset_field =
        session.insert(json!({"kind":"record_field","name":"offset","ty":"i32","default":0}));
    let record = session
        .insert(json!({"kind":"record_type","name":"measurement","fields":[field,offset_field]}));
    let definition = |version, width, offset| {
        json!({"kind":"binary_record_layout","name":format!("v{version}"),
        "record":record,"width":width,"stamp":[77,90,76,version],
        "fields":[{"field":field,"offset":offset,"endian":"little"}]})
    };
    let old = session.insert(definition(1, 8, 4));
    let check = session.insert(json!({"kind":"record_field","name":"check","ty":"i64"}));
    let rest = session.insert(json!({"kind":"record_field","name":"rest","ty":"i64"}));
    let view = session.insert(json!({"kind":"record_type","name":"derived","fields":[check,rest]}));
    let projection = session.insert(json!({"kind":"record_projection","name":"measurements",
        "source":record,"view":view,"axes":[field,offset_field],"rows":[
            {"field":check,"factors":[1,0],"offset":0},{"field":rest,"factors":[0,1],"offset":0}]}));
    let mut second_layout = definition(2, 20, 8);
    second_layout["observations"] =
        json!([{"projection":projection,"field":check,"offset":12,"endian":"little"}]);
    let new = session.insert(second_layout);
    let stamp_only = session.insert(
        json!({"kind":"binary_record_layout","name":"v3","record":record,
        "width":4,"stamp":[77,90,76,3],"fields":[]}),
    );
    let mut with_offset = definition(4, 12, 8);
    with_offset["fields"].as_array_mut().unwrap().push(json!({
        "field":offset_field,"offset":4,"endian":"little"}));
    let offset_layout = session.insert(with_offset);
    let layout = session.insert(json!({"kind":"binary_layout_family","name":"frames",
        "members":[{"layout":old},{"layout":new},{"layout":stamp_only},{"layout":offset_layout}]}));
    let decoded =
        session.insert(json!({"kind":"sum_variant","name":"decoded","payload":{"record":record}}));
    let invalid = session.insert(json!({"kind":"sum_variant","name":"invalid"}));
    let outcome = session
        .insert(json!({"kind":"sum_type","name":"frame_outcome","variants":[decoded,invalid]}));

    let input = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let output_parameter = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let input_path = session.insert(json!({"kind":"read","binding":input}));
    let output_path = session.insert(json!({"kind":"read","binding":output_parameter}));
    let init = session.insert(json!({"kind":"i32","value":0}));
    let state = session.insert(json!({"kind":"parameter","name":"total","ty":"i32"}));
    let frame = session.insert(json!({"kind":"parameter","name":"frame","ty":"byte_view"}));
    let frame_view = session.insert(json!({"kind":"read","binding":frame}));
    let offset = session.insert(json!({"kind":"size","value":0}));
    let read = session.insert(
        json!({"kind":"read_binary_record","layout":layout,"source":frame_view,"offset":offset,
        "outcome":{"sum":outcome,"decoded":decoded,"invalid":invalid}}),
    );
    let current =
        session.insert(json!({"kind":"parameter","name":"current","ty":{"record":record}}));
    let current_value = session.insert(json!({"kind":"read","binding":current}));
    let measure = session.insert(json!({"kind":"record_get","field":field,"value":current_value}));
    let previous = session.insert(json!({"kind":"read","binding":state}));
    let added = session.insert(json!({"kind":"binary","op":"add","left":previous,"right":measure}));
    let fallback = session.insert(json!({"kind":"i32","value":-1}));
    let next = session.insert(json!({"kind":"match_sum","sum":outcome,"value":read,"returns":"i32",
        "arms":[{"variant":decoded,"binding":current,"result":added},{"variant":invalid,"result":fallback}]}));

    let accept = session.insert(json!({"kind":"bool","value":true}));
    let copy_fold = |block| {
        json!({"kind":"fold_file","path":input_path,"initial":init,"state":state,"update":next,
        "block":block,"max_buffer_bytes":3,"stdin_max_bytes":256,
        "output":{"path":output_path,"max_bytes":256,"copy_input":true,"accept":accept}})
    };
    let fold = session.insert(copy_fold(json!({"binding":frame,"layout":layout})));
    let report = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let append = session.insert(json!({"kind":"append_i32","buffer":report,"value":fold}));
    let show = session.insert(json!({"kind":"write_stream","buffer":report,"stream":"stdout"}));
    let body = session.insert(json!({"kind":"block","statements":[report,append,show]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"copy_framed","params":[input,output_parameter],
        "body":body,"result":success,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let binary = temp.path().join("copy_framed");
    session.ok(json!({"op":"compile","output":binary}));

    let a = [77, 90, 76, 1, 7, 0, 0, 0];
    let b = [
        77, 90, 76, 2, 1, 2, 3, 4, 9, 0, 0, 0, 9, 0, 0, 0, 0, 0, 0, 0,
    ];
    let mixed = [&a[..], &[77, 90, 76, 3], &b[..], &a[..]].concat();
    let input = temp.path().join("input");
    let output = temp.path().join("output");
    let check_file = |program: &Path, bytes: &[u8], successful: Option<(&str, &[u8])>| {
        let (status, summary, contents) = successful
            .map_or((65, "", &b"approved"[..]), |(summary, contents)| {
                (0, summary, contents)
            });
        fs::write(&input, bytes).unwrap();
        fs::write(&output, b"approved").unwrap();
        let run = Command::new(program)
            .arg(&input)
            .arg(&output)
            .output()
            .unwrap();
        assert_eq!(run.status.code(), Some(status), "{run:?}");
        assert_eq!(run.stdout, summary.as_bytes());
        assert_eq!(fs::read(&output).unwrap(), contents);
    };
    for (bytes, result) in [
        (&[][..], Some("0")),
        (&mixed[..], Some("23")),
        (&mixed[..9], None),
        (&mixed[..11], None),
        (&mixed[..13], None),
        (&mixed[..17], None),
        (&[77, 90, 76, 5, 0, 0, 0, 0][..], None),
    ] {
        check_file(&binary, bytes, result.map(|summary| (summary, bytes)));
    }

    session.ok(json!({"op":"begin","revision":1}));
    let conflict = copy_fold(json!({"binding":frame,"layout":layout,"width":8}));
    session.ok(json!({"op":"replace","id":fold,"node":conflict}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "invalid_block_input"), "{rejected}");
    session.ok(json!({"op":"rollback"}));
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":old,"node":definition(1,8_388_609,4)}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "invalid_block_width"), "{rejected}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    let mut read_fold = copy_fold(json!({"binding":frame,"layout":layout}));
    read_fold.as_object_mut().unwrap().remove("output");
    read_fold["max_buffer_bytes"] = json!(128);
    session.ok(json!({"op":"replace","id":fold,"node":read_fold}));
    session.ok(json!({"op":"remove","id":output_path}));
    session.ok(json!({"op":"remove","id":accept}));
    session.ok(json!({"op":"commit"}));
    let scan = temp.path().join("scan_framed");
    session.ok(json!({"op":"compile","output":scan}));
    fs::write(&input, &mixed).unwrap();
    let run = Command::new(&scan)
        .arg(&input)
        .arg(&output)
        .output()
        .unwrap();
    assert!(run.status.success(), "{run:?}");
    assert_eq!(run.stdout, b"23");
    for (bytes, accepted) in [(&mixed[..], true), (&mixed[..17], false)] {
        let mut child = Command::new(&scan)
            .arg("-")
            .arg(&output)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(bytes).unwrap();
        let run = child.wait_with_output().unwrap();
        assert_eq!(
            run.status.code(),
            Some(if accepted { 0 } else { 65 }),
            "{run:?}"
        );
        assert_eq!(run.stdout, if accepted { &b"23"[..] } else { &[] });
    }
    assert_eq!(fs::read(&output).unwrap(), b"approved");

    session.ok(json!({"op":"begin","revision":2}));
    let mut typed = copy_fold(json!({"binding":frame,"layout":layout,"decode":true}));
    typed["update"] = added.clone();
    session.ok(json!({"op":"replace","id":frame,"node":{"kind":"parameter","name":"frame","ty":{"record":record}}}));
    session.ok(json!({"op":"replace","id":current_value,"node":{"kind":"read","binding":frame}}));
    for id in [
        next, read, frame_view, offset, current, fallback, outcome, decoded, invalid,
    ] {
        session.ok(json!({"op":"remove","id":id}));
    }
    // The preceding revision discarded these output expressions.
    let to = session.insert(json!({"kind":"read","binding":output_parameter}));
    let guard = session.insert(json!({"kind":"bool","value":true}));
    typed["output"]["path"] = to;
    typed["output"]["accept"] = guard;
    session.ok(json!({"op":"replace","id":fold,"node":typed}));
    session.ok(json!({"op":"commit"}));
    let scan = temp.path().join("decode_framed");
    session.ok(json!({"op":"compile","output":scan}));
    let mut corrupt = mixed.clone();
    corrupt[24] = 10;
    for (bytes, valid) in [(&mixed[..], true), (&corrupt[..], false)] {
        check_file(&scan, bytes, valid.then_some(("23", bytes)));
    }

    session.ok(json!({"op":"begin","revision":3}));
    session.ok(json!({"op":"replace","id":frame,"node":{"kind":"parameter","name":"frame","ty":"byte_view"}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "invalid_fold_binding"), "{rejected}");
    session.ok(json!({"op":"rollback"}));
    let output_plan = typed["output"].as_object_mut().unwrap();
    output_plan.remove("copy_input");
    output_plan.insert("encode_layout".to_owned(), new.clone());
    output_plan.insert("max_bytes".to_owned(), json!(80));
    for (key, value, code) in [
        ("copy_input", json!(true), "invalid_block_copy"),
        (
            "encode_layout",
            json!(layout),
            "binary_physical_layout_required",
        ),
    ] {
        session.ok(json!({"op":"begin","revision":3}));
        let mut invalid = typed.clone();
        invalid["output"][key] = value;
        session.ok(json!({"op":"replace","id":fold,"node":invalid}));
        let rejected = session.ask(json!({"op":"commit"}));
        assert!(diagnostic(&rejected, code), "{rejected}");
        session.ok(json!({"op":"rollback"}));
    }
    session.ok(json!({"op":"begin","revision":3}));
    session.ok(json!({"op":"replace","id":fold,"node":typed}));
    session.ok(json!({"op":"commit"}));
    let transcode = temp.path().join("convert_framed");
    session.ok(json!({"op":"compile","output":transcode}));
    let mut expected = Vec::new();
    for measurement in [7, 0, 9, 7] {
        let mut frame = [0; 20];
        frame[..4].copy_from_slice(b"MZL\x02");
        frame[8] = measurement;
        frame[12] = measurement;
        expected.extend_from_slice(&frame);
    }
    let over_budget = [&mixed[..], &a[..]].concat();
    for (bytes, valid) in [
        (&mixed[..], true),
        (&corrupt[..], false),
        (&over_budget[..], false),
    ] {
        check_file(&transcode, bytes, valid.then_some(("23", &expected[..])));
    }

    let unrepresentable = [&a[..], &[77, 90, 76, 4, 1, 0, 0, 0, 8, 0, 0, 0]].concat();
    check_file(&scan, &unrepresentable, Some(("15", &unrepresentable)));
    check_file(&transcode, &unrepresentable, None);
    session.ok(json!({"op":"begin","revision":4}));
    let initial_status = session.insert(json!({"kind":"i32","value":0}));
    let status = session.insert(json!({"kind":"let","name":"status","ty":"i32",
        "value":initial_status}));
    typed["status"] = status.clone();
    session.ok(json!({"op":"replace","id":fold,"node":typed}));
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[status,report,append,show]}}));
    session.ok(json!({"op":"replace","id":success,"node":{"kind":"read","binding":status}}));
    session.ok(json!({"op":"commit"}));
    let with_status = temp.path().join("convert_with_status");
    session.ok(json!({"op":"compile","output":with_status}));
    let run = Command::new(&with_status)
        .arg(&input)
        .arg(&output)
        .output()
        .unwrap();
    assert_eq!(run.status.code(), Some(65), "{run:?}");
    assert_eq!(run.stdout, b"0");
    assert_eq!(fs::read(&output).unwrap(), b"approved");

    session.ok(json!({"op":"begin","revision":5}));
    let extent = session.insert(json!({"kind":"parameter","name":"extent","ty":"size"}));
    let scan_body = session.insert(json!({"kind":"block","statements":[report,append,show]}));
    let opened = session.insert(json!({"kind":"with_file_input","path":input_path,
        "extent":extent,"body":scan_body}));
    let prefix = b"package prefix\n";
    let offset = session.insert(json!({"kind":"size","value":prefix.len()}));
    let length = session.insert(json!({"kind":"size","value":mixed.len()}));
    typed.as_object_mut().unwrap().remove("path");
    typed.as_object_mut().unwrap().remove("stdin_max_bytes");
    typed["range"] = json!({"input":opened,"offset":offset,"length":length});
    session.ok(json!({"op":"replace","id":fold,"node":typed}));
    session
        .ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[status,opened]}}));
    session.ok(json!({"op":"commit"}));
    let packed = temp.path().join("convert_inside_package");
    session.ok(json!({"op":"compile","output":packed}));
    for contents in [
        mixed.as_slice(),
        corrupt.as_slice(),
        &mixed[..mixed.len() - 5],
    ] {
        let valid = contents == mixed;
        let suffix = if contents.len() == mixed.len() {
            b"trailer".as_slice()
        } else {
            &[]
        };
        fs::write(&input, [prefix.as_slice(), contents, suffix].concat()).unwrap();
        fs::write(&output, b"approved").unwrap();
        let run = Command::new(&packed)
            .arg(&input)
            .arg(&output)
            .output()
            .unwrap();
        assert_eq!(
            run.status.code(),
            Some(if valid { 0 } else { 65 }),
            "{run:?}"
        );
        assert_eq!(
            run.stdout,
            if valid {
                b"23".as_slice()
            } else {
                b"0".as_slice()
            }
        );
        assert_eq!(
            fs::read(&output).unwrap(),
            if valid {
                expected.as_slice()
            } else {
                b"approved"
            }
        );
    }
    session.close();
}
