use super::{Command, Session, diagnostic, json, native_process_guard};

#[test]
fn record_projections_derive_joint_updates_and_keep_undeclared_fields() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("projection.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));

    let x = session.insert(json!({"kind":"record_field","name":"x","ty":"i32"}));
    let y = session.insert(json!({"kind":"record_field","name":"y","ty":"i32"}));
    let tag = session.insert(json!({"kind":"record_field","name":"tag","ty":"i64"}));
    let source = session.insert(json!({"kind":"record_type","name":"state","fields":[x,y,tag]}));
    let first = session.insert(json!({"kind":"record_field","name":"first","ty":"i64"}));
    let second = session.insert(json!({"kind":"record_field","name":"second","ty":"i64"}));
    let view =
        session.insert(json!({"kind":"record_type","name":"observations","fields":[first,second]}));
    let declaration = |a: [i32; 2], b: [i32; 2], offset| {
        json!({"kind":"record_projection","name":"dimensions","source":source,"view":view,
            "axes":[x,y],"rows":[{"field":second,"factors":b,"offset":0},
                                 {"field":first,"factors":a,"offset":offset}]})
    };
    let projection = session.insert(declaration([1, 1], [1, -1], 0));
    let updated =
        session.insert(json!({"kind":"sum_variant","name":"updated","payload":{"record":source}}));
    let unrepresentable = session.insert(json!({"kind":"sum_variant","name":"unrepresentable"}));
    let sum = session
        .insert(json!({"kind":"sum_type","name":"amendment","variants":[updated,unrepresentable]}));

    let x_before = session.insert(json!({"kind":"parameter","name":"x","ty":"i32"}));
    let y_before = session.insert(json!({"kind":"parameter","name":"y","ty":"i32"}));
    let tag_before = session.insert(json!({"kind":"parameter","name":"tag","ty":"i64"}));
    let want_first = session.insert(json!({"kind":"parameter","name":"first","ty":"i64"}));
    let want_second = session.insert(json!({"kind":"parameter","name":"second","ty":"i64"}));
    let traced = |session: &mut Session, name: &str, text: &str, ty: serde_json::Value| {
        let param = session.insert(json!({"kind":"parameter","name":"value","ty":ty}));
        let value = session.insert(json!({"kind":"read","binding":param}));
        let trace = session.insert(json!({"kind":"byte_buffer","name":"trace"}));
        let put = session.insert(json!({"kind":"append_text","buffer":trace,"text":text}));
        let write = session.insert(json!({"kind":"write_stream","buffer":trace,"stream":"stderr"}));
        let body = session.insert(json!({"kind":"block","statements":[trace,put,write]}));
        session.insert(json!({"kind":"function","name":name,"params":[param],"body":body,"result":value,"returns":ty}))
    };
    let traced_source = traced(&mut session, "source", "S", json!({"record":source}));
    let traced_first = traced(&mut session, "first_value", "1", json!("i64"));
    let traced_second = traced(&mut session, "second_value", "2", json!("i64"));
    let source_fields: Vec<_> = [(&x,&x_before),(&y,&y_before),(&tag,&tag_before)]
        .into_iter()
        .map(|(field, binding)| json!({"field":field,"value":session.insert(json!({"kind":"read","binding":binding}))}))
        .collect();
    let original =
        session.insert(json!({"kind":"record_value","record":source,"fields":source_fields}));
    let original =
        session.insert(json!({"kind":"call","function":traced_source,"args":[original]}));
    let first_read = session.insert(json!({"kind":"read","binding":want_first}));
    let first_value =
        session.insert(json!({"kind":"call","function":traced_first,"args":[first_read]}));
    let amendment = |fields| {
        json!({"kind":"amend_record_projection","projection":projection,"source":original,
            "fields":fields,"outcome":{"sum":sum,"updated":updated,"unrepresentable":unrepresentable}})
    };
    let first_change = json!({"field":first,"value":first_value});
    let edit = session.insert(amendment(json!([first_change])));
    let out = session.insert(json!({"kind":"parameter","name":"out","ty":{"record":source}}));
    let out_read = session.insert(json!({"kind":"read","binding":out}));
    let observed =
        session.insert(json!({"kind":"project_record","projection":projection,"source":out_read}));
    let report = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let append =
        session.insert(json!({"kind":"append_json_line","buffer":report,"record":observed}));
    let final_record = session.insert(json!({"kind":"read","binding":out}));
    let render_tag =
        session.insert(json!({"kind":"append_json_line","buffer":report,"record":final_record}));
    let write = session.insert(json!({"kind":"write_stream","buffer":report,"stream":"stdout"}));
    let body =
        session.insert(json!({"kind":"block","statements":[report,append,render_tag,write]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let show = session.insert(json!({"kind":"function","name":"show","params":[out],"body":body,"result":success,"returns":"i32"}));

    let returned =
        session.insert(json!({"kind":"parameter","name":"returned","ty":{"record":source}}));
    let shown = session.insert(json!({"kind":"read","binding":returned}));
    let render = session.insert(json!({"kind":"call","function":show,"args":[shown]}));
    let refusal = session.insert(json!({"kind":"i32","value":65}));
    let result = session.insert(json!({"kind":"match_sum","sum":sum,"value":edit,"returns":"i32","arms":[
        {"variant":updated,"binding":returned,"result":render},{"variant":unrepresentable,"result":refusal}]}));
    let entry_body = session.insert(json!({"kind":"block","statements":[]}));
    let program = session.insert(json!({"kind":"function","name":"measure","params":[x_before,y_before,tag_before,want_first,want_second],
        "body":entry_body,"result":result,"returns":"i32"}));
    let fixed = "{\"first\":7,\"second\":1}\n{\"x\":4,\"y\":3,\"tag\":9007199254740993}\n";
    for (wanted, other, status, stdout) in
        [("7", "1", 0, fixed), ("9223372036854775807", "2", 65, "")]
    {
        session.insert(json!({"kind":"requirement","targets":[program],"retained":true,
            "statement":"Keep an exact successful update and refusal outside the view domain",
            "argv":["2","1","9007199254740993",wanted,other],"exit_code":status,"streams":{"stdout":stdout}}));
    }
    session.ok(json!({"op":"set_entry","entry":program}));
    session.ok(json!({"op":"commit"}));
    let verify = |session: &mut Session| {
        let verified = session.ok(json!({"op":"verify","strict":true}));
        assert_eq!(verified["checks"].as_array().unwrap().len(), 2);
    };
    verify(&mut session);

    let check = |path, desired, code, stdout: &str, stderr: &str| {
        let output = Command::new(path)
            .args(["2", "1", "9007199254740993", desired, "2"])
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(code), "{output:?}");
        assert_eq!(output.stdout, stdout.as_bytes());
        assert_eq!(output.stderr, stderr.as_bytes());
    };
    let one = temp.path().join("single");
    session.ok(json!({"op":"compile","output":one}));
    check(&one, "7", 0, fixed, "S1");
    check(&one, "8", 65, "", "S1");

    session.ok(json!({"op":"begin","revision":1}));
    let second_read = session.insert(json!({"kind":"read","binding":want_second}));
    let second_value =
        session.insert(json!({"kind":"call","function":traced_second,"args":[second_read]}));
    session.ok(json!({"op":"replace","id":edit,"node":amendment(json!([
        {"field":second,"value":second_value},first_change]))}));
    session.ok(json!({"op":"commit"}));
    verify(&mut session);
    let both = temp.path().join("joint");
    session.ok(json!({"op":"compile","output":both}));
    check(
        &both,
        "8",
        0,
        "{\"first\":8,\"second\":2}\n{\"x\":5,\"y\":3,\"tag\":9007199254740993}\n",
        "S21",
    );
    check(&both, "4294967294", 65, "", "S21");
    check(&both, "9223372036854775807", 65, "", "S21");

    // The offset can bring the final observation into range while the
    // intermediate addition still overflows.
    for (first, second, offset) in [([1, 1], [2, 2], 0), ([i32::MIN, i32::MIN], [1, 0], -1)] {
        session.ok(json!({"op":"begin","revision":2}));
        session.ok(json!({"op":"replace","id":projection,"node":declaration(first,second,offset)}));
        let rejected = session.ask(json!({"op":"commit"}));
        assert!(
            diagnostic(&rejected, "invalid_record_projection"),
            "{rejected}"
        );
        session.ok(json!({"op":"rollback"}));
    }

    session.ok(json!({"op":"begin","revision":2}));
    session.ok(json!({"op":"replace","id":projection,"node":declaration([1,0],[1,-1],3)}));
    session.ok(json!({"op":"commit"}));
    verify(&mut session);
    let revised = temp.path().join("changed-observation");
    session.ok(json!({"op":"compile","output":revised}));
    check(
        &revised,
        "7",
        0,
        "{\"first\":7,\"second\":2}\n{\"x\":4,\"y\":2,\"tag\":9007199254740993}\n",
        "S21",
    );

    session.ok(json!({"op":"begin","revision":3}));
    session.insert(json!({"kind":"module","name":"private_view","functions":[],"exports":[],"opaque_records":[view]}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(
        rejected["diagnostics"]
            .as_array()
            .unwrap()
            .iter()
            .any(|entry| entry["code"] == "opaque_record_access" && entry["node"] == observed),
        "{rejected}"
    );
    session.ok(json!({"op":"rollback"}));
    session.close();
}
