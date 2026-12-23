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
    let target_view = session.insert(json!({"kind":"buffer_view","buffer":buffer,"writable":true}));
    let patch_origin = session.insert(json!({"kind":"size","value":0}));
    let patch_record = session.insert(json!({"kind":"patch_binary_record","layout":format,"output":target_view,"offset":patch_origin,"value":changed}));
    let passed = session.insert(json!({"kind":"i32","value":0}));
    let refused = session.insert(json!({"kind":"i32","value":65}));
    let edit = session.insert(json!({"kind":"if_value","returns":"i32","condition":patch_record,"when_true":passed,"when_false":refused}));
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
    let legacy_bytes = before;
    let legacy_patched = after;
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

    session.ok(json!({"op":"begin","revision":2}));
    let source = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let destination = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let desired = session.insert(json!({"kind":"parameter","name":"end","ty":"i32"}));
    let unit = session.insert(json!({"kind":"parameter","name":"unit","ty":"i32"}));
    let from = session.insert(json!({"kind":"read","binding":source}));
    let target = session.insert(json!({"kind":"byte_buffer","name":"saved","source":from}));
    let view = session.insert(json!({"kind":"buffer_view","buffer":target,"writable":true}));
    let fixed_start = session.insert(json!({"kind":"i32","value":5}));
    let end_value = session.insert(json!({"kind":"read","binding":desired}));
    let unit_value = session.insert(json!({"kind":"read","binding":unit}));
    let proposed = session.insert(json!({"kind":"record_value","record":interval,"fields":[
        {"field":start,"value":fixed_start},{"field":end,"value":end_value},{"field":retained,"value":unit_value}]}));
    let position = session.insert(json!({"kind":"size","value":0}));
    let attempt = session.insert(json!({"kind":"patch_binary_record","layout":format,"output":view,"offset":position,"value":proposed}));
    let patched =
        session.insert(json!({"kind":"let","name":"patched","ty":"bool","value":attempt}));
    // Always expose the buffer in this probe. A successful write followed by
    // failure is distinguishable from leaving the entire buffer intact.
    let to = session.insert(json!({"kind":"read","binding":destination}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":target,"path":to}));
    let body = session.insert(json!({"kind":"block","statements":[target,patched,save]}));
    let result = session.insert(json!({"kind":"read","binding":patched}));
    let yes = session.insert(json!({"kind":"i32","value":0}));
    let no = session.insert(json!({"kind":"i32","value":65}));
    let result = session.insert(json!({"kind":"if_value","condition":result,"returns":"i32","when_true":yes,"when_false":no}));
    let probe = session.insert(
        json!({"kind":"function","name":"attempt_patch","params":[source,destination,desired,unit],
        "body":body,"result":result,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":probe}));
    session.ok(json!({"op":"commit"}));
    let probe_bin = temp.path().join("probe");
    session.ok(json!({"op":"compile","output":probe_bin}));
    let mut invalid_observation = before;
    invalid_observation[16] = 9;
    for (input_bytes, end_value, unit_value, expected) in [
        (before, "15", "1", Some(after)),
        (before, "4", "1", None),
        (before, "15", "2", None),
        (invalid_observation, "15", "1", None),
    ] {
        fs::write(&input, input_bytes).unwrap();
        let outcome = Command::new(&probe_bin)
            .arg(&input)
            .arg(&output)
            .args([end_value, unit_value])
            .output()
            .unwrap();
        assert_eq!(
            outcome.status.code(),
            Some(if expected.is_some() { 0 } else { 65 }),
            "{outcome:?}"
        );
        assert_eq!(fs::read(&output).unwrap(), expected.unwrap_or(input_bytes));
    }
    session.ok(json!({"op":"begin","revision":3}));
    session.ok(
        json!({"op":"replace","id":position,"node":{"kind":"size","value":"18446744073709551615"}}),
    );
    session.ok(json!({"op":"commit"}));
    let outside = temp.path().join("outside");
    session.ok(json!({"op":"compile","output":outside}));
    fs::write(&input, before).unwrap();
    let rejected = Command::new(outside)
        .arg(&input)
        .arg(&output)
        .args(["15", "1"])
        .output()
        .unwrap();
    assert_eq!(rejected.status.code(), Some(65), "{rejected:?}");
    assert_eq!(fs::read(&output).unwrap(), before);

    session.ok(json!({"op":"begin","revision":4}));
    let legacy = session.insert(layout(1, 8, "big"));
    let family_node = |writable| {
        json!({"kind":"binary_layout_family","name":"interval_history",
        "members":[{"layout":legacy,"writable":writable},{"layout":format,"writable":true}]})
    };
    let family = session.insert(family_node(false));
    session.ok(json!({"op":"replace","id":position,"node":{"kind":"size","value":0}}));
    session.ok(
        json!({"op":"replace","id":attempt,"node":{"kind":"patch_binary_record","layout":family,
        "output":view,"offset":position,"value":proposed}}),
    );
    session.ok(json!({"op":"commit"}));
    let patch_family = |session: &mut Session, name: &str, update_legacy| {
        let binary = temp.path().join(name);
        session.ok(json!({"op":"compile","output":binary}));
        for (original, changed, accepted) in [
            (legacy_bytes, legacy_patched, update_legacy),
            (before, after, true),
        ] {
            fs::write(&input, original).unwrap();
            let outcome = Command::new(&binary)
                .arg(&input)
                .arg(&output)
                .args(["15", "1"])
                .output()
                .unwrap();
            assert_eq!(
                outcome.status.code(),
                Some(if accepted { 0 } else { 65 }),
                "{outcome:?}"
            );
            assert_eq!(
                fs::read(&output).unwrap(),
                if accepted { changed } else { original }
            );
        }
    };
    patch_family(&mut session, "legacy_read_only", false);
    session.ok(json!({"op":"begin","revision":5}));
    session.ok(json!({"op":"replace","id":family,"node":family_node(true)}));
    session.ok(
        json!({"op":"replace","id":decoded,"node":{"kind":"read_binary_record",
        "layout":family,"source":read,"offset":origin,
        "outcome":{"sum":sum,"decoded":valid,"invalid":invalid}}}),
    );
    session.ok(
        json!({"op":"replace","id":patch_record,"node":{"kind":"patch_binary_record",
        "layout":family,"output":target_view,"offset":patch_origin,"value":changed}}),
    );
    session.ok(json!({"op":"commit"}));
    patch_family(&mut session, "legacy_write_authorized", true);
    session.ok(json!({"op":"begin","revision":6}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let read_family = temp.path().join("read_then_patch_family");
    session.ok(json!({"op":"compile","output":read_family}));
    check(&read_family, &legacy_bytes, "15", Some(&legacy_patched));
    check(&read_family, &before, "15", Some(&after));
    check(&read_family, &before[..23], "15", None);
    check(&read_family, &before[..3], "15", None);
    let mut unknown = before;
    unknown[3] = 3;
    check(&read_family, &unknown, "15", None);

    session.ok(json!({"op":"begin","revision":7}));
    let conflict = session.insert(layout(1, 12, "little"));
    session.ok(json!({"op":"replace","id":family,"node":{"kind":"binary_layout_family","name":"interval_history",
        "members":[{"layout":legacy},{"layout":conflict}]}}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "invalid_binary_record_layout"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));
    session.close();
}

#[test]
fn new_binary_records_share_the_layout_and_zero_only_their_reserved_bytes() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("encode.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let start = session.insert(json!({"kind":"record_field","name":"start","ty":"i32"}));
    let end = session.insert(json!({"kind":"record_field","name":"end","ty":"i32"}));
    let unit = session.insert(json!({"kind":"record_field","name":"unit","ty":"i32","default":1}));
    let record =
        session.insert(json!({"kind":"record_type","name":"interval","fields":[start,end,unit]}));
    let first = session.insert(json!({"kind":"record_field","name":"origin","ty":"i64"}));
    let length = session.insert(json!({"kind":"record_field","name":"length","ty":"i64"}));
    let measures =
        session.insert(json!({"kind":"record_type","name":"extent","fields":[first,length]}));
    let derived = session.insert(json!({"kind":"record_projection","name":"derived","source":record,
        "view":measures,"axes":[start,end],
        "rows":[{"field":first,"factors":[1,0],"offset":0},{"field":length,"factors":[-1,1],"offset":0}]}));
    let layout = session.insert(json!({"kind":"binary_record_layout","name":"frame","record":record,
        "width":24,"stamp":[77,90,76,1],
        "fields":[{"field":start,"offset":4,"endian":"little"},{"field":end,"offset":12,"endian":"big"}],
        "observations":[{"projection":derived,"field":length,"offset":16,"endian":"little","nonnegative":true}]}));
    let input = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let destination = session.insert(json!({"kind":"parameter","name":"destination","ty":"path"}));
    let requested = session.insert(json!({"kind":"parameter","name":"end","ty":"i32"}));
    let requested_unit = session.insert(json!({"kind":"parameter","name":"unit","ty":"i32"}));
    let from = session.insert(json!({"kind":"read","binding":input}));
    let bytes = session.insert(json!({"kind":"byte_buffer","name":"buffer","source":from}));
    let output = session.insert(json!({"kind":"buffer_view","buffer":bytes,"writable":true}));
    let width = session.insert(json!({"kind":"binary_record_width","layout":layout}));
    let remaining = session.insert(json!({"kind":"size","value":22}));
    let position = session
        .insert(json!({"kind":"binary","op":"size_subtract","left":width,"right":remaining}));
    let begin = session.insert(json!({"kind":"i32","value":5}));
    let last = session.insert(json!({"kind":"read","binding":requested}));
    let unit_value = session.insert(json!({"kind":"read","binding":requested_unit}));
    let candidate = session.insert(json!({"kind":"record_value","record":record,"fields":[
        {"field":start,"value":begin},{"field":end,"value":last},{"field":unit,"value":unit_value}]}));
    let write_node = |format: &serde_json::Value| {
        json!({"kind":"encode_binary_record","layout":format,
        "output":output,"offset":position,"value":candidate})
    };
    let encode = session.insert(write_node(&layout));
    let ok = session.insert(json!({"kind":"let","name":"encoded","ty":"bool","value":encode}));
    let to = session.insert(json!({"kind":"read","binding":destination}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":bytes,"path":to}));
    let body = session.insert(json!({"kind":"block","statements":[bytes,ok,save]}));
    let succeeded = session.insert(json!({"kind":"read","binding":ok}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let refused = session.insert(json!({"kind":"i32","value":65}));
    let result = session.insert(
        json!({"kind":"if_value","returns":"i32","condition":succeeded,
        "when_true":zero,"when_false":refused}),
    );
    let entry = session.insert(json!({"kind":"function","name":"encode","params":[input,destination,requested,requested_unit],
        "body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));

    let program = temp.path().join("encode");
    session.ok(json!({"op":"compile","output":program}));
    let input = temp.path().join("original");
    let destination = temp.path().join("destination");
    let buffer = [238; 29];
    let encoded = [
        238, 238, 77, 90, 76, 1, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 12, 7, 0, 0, 0, 0, 0, 0, 0, 238,
        238, 238,
    ];
    for (given, expected, end, unit, accepted) in [
        (&buffer[..], &encoded[..], "12", "1", true),
        (&buffer[..25], &buffer[..25], "12", "1", false),
        (&buffer[..], &buffer[..], "4", "1", false),
        (&buffer[..], &buffer[..], "12", "2", false),
    ] {
        fs::write(&input, given).unwrap();
        let result = Command::new(&program)
            .arg(&input)
            .arg(&destination)
            .args([end, unit])
            .output()
            .unwrap();
        assert_eq!(
            result.status.code(),
            Some(if accepted { 0 } else { 65 }),
            "{result:?}"
        );
        assert_eq!(fs::read(&destination).unwrap(), expected);
    }
    session.ok(json!({"op":"begin","revision":1}));
    let family = session.insert(
        json!({"kind":"binary_layout_family","name":"ambiguous_destination",
        "members":[{"layout":layout,"writable":true}]}),
    );
    session.ok(json!({"op":"replace","id":encode,"node":write_node(&family)}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&rejected, "binary_physical_layout_required"),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));
    for symbol in ["memset", "bzero"] {
        session.ok(json!({"op":"begin","revision":1}));
        session.insert(json!({"kind":"c_import","symbol":symbol,
            "signature":{"params":[],"returns":"i32"}}));
        let rejected = session.ask(json!({"op":"commit"}));
        assert_eq!(rejected["ok"], false, "{rejected}");
        assert!(
            diagnostic(&rejected, "native_runtime_symbol_conflict"),
            "{rejected}"
        );
        session.ok(json!({"op":"rollback"}));
    }
    session.close();
}
