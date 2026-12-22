use super::super::{Session, empty_block, git, native_process_guard};
use serde_json::{Value, json};
use std::process::Command;

fn integer(session: &mut Session, value: i32) -> Value {
    session.insert(json!({"kind":"i32","value":value}))
}

fn parameter(session: &mut Session, name: &str) -> Value {
    session.insert(json!({"kind":"parameter","name":name,"ty":"i32"}))
}

fn read(session: &mut Session, binding: &Value) -> Value {
    session.insert(json!({"kind":"read","binding":binding}))
}

fn call(session: &mut Session, function: &Value, input: Value) -> Value {
    session.insert(json!({"kind":"call","function":function,"args":[input]}))
}

fn function(
    session: &mut Session,
    name: &str,
    params: &[Value],
    result: &Value,
    returns: &str,
) -> Value {
    let body = empty_block(session);
    session.insert(json!({"kind":"function","name":name,"params":params,
        "body":body,"result":result,"returns":returns}))
}

fn less_than(session: &mut Session, binding: &Value, upper: i32) -> Value {
    let value = read(session, binding);
    let upper = integer(session, upper);
    session.insert(json!({"kind":"binary","op":"less_than","left":value,"right":upper}))
}

fn solver_available() -> bool {
    let executable = std::env::var_os("MIZUME_Z3").unwrap_or_else(|| "z3".into());
    match Command::new(executable).arg("--version").output() {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        output => {
            assert!(output.unwrap().status.success());
            true
        }
    }
}

#[test]
fn approved_contracts_cover_shared_callers_only_when_they_imply_the_promised_result() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();

    for upper in [10, 11] {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("project.spg.json");
        let mut edit = Session::open(&path);
        edit.ok(json!({"op":"begin","revision":0}));

        let seed = integer(&mut edit, 2);
        let request = parameter(&mut edit, "request");
        let producer = function(&mut edit, "produce", &[request], &seed, "i32");
        let request = parameter(&mut edit, "request");
        let produced = parameter(&mut edit, "produced");
        let check = less_than(&mut edit, &produced, upper);
        let producer_rule = function(
            &mut edit,
            "valid_value",
            &[request, produced],
            &check,
            "bool",
        );

        let input = parameter(&mut edit, "input");
        let result = read(&mut edit, &input);
        let consumer = function(&mut edit, "consume", &[input], &result, "i32");
        let input = parameter(&mut edit, "input");
        let result = parameter(&mut edit, "result");
        let eligible = less_than(&mut edit, &input, 10);
        let guaranteed = less_than(&mut edit, &result, 10);
        let otherwise = edit.insert(json!({"kind":"bool","value":true}));
        let check = edit.insert(json!({"kind":"if_value","condition":eligible,
            "when_true":guaranteed,"when_false":otherwise,"returns":"bool"}));
        let consumer_rule = function(&mut edit, "valid_use", &[input, result], &check, "bool");

        let request = parameter(&mut edit, "request");
        let result = parameter(&mut edit, "result");
        let check = less_than(&mut edit, &result, 10);
        let route_rule = function(&mut edit, "valid_route", &[request, result], &check, "bool");
        let routes = ["first", "second", "substitute"].map(|name| {
            let request = parameter(&mut edit, "request");
            let arg = if name == "substitute" {
                integer(&mut edit, 0)
            } else {
                read(&mut edit, &request)
            };
            let value = call(&mut edit, &producer, arg);
            let result = call(&mut edit, &consumer, value);
            function(&mut edit, name, &[request], &result, "i32")
        });
        let exports = [
            &producer,
            &producer_rule,
            &consumer,
            &consumer_rule,
            &route_rule,
        ]
        .into_iter()
        .chain(&routes)
        .collect::<Vec<_>>();
        edit.insert(
            json!({"kind":"module","name":"pipeline","functions":exports,"exports":exports}),
        );
        edit.ok(json!({"op":"commit"}));
        edit.close();

        git(dir.path(), &["init", "--quiet"]);
        git(dir.path(), &["add", "project.spg.json"]);
        git(
            dir.path(),
            &["commit", "--quiet", "-m", "Approve predicates"],
        );
        let approved = git(dir.path(), &["rev-parse", "HEAD"]);
        let mut edit = Session::open(&path);
        edit.ok(json!({"op":"begin","revision":1}));
        let mut requirement = |target: &Value, predicate: &Value| {
            edit.insert(json!({"kind":"requirement","targets":[target],
                "retained":true,"statement":"Keep the approved boundary condition.",
                "postcondition":{"commit":approved,"predicate":predicate}}))
        };
        let producer_check = requirement(&producer, &producer_rule);
        let consumer_check = requirement(&consumer, &consumer_rule);
        let caller_checks = routes
            .each_ref()
            .map(|route| requirement(route, &route_rule));
        edit.ok(json!({"op":"commit"}));

        for (revision, value) in [(2, 2), (3, 3), (4, 10)] {
            let result = edit.ok(json!({"op":"verify","reuse":true}));
            let rows = result["postconditions"].as_array().unwrap();
            let [provider, _, first, second, changed_input] = rows.as_slice() else {
                panic!("expected two callee and three caller checks: {result}");
            };
            let evidence = if upper == 10 && value < 10 {
                json!([producer_check, consumer_check])
            } else {
                Value::Null
            };
            assert_eq!(first["requirement"], caller_checks[0]);
            assert_eq!(second["requirement"], caller_checks[1]);
            assert_eq!(changed_input["requirement"], caller_checks[2]);
            assert_eq!(first["composed_from"], evidence);
            assert_eq!(second["composed_from"], evidence);
            assert!(changed_input["composed_from"].is_null());
            if value == 10 {
                assert_eq!(
                    provider["status"],
                    if upper == 10 { "violated" } else { "satisfied" }
                );
                assert!(
                    rows[2..].iter().all(|row| row["status"] == "violated"),
                    "{result}"
                );
            } else {
                assert!(
                    rows.iter().all(|row| row["status"] == "satisfied"),
                    "{result}"
                );
                edit.ok(json!({"op":"begin","revision":revision}));
                edit.ok(json!({"op":"replace","id":seed,"node":{"kind":"i32","value":if revision == 2 { 3 } else { 10 }}}));
                edit.ok(json!({"op":"commit"}));
            }
        }
        edit.close();
    }
}

#[test]
fn composing_record_contracts_uses_fields_from_each_approved_layout() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let amount = edit.insert(json!({"kind":"record_field","name":"amount","ty":"i32"}));
    let other = edit.insert(json!({"kind":"record_field","name":"irrelevant","ty":"i32"}));
    let data = edit.insert(json!({"kind":"record_type","name":"Data","fields":[amount,other]}));
    let data_type = json!({"record":data});
    let seed = integer(&mut edit, 2);
    let unrelated = integer(&mut edit, 99);
    let value = edit.insert(json!({"kind":"record_value","record":data,
        "fields":[{"field":amount,"value":seed},{"field":other,"value":unrelated}]}));
    let input = parameter(&mut edit, "request");
    let body = empty_block(&mut edit);
    let provider = edit.insert(json!({"kind":"function","name":"produce","params":[input],
        "body":body,"result":value,"returns":data_type}));

    let entry =
        |edit: &mut Session| edit.insert(json!({"kind":"parameter","name":"data","ty":data_type}));
    let field = |edit: &mut Session, param: &Value| {
        let value = read(edit, param);
        edit.insert(json!({"kind":"record_get","value":value,"field":amount}))
    };
    let available = |edit: &mut Session, param: &Value| {
        let field = field(edit, param);
        let limit = integer(edit, 10);
        edit.insert(json!({"kind":"binary","op":"less_than","left":field,"right":limit}))
    };
    let request = parameter(&mut edit, "request");
    let data_value = entry(&mut edit);
    let bound = available(&mut edit, &data_value);
    let provider_rule = function(
        &mut edit,
        "valid_data",
        &[request, data_value],
        &bound,
        "bool",
    );

    let parameter_value = entry(&mut edit);
    let selected = field(&mut edit, &parameter_value);
    let consumer = function(&mut edit, "consume", &[parameter_value], &selected, "i32");
    let data_value = entry(&mut edit);
    let output = parameter(&mut edit, "output");
    let source_bound = available(&mut edit, &data_value);
    let result_bound = less_than(&mut edit, &output, 10);
    let no_promise = edit.insert(json!({"kind":"bool","value":true}));
    let rule = edit.insert(json!({"kind":"if_value","condition":source_bound,
        "when_true":result_bound,"when_false":no_promise,"returns":"bool"}));
    let consumer_rule = function(&mut edit, "valid_use", &[data_value, output], &rule, "bool");

    let request = parameter(&mut edit, "request");
    let output = parameter(&mut edit, "output");
    let bound = less_than(&mut edit, &output, 10);
    let conclusion = function(&mut edit, "valid_route", &[request, output], &bound, "bool");
    let routes = ["first", "second"].map(|name| {
        let input = parameter(&mut edit, "request");
        let arg = read(&mut edit, &input);
        let produced = call(&mut edit, &provider, arg);
        let result = call(&mut edit, &consumer, produced);
        function(&mut edit, name, &[input], &result, "i32")
    });
    let functions = [
        &provider,
        &provider_rule,
        &consumer,
        &consumer_rule,
        &conclusion,
    ]
    .into_iter()
    .chain(&routes)
    .collect::<Vec<_>>();
    edit.insert(
        json!({"kind":"module","name":"workflow","functions":functions,"exports":functions}),
    );
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve data producer"],
    );
    let producer_approval = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":1}));
    edit.ok(json!({"op":"replace","id":data,"node":{"kind":"record_type","name":"Data","fields":[other,amount]}}));
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &[
            "commit",
            "--quiet",
            "-m",
            "Approve consumer with the alternative layout",
        ],
    );
    let consumer_approval = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":2}));
    let mut retain = |target: &Value, condition: &Value, commit: &str| {
        edit.insert(json!({"kind":"requirement","targets":[target],"retained":true,
            "statement":"Keep the approved boundary condition.","postcondition":{"commit":commit,"predicate":condition}}))
    };
    let route_checks = routes
        .each_ref()
        .map(|route| retain(route, &conclusion, &consumer_approval));
    let provider_check = retain(&provider, &provider_rule, &producer_approval);
    let consumer_check = retain(&consumer, &consumer_rule, &consumer_approval);
    edit.ok(json!({"op":"commit"}));
    let verification = edit.ok(json!({"op":"verify"}));
    let rows = verification["postconditions"].as_array().unwrap();
    assert_eq!(rows.len(), 4);
    for (route, row) in route_checks.iter().zip(rows) {
        assert_eq!(&row["requirement"], route);
        assert_eq!(row["status"], "satisfied");
        assert_eq!(
            row["composed_from"],
            json!([provider_check, consumer_check])
        );
    }
    edit.ok(json!({"op":"begin","revision":3}));
    edit.ok(json!({"op":"replace","id":seed,"node":{"kind":"i32","value":11}}));
    edit.ok(json!({"op":"commit"}));
    let rejected = edit.ask(json!({"op":"verify","strict":true}));
    assert_eq!(rejected["ok"], false);
    assert_eq!(rejected["diagnostics"][0]["code"], "postcondition_failed");
    assert_eq!(rejected["diagnostics"][0]["node"], route_checks[0]);
    edit.close();
}
