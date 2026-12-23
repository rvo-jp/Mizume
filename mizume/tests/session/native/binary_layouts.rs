use super::{Command, Session, diagnostic, fs, json, native_process_guard};

#[test]
fn binary_layouts_rebuild_derived_slots_and_preserve_other_bytes() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("binary-layout.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let start = session.insert(json!({"kind":"record_field","name":"start","ty":"i32"}));
    let end = session.insert(json!({"kind":"record_field","name":"end","ty":"i32"}));
    let retained =
        session.insert(json!({"kind":"record_field","name":"unit","ty":"i32","default":1}));
    let interval = session
        .insert(json!({"kind":"record_type","name":"interval","fields":[start,end,retained]}));
    let first = session.insert(json!({"kind":"record_field","name":"start","ty":"i64"}));
    let length = session.insert(json!({"kind":"record_field","name":"length","ty":"i64"}));
    let coordinates =
        session.insert(json!({"kind":"record_type","name":"coordinates","fields":[first,length]}));
    let projection = session.insert(json!({"kind":"record_projection","name":"measures","source":interval,"view":coordinates,
        "axes":[start,end],"rows":[{"field":first,"factors":[1,0],"offset":0},{"field":length,"factors":[-1,1],"offset":0}]}));
    let layout = |version, end_offset, endian| {
        json!({"kind":"binary_record_layout","name":"saved_interval",
        "record":interval,"width":24,"stamp":[77,90,76,version],"fields":[
            {"field":start,"offset":4,"endian":"little"},{"field":end,"offset":end_offset,"endian":endian}],
        "observations":[{"projection":projection,"field":length,"offset":16,"endian":"little","nonnegative":true}]})
    };
    let format = session.insert(layout(1, 8, "big"));
    let valid = session
        .insert(json!({"kind":"sum_variant","name":"decoded","payload":{"record":interval}}));
    let invalid = session.insert(json!({"kind":"sum_variant","name":"invalid"}));
    let sum = session
        .insert(json!({"kind":"sum_type","name":"decoded_interval","variants":[valid,invalid]}));

    let source = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let desired = session.insert(json!({"kind":"parameter","name":"end","ty":"i32"}));
    let value = session.insert(json!({"kind":"read","binding":source}));
    let buffer = session.insert(json!({"kind":"byte_buffer","name":"saved","source":value}));
    let read = session.insert(json!({"kind":"buffer_view","buffer":buffer}));
    let origin = session.insert(json!({"kind":"size","value":0}));
    let decoded = session.insert(
        json!({"kind":"read_binary_record","layout":format,"source":read,"offset":origin,
        "outcome":{"sum":sum,"decoded":valid,"invalid":invalid}}),
    );
    let before =
        session.insert(json!({"kind":"parameter","name":"previous","ty":{"record":interval}}));
    let original = session.insert(json!({"kind":"read","binding":before}));
    let next = session.insert(json!({"kind":"read","binding":desired}));
    let changed = session.insert(json!({"kind":"record_update","record":interval,"base":original,"fields":[{"field":end,"value":next}]}));
    let target = session.insert(json!({"kind":"buffer_view","buffer":buffer,"writable":true}));
    let position = session.insert(json!({"kind":"size","value":0}));
    let patched = session.insert(json!({"kind":"patch_binary_record","layout":format,"output":target,"offset":position,"value":changed}));
    let passed = session.insert(json!({"kind":"i32","value":0}));
    let refused = session.insert(json!({"kind":"i32","value":65}));
    let edit = session.insert(json!({"kind":"if_value","returns":"i32","condition":patched,"when_true":passed,"when_false":refused}));
    let bad = session.insert(json!({"kind":"i32","value":65}));
    let update = session.insert(
        json!({"kind":"match_sum","sum":sum,"value":decoded,"returns":"i32","arms":[
        {"variant":valid,"binding":before,"result":edit},{"variant":invalid,"result":bad}]}),
    );
    let status = session.insert(json!({"kind":"let","name":"status","ty":"i32","value":update}));
    let read_status = session.insert(json!({"kind":"read","binding":status}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let ok = session.insert(json!({"kind":"binary","op":"equal","left":read_status,"right":zero}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":buffer,"path":destination}));
    let publish = session.insert(json!({"kind":"block","statements":[save]}));
    let nothing = session.insert(json!({"kind":"block","statements":[]}));
    let gate = session
        .insert(json!({"kind":"if","condition":ok,"then_block":publish,"else_block":nothing}));
    let body = session.insert(json!({"kind":"block","statements":[buffer,status,gate]}));
    let result = session.insert(json!({"kind":"read","binding":status}));
    let entry = session.insert(
        json!({"kind":"function","name":"edit_interval","params":[source,output,desired],
        "body":body,"result":result,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));

    let input = temp.path().join("interval.bin");
    let output = temp.path().join("edited.bin");
    let check = |program: &std::path::Path, bytes: &[u8], requested, expected: Option<&[u8]>| {
        fs::write(&input, bytes).unwrap();
        fs::write(&output, b"previous").unwrap();
        let outcome = Command::new(program)
            .arg(&input)
            .arg(&output)
            .arg(requested)
            .output()
            .unwrap();
        assert_eq!(
            outcome.status.code(),
            Some(if expected.is_some() { 0 } else { 65 }),
            "{outcome:?}"
        );
        assert_eq!(fs::read(&output).unwrap(), expected.unwrap_or(b"previous"));
        assert_eq!(fs::read(&input).unwrap(), bytes);
    };
    let before = [
        77, 90, 76, 1, 5, 0, 0, 0, 0, 0, 0, 9, 119, 33, 254, 17, 4, 0, 0, 0, 0, 0, 0, 0,
    ];
    let after = [
        77, 90, 76, 1, 5, 0, 0, 0, 0, 0, 0, 15, 119, 33, 254, 17, 10, 0, 0, 0, 0, 0, 0, 0,
    ];
    let original_bin = temp.path().join("original");
    session.ok(json!({"op":"compile","output":original_bin}));
    check(&original_bin, &before, "15", Some(&after));
    check(&original_bin, &before, "4", None);
    check(&original_bin, &before[..23], "15", None);
    let mut corrupt = before;
    corrupt[16] = 8;
    check(&original_bin, &corrupt, "15", None);

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":format,"node":layout(2,4,"little")}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "invalid_binary_record_layout"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":format,"node":layout(2,12,"little")}));
    session.ok(json!({"op":"commit"}));
    let revised_bin = temp.path().join("revised");
    session.ok(json!({"op":"compile","output":revised_bin}));
    check(&revised_bin, &before, "15", None);
    let before = [
        77, 90, 76, 2, 5, 0, 0, 0, 119, 33, 254, 17, 9, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0,
    ];
    let after = [
        77, 90, 76, 2, 5, 0, 0, 0, 119, 33, 254, 17, 15, 0, 0, 0, 10, 0, 0, 0, 0, 0, 0, 0,
    ];
    check(&revised_bin, &before, "15", Some(&after));
    session.close();
}
