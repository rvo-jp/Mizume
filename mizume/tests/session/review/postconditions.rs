use super::super::{Session, empty_block, git, initialize, native_process_guard, tool};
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
fn signed_64_bit_division_reports_a_native_confirmed_overflow_witness() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let input = edit.insert(json!({"kind":"parameter","name":"input","ty":"i64"}));
    let numerator = read(&mut edit, &input);
    let denominator = edit.insert(json!({"kind":"i64","value":-1}));
    let fallback = edit.insert(json!({"kind":"i64","value":"9223372036854775807"}));
    let division = edit.insert(json!({"kind":"integer_division","operation":"quotient",
        "dividend":numerator,"divisor":denominator,"otherwise":fallback,"ty":"i64"}));
    let operation = function(&mut edit, "saturated_negation", &[input], &division, "i64");
    edit.insert(
        json!({"kind":"module","name":"amount","functions":[operation],
        "exports":[operation]}),
    );
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve overflow fallback"],
    );
    let approved = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, changed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":fallback,"node":{"kind":"i64","value":"9223372036854775806"}}
        ]}),
    );
    assert!(!error, "{changed}");
    let (error, comparison) = tool(
        &mut mcp,
        "review",
        json!({"section":"equivalence",
        "base_commit":approved,"target":operation}),
    );
    assert!(!error, "{comparison}");
    let comparison = &comparison["equivalence"];
    assert_eq!(comparison["status"], "different", "{comparison}");
    assert_eq!(
        comparison["inputs"],
        json!([{"i64":"-9223372036854775808"}])
    );
    assert_eq!(
        comparison["baseline_result"],
        json!({"i64":"9223372036854775807"})
    );
    assert_eq!(
        comparison["candidate_result"],
        json!({"i64":"9223372036854775806"})
    );
    mcp.close();
}

#[test]
fn approved_contracts_cover_shared_callers_only_when_they_imply_the_promised_result() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();

    for upper in [9, 10] {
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
        let routes = [
            ("adjust_two", 2),
            ("adjust_three", 3),
            ("first", 1),
            ("second", 1),
        ]
        .map(|(name, increment)| {
            let request = parameter(&mut edit, "request");
            let arg = read(&mut edit, &request);
            let produced = call(&mut edit, &producer, arg);
            let local =
                edit.insert(json!({"kind":"let","name":"normal","ty":"i32","value":produced}));
            let original = read(&mut edit, &local);
            let operand = read(&mut edit, &local);
            let increment = integer(&mut edit, increment);
            let adjusted =
                edit.insert(json!({"kind":"binary","op":"add","left":operand,"right":increment}));
            let condition = less_than(&mut edit, &request, 0);
            let value = edit.insert(json!({"kind":"if_value","condition":condition,
                "when_true":original,"when_false":adjusted,"returns":"i32"}));
            let result = call(&mut edit, &consumer, value);
            let body = edit.insert(json!({"kind":"block","statements":[local]}));
            edit.insert(json!({"kind":"function","name":name,"params":[request],
                "body":body,"result":result,"returns":"i32"}))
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

        for (revision, value) in [(2, 2), (3, 8), (4, 9)] {
            let result = edit.ok(json!({"op":"verify","reuse":true}));
            let rows = result["postconditions"].as_array().unwrap();
            let [provider, _, first_adjusted, second_adjusted, first, second] = rows.as_slice()
            else {
                panic!("expected two callee and four caller checks: {result}");
            };
            let evidence = if upper == 9 && value < 9 {
                json!([producer_check, consumer_check])
            } else {
                Value::Null
            };
            for (row, id) in rows[2..].iter().zip(&caller_checks) {
                assert_eq!(&row["requirement"], id);
            }
            assert_eq!(first["composed_from"], evidence);
            assert_eq!(second["composed_from"], evidence);
            assert_eq!(
                provider["status"],
                if value < upper {
                    "satisfied"
                } else {
                    "violated"
                }
            );
            for row in [first, second] {
                assert_eq!(
                    row["status"],
                    if value < 9 { "satisfied" } else { "violated" }
                );
            }
            for (adjusted, increment) in [(first_adjusted, 2), (second_adjusted, 3)] {
                assert!(adjusted["composed_from"].is_null());
                if value >= 8 {
                    assert_eq!(adjusted["status"], "violated");
                    assert_eq!(adjusted["result"], value + increment);
                } else {
                    assert_eq!(adjusted["status"], "satisfied");
                }
            }
            if revision < 4 {
                edit.ok(json!({"op":"begin","revision":revision}));
                edit.ok(
                    json!({"op":"replace","id":seed,"node":{"kind":"i32","value":revision + 6}}),
                );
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

#[test]
fn abstract_calls_agree_on_equal_arguments_only_for_a_total_function() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let arg = parameter(&mut edit, "input");
    let negative = less_than(&mut edit, &arg, 0);
    let low = integer(&mut edit, 2);
    let changed = integer(&mut edit, 2);
    let result = edit.insert(json!({"kind":"if_value","condition":negative,
        "when_true":low,"when_false":changed,"returns":"i32"}));
    let body = empty_block(&mut edit);
    let normalize = edit.insert(json!({"kind":"function","name":"normalize","params":[arg],
        "body":body,"result":result,"returns":"i32"}));
    let arg = parameter(&mut edit, "input");
    let result = parameter(&mut edit, "result");
    let range = less_than(&mut edit, &result, 10);
    let rule = function(&mut edit, "allowed", &[arg, result], &range, "bool");
    let arg = parameter(&mut edit, "input");
    let result = edit.insert(json!({"kind":"parameter","name":"result","ty":"bool"}));
    let returned = read(&mut edit, &result);
    let goal = function(&mut edit, "agrees", &[arg, result], &returned, "bool");

    let users = [("different", false), ("first", true), ("second", true)].map(|(name, same)| {
        let arg = parameter(&mut edit, "input");
        let left = read(&mut edit, &arg);
        let left = call(&mut edit, &normalize, left);
        let zero = integer(&mut edit, 0);
        let term = if same {
            let input = read(&mut edit, &arg);
            edit.insert(json!({"kind":"binary","op":"add","left":input,"right":zero}))
        } else {
            zero
        };
        let right = call(&mut edit, &normalize, term);
        let agrees = edit.insert(json!({"kind":"binary","op":"equal","left":left,"right":right}));
        function(&mut edit, name, &[arg], &agrees, "bool")
    });
    let functions = [&normalize, &rule, &goal]
        .into_iter()
        .chain(&users)
        .collect::<Vec<_>>();
    edit.insert(
        json!({"kind":"module","name":"observations","functions":functions,"exports":functions}),
    );
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve the two conditions"],
    );
    let commit = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":1}));
    let mut approval = |function: &Value, predicate: &Value| {
        edit.insert(json!({"kind":"requirement","targets":[function],"retained":true,
            "statement":"Retain the approved condition","postcondition":{"commit":commit,"predicate":predicate}}))
    };
    let different = approval(&users[0], &goal);
    approval(&users[1], &goal);
    approval(&users[2], &goal);
    let premise = approval(&normalize, &rule);
    edit.ok(json!({"op":"commit"}));

    for changed_provider in [false, true] {
        let report = edit.ok(json!({"op":"verify","reuse":true}));
        let rows = report["postconditions"].as_array().unwrap();
        assert_eq!(rows[0]["requirement"], different);
        assert!(rows[0]["composed_from"].is_null());
        for row in &rows[1..3] {
            assert_eq!(row["status"], "satisfied");
            assert_eq!(row["composed_from"], json!([premise]));
        }
        assert_eq!(rows[3]["status"], "satisfied");
        if changed_provider {
            assert_eq!(rows[0]["status"], "violated");
            assert!(rows[0]["inputs"][0].as_i64().unwrap() < 0);
            assert_eq!(rows[0]["result"], false);
        } else {
            assert_eq!(rows[0]["status"], "satisfied");
            edit.ok(json!({"op":"begin","revision":2}));
            edit.ok(json!({"op":"replace","id":changed,"node":{"kind":"i32","value":3}}));
            edit.ok(json!({"op":"commit"}));
        }
    }
    edit.ok(json!({"op":"begin","revision":3}));
    edit.ok(json!({"op":"set_requirement_retained","id":premise,"retained":false}));
    edit.ok(json!({"op":"remove","id":premise}));
    edit.ok(json!({"op":"commit"}));
    let report = edit.ok(json!({"op":"verify"}));
    let rows = report["postconditions"].as_array().unwrap();
    assert_eq!(rows[0]["status"], "violated");
    assert!(rows[0]["inferred_total"].is_null());
    for row in &rows[1..] {
        assert_eq!(row["status"], "satisfied");
        assert_eq!(row["inferred_total"], json!([normalize]));
        assert!(row["composed_from"].is_null());
    }

    edit.ok(json!({"op":"begin","revision":4}));
    let condition = edit.insert(json!({"kind":"bool","value":true}));
    let repeat = empty_block(&mut edit);
    let forever = edit.insert(json!({"kind":"while","condition":condition,"body":repeat}));
    edit.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[forever]}}));
    edit.ok(json!({"op":"commit"}));
    let report = edit.ok(json!({"op":"verify"}));
    for row in report["postconditions"].as_array().unwrap() {
        assert_eq!(row["status"], "unsupported");
        assert!(row["inferred_total"].is_null());
    }
    edit.close();
}

#[test]
fn a_module_postcondition_applies_to_new_public_functions() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let good = integer(&mut edit, 2);
    let bad = integer(&mut edit, 99);
    let param = parameter(&mut edit, "request");
    let first = function(&mut edit, "first", &[param], &good, "i32");
    let param = parameter(&mut edit, "request");
    let added = function(&mut edit, "added", &[param], &bad, "i32");
    let hole = edit.insert(json!({"kind":"hole","ty":"i32"}));
    let param = parameter(&mut edit, "request");
    let latent = function(&mut edit, "latent", &[param], &hole, "i32");
    let [other, last] = [("other", 4), ("last", 5)].map(|(name, value)| {
        let argument = parameter(&mut edit, "request");
        let result = integer(&mut edit, value);
        function(&mut edit, name, &[argument], &result, "i32")
    });
    let functions = [&first, &other, &last, &added, &latent];
    let module = edit.insert(json!({"kind":"module","name":"answers",
        "functions":functions,"exports":[first]}));
    let arbitrary = integer(&mut edit, 99);
    let param = parameter(&mut edit, "request");
    let arbitrary = function(&mut edit, "arbitrary", &[param], &arbitrary, "i32");
    let library = edit.insert(json!({"kind":"module","name":"library",
        "functions":[arbitrary],"exports":[arbitrary]}));
    let param = parameter(&mut edit, "request");
    let result = parameter(&mut edit, "answer");
    let bound = less_than(&mut edit, &result, 10);
    let rule = function(&mut edit, "bounded", &[param, result], &bound, "bool");
    edit.insert(json!({"kind":"module","name":"specification",
        "functions":[rule],"exports":[rule]}));
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve the condition"],
    );
    let approved = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":1}));
    let requirement = edit.insert(
        json!({"kind":"requirement","targets":[module],"retained":true,
        "statement":"Return an answer below the bound at every public entry",
        "postcondition":{"commit":approved,"predicate":rule}}),
    );
    edit.ok(json!({"op":"commit"}));
    let initial = edit.ok(json!({"op":"verify","strict":true}));
    assert_eq!(initial["verified_postconditions"], json!([requirement]));
    edit.close();

    let exports = &functions[..4];
    let expose = json!({"op":"replace","id":module,"node":{"kind":"module","name":"answers",
        "functions":functions,"exports":exports}});
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, boundaries) = tool(
        &mut mcp,
        "review",
        json!({"base_commit":approved,
        "section":"boundaries","revision":2}),
    );
    assert!(!error, "{boundaries}");
    assert_eq!(boundaries["items"][0]["id"], first);
    let (error, impact) = tool(
        &mut mcp,
        "review",
        json!({"base_commit":approved,
        "section":"impact_path","target":first,"revision":2}),
    );
    assert!(!error, "{impact}");
    assert_eq!(
        impact["items"][0]["after"]["steps"],
        json!([
            {"id":first,"name":"first"}, {"id":module,"name":"answers"}, {"id":requirement}
        ])
    );
    let mut run = |edits| {
        tool(
            &mut mcp,
            "apply",
            json!({"revision":2,"verify":true,"edits":edits}),
        )
    };
    let (error, unrelated) =
        run(json!([{"op":"complete_call","function":latent,"library":library}]));
    assert!(error);
    assert_eq!(
        unrelated["diagnostics"][0]["code"],
        "missing_synthesis_examples"
    );
    let (error, denied) = run(json!([expose]));
    assert!(error);
    assert_eq!(denied["diagnostics"][0]["code"], "postcondition_failed");
    assert_eq!(denied["diagnostics"][0]["node"], requirement);
    assert_eq!(denied["diagnostics"][0]["postcondition"]["function"], added);
    assert_eq!(denied["diagnostics"][0]["postcondition"]["result"], 99);

    let repair = json!({"op":"replace","id":bad,"node":{"kind":"i32","value":3}});
    let (error, accepted) = run(json!([repair, expose]));
    assert!(!error, "{accepted}");
    assert_eq!(accepted["verified_postconditions"], json!([requirement]));
    let (error, overview) = tool(
        &mut mcp,
        "overview",
        json!({"view":"public_api","module":"answers"}),
    );
    assert!(!error, "{overview}");
    assert_eq!(
        overview["functions"].as_array().unwrap().len(),
        exports.len()
    );
    assert_eq!(
        overview["module_postconditions"],
        json!({"count":1,
        "items":[{"id":requirement,"module":module}]})
    );
    mcp.close();
    let mut edit = Session::open(&path);
    let verified = edit.ok(json!({"op":"verify"}));
    let checks = verified["postconditions"].as_array().unwrap();
    assert_eq!(checks.len(), exports.len());
    for (row, &function) in checks.iter().zip(exports) {
        assert_eq!(row["requirement"], requirement);
        assert_eq!(row["module"], module);
        assert_eq!(&row["function"], function);
        assert_eq!(row["status"], "satisfied");
    }
    edit.close();

    if std::env::var_os("MIZUME_Z3").is_some_and(|path| std::path::Path::new(&path).is_absolute()) {
        let compiler = env!("CARGO_BIN_EXE_mizume");
        let recorded = Command::new(compiler)
            .arg("record-proofs")
            .arg(&path)
            .output()
            .unwrap();
        assert!(recorded.status.success(), "{recorded:?}");
        let receipt: Value = serde_json::from_slice(&recorded.stdout).unwrap();
        assert_eq!(
            receipt["discharged"].as_array().unwrap().len(),
            exports.len()
        );
        let approved_receipt = dir.path().join("proofs.json");
        std::fs::write(&approved_receipt, &recorded.stdout).unwrap();

        let mut edit = Session::open(&path);
        edit.ok(json!({"op":"begin","revision":3}));
        edit.ok(json!({"op":"replace","id":bad,"node":{"kind":"i32","value":99}}));
        edit.ok(json!({"op":"commit"}));
        edit.close();
        let checked = Command::new(compiler)
            .arg("call")
            .arg(&path)
            .args(["verify", "{}"])
            .env("MIZUME_APPROVED_PROOF_RECEIPT", approved_receipt)
            .env(
                "MIZUME_APPROVED_PROOF_RECEIPT_SHA256",
                super::super::sha256(&recorded.stdout),
            )
            .output()
            .unwrap();
        assert!(checked.status.success(), "{checked:?}");
        let checked: Value = serde_json::from_slice(&checked.stdout).unwrap();
        assert_eq!(checked["reused_solver_checks"], exports.len() - 1);
        assert_eq!(
            checked["postconditions"][exports.len() - 1]["status"],
            "violated"
        );
    }
}

#[test]
fn proof_reuse_rechecks_bound_callers_after_a_positional_signature_change() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let start = parameter(&mut edit, "left");
    let end = parameter(&mut edit, "right");
    let left = read(&mut edit, &start);
    let right = read(&mut edit, &end);
    let difference =
        edit.insert(json!({"kind":"binary","op":"subtract","left":left,"right":right}));
    let helper = function(
        &mut edit,
        "difference",
        &[start.clone(), end.clone()],
        &difference,
        "i32",
    );
    let mut exports = Vec::new();
    for name in ["top", "second", "third", "fourth"] {
        let a = integer(&mut edit, 5);
        let b = integer(&mut edit, 3);
        let result = edit.insert(json!({"kind":"call","function":helper,"args":[
            {"parameter":start,"value":a},{"parameter":end,"value":b}
        ]}));
        exports.push(function(&mut edit, name, &[], &result, "i32"));
    }
    let functions: Vec<_> = std::iter::once(&helper).chain(&exports).collect();
    let module = edit.insert(json!({"kind":"module","name":"subtraction",
        "functions":functions,"exports":exports}));
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve the subtraction results"],
    );
    let approved = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, established) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"reuse":true,
        "edits":[super::super::insert(json!({
            "kind":"requirement","targets":[module],"retained":true,
            "preserve_result_from":approved,"statement":"Maintain subtraction results"
        }))]}),
    );
    assert!(!error, "{established}");
    let saved = std::fs::read(&path).unwrap();

    // A positional caller sees the same subtraction. An identity-bound caller
    // still supplies the same values to each formal and sees the reversed result.
    let (error, changed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"reuse":true,"edits":[
            {"op":"reorder_parameters","function":helper,"order":[end,start]},
            {"op":"replace","id":left,"node":{"kind":"read","binding":end}},
            {"op":"replace","id":right,"node":{"kind":"read","binding":start}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&changed, "result_equivalence_failed"),
        "{changed}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);
}

#[test]
fn retained_byte_fold_proof_survives_reordering_the_private_update() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let state = parameter(&mut edit, "state");
    let octet = parameter(&mut edit, "octet");
    let left = read(&mut edit, &state);
    let right = read(&mut edit, &octet);
    let difference =
        edit.insert(json!({"kind":"binary","op":"subtract","left":left,"right":right}));
    let step = function(
        &mut edit,
        "subtract_octet",
        &[state.clone(), octet.clone()],
        &difference,
        "i32",
    );
    let seed = parameter(&mut edit, "seed");
    let bytes = edit.insert(json!({"kind":"parameter","name":"bytes","ty":"byte_view"}));
    let hole = edit.insert(json!({"kind":"hole","ty":"i32"}));
    let walk = function(&mut edit, "walk", &[seed, bytes], &hole, "i32");
    edit.insert(
        json!({"kind":"module","name":"ordered_fold","functions":[walk,step],"exports":[walk]}),
    );
    edit.ok(json!({"op":"implement_byte_fold","function":walk,"update":step}));
    edit.ok(json!({"op":"commit"}));
    edit.close();

    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve ordered subtraction"],
    );
    let approved = git(dir.path(), &["rev-parse", "HEAD"]);
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env("MIZUME_Z3", dir.path().join("no-solver"));
    let mut mcp = Session::start(&mut process, &["mcp"], &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, established) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"requirement","targets":[walk],"retained":true,
                "preserve_result_from":approved,"statement":"Preserve the result for every byte sequence"}}
        ]}),
    );
    assert!(!error, "{established}");
    let (error, reordered) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"reorder_parameters","function":step,"order":[octet,state]}
        ]}),
    );
    assert!(!error, "{reordered}");
    assert_eq!(
        reordered["verified_result_equivalence"],
        json!([established["inserted"][0]["id"]])
    );
    mcp.close();

    if !solver_available() {
        return;
    }

    let saved = std::fs::read(&path).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, changed_result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"verify":true,"edits":[
            {"op":"replace","id":difference,"node":{"kind":"binary","op":"add","left":left,"right":right}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&changed_result, "result_equivalence_failed"),
        "{changed_result}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);
}

#[test]
fn a_signed_64_bit_byte_report_retains_a_whole_result_proof() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let state = edit.insert(json!({"kind":"parameter","name":"state","ty":"i64"}));
    let byte = parameter(&mut edit, "byte");
    let current = read(&mut edit, &state);
    let one = edit.insert(json!({"kind":"i64","value":1}));
    let advanced = edit.insert(json!({"kind":"binary","op":"i64_add","left":current,"right":one}));
    let step = function(&mut edit, "advance", &[state, byte], &advanced, "i64");
    let seed = edit.insert(json!({"kind":"i64","value":"9223372036854775807"}));
    let initial = function(&mut edit, "initial", &[], &seed, "i64");
    let seed = edit.insert(json!({"kind":"parameter","name":"seed","ty":"i64"}));
    let octets = edit.insert(json!({"kind":"parameter","name":"octets","ty":"byte_view"}));
    let fold = edit.insert(json!({"kind":"hole","ty":"i64"}));
    let walk = function(&mut edit, "walk", &[seed, octets], &fold, "i64");
    let bytes = edit.insert(json!({"kind":"parameter","name":"bytes","ty":"byte_view"}));
    let data = read(&mut edit, &bytes);
    let start = edit.insert(json!({"kind":"call","function":initial,"args":[]}));
    let fold = edit.insert(json!({"kind":"call","function":walk,"args":[start,data]}));
    let report = function(&mut edit, "report", &[bytes], &fold, "i64");
    edit.insert(json!({"kind":"module","name":"reports",
        "functions":[report,walk,step,initial],"exports":[report]}));
    edit.ok(json!({"op":"implement_byte_fold","function":walk,"update":step}));
    edit.insert(
        json!({"kind":"requirement","statement":"Count from signed maximum","targets":[report],
        "retained":true,"inputs":[[0,17]],"expected_result":{"i64":"-9223372036854775807"}}),
    );
    edit.ok(json!({"op":"commit"}));
    edit.close();
    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve signed report"],
    );
    let approved = git(dir.path(), &["rev-parse", "HEAD"]);

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":advanced,"node":{"kind":"binary","op":"i64_add","left":one,"right":current}},
            {"op":"insert","node":{"kind":"requirement","targets":[report],"retained":true,
                "preserve_result_from":approved,"statement":"Maintain the full signed report"}}
        ]}),
    );
    assert!(!error, "{result}");
    assert_eq!(
        result["verified_result_equivalence"],
        json!([result["inserted"][0]["id"]])
    );
    mcp.close();
}

#[test]
fn byte_first_update_completion_preserves_the_view_and_file_reports() {
    check_byte_report_completion(false);
}

#[test]
fn byte_first_update_completion_preserves_an_unsigned_report_field() {
    check_byte_report_completion(true);
}

struct ByteReportFixture {
    step: Value,
    state: Value,
    byte: Value,
    replacement: Value,
    new_state: Value,
    new_byte: Value,
    library: Value,
    walk: Value,
    report: Value,
    view_total: Value,
    final_projection: Option<(Value, Value, Value)>,
    file: Value,
    delegation: Value,
    native: Value,
}

fn build_byte_report(path: &std::path::Path, unsigned_report: bool) -> ByteReportFixture {
    let mut edit = Session::open(path);
    edit.ok(json!({"op":"begin","revision":0}));

    let total = edit.insert(json!({"kind":"record_field","name":"total","ty":"i32"}));
    let accept = edit.insert(json!({"kind":"record_field","name":"accept","ty":"bool"}));
    let wide = unsigned_report
        .then(|| edit.insert(json!({"kind":"record_field","name":"wide","ty":"size"})));
    let columns: Vec<_> = [total.clone()].into_iter().chain(wide.clone()).collect();
    let fields: Vec<_> = [accept.clone()]
        .into_iter()
        .chain(columns.clone())
        .collect();
    let summary = edit.insert(json!({"kind":"record_type","name":"summary","fields":fields}));
    let summary_type = json!({"record":summary});
    let record = |edit: &mut Session, value: &Value| {
        let accepted = edit.insert(json!({"kind":"bool","value":true}));
        let mut fields = vec![
            json!({"field":accept,"value":accepted}),
            json!({"field":total,"value":value}),
        ];
        if let Some(wide) = &wide {
            let value = edit.insert(json!({"kind":"size","value":"18446744073709551615"}));
            fields.push(json!({"field":wide,"value":value}));
        }
        edit.insert(json!({"kind":"record_value","record":summary,"fields":fields}))
    };
    let byte_view = |edit: &mut Session| {
        edit.insert(json!({"kind":"parameter","name":"bytes","ty":"byte_view"}))
    };
    let update = |edit: &mut Session, name, op, state_first| {
        let state = edit.insert(json!({"kind":"parameter","name":"state","ty":summary_type}));
        let byte = parameter(edit, "byte");
        let value = read(edit, &state);
        let old = edit.insert(json!({"kind":"record_get","value":value,"field":total}));
        let byte_value = read(edit, &byte);
        let sum = edit.insert(json!({"kind":"binary","op":op,"left":old,"right":byte_value}));
        let result = record(edit, &sum);
        let body = empty_block(edit);
        let params = if state_first {
            [&state, &byte]
        } else {
            [&byte, &state]
        };
        let function = edit.insert(json!({"kind":"function","name":name,"params":params,
            "body":body,"result":result,"returns":summary_type}));
        (function, state, byte)
    };
    let (step, state, byte) = update(&mut edit, "add_byte", "add", true);
    let (replacement, new_state, new_byte) = update(&mut edit, "accumulate", "add", false);
    let (wrong, _, _) = update(&mut edit, "subtract_byte", "subtract", false);
    let library = edit.insert(json!({"kind":"module","name":"library",
        "functions":[replacement,wrong],"exports":[replacement,wrong]}));
    let seed = edit.insert(json!({"kind":"parameter","name":"seed","ty":summary_type}));
    let input = byte_view(&mut edit);
    let hole = edit.insert(json!({"kind":"hole","ty":summary_type}));
    let walk_body = empty_block(&mut edit);
    let walk = edit.insert(
        json!({"kind":"function","name":"walk","params":[seed,input],
        "body":walk_body,"result":hole,"returns":summary_type}),
    );
    let zero = integer(&mut edit, 0);
    let initial = record(&mut edit, &zero);
    let body = empty_block(&mut edit);
    let initialize_report = edit.insert(json!({"kind":"function","name":"initialize_report",
        "params":[],"body":body,"result":initial,"returns":summary_type}));
    let fold_view = |edit: &mut Session| {
        let input = byte_view(edit);
        let bytes = read(edit, &input);
        let seed = edit.insert(json!({"kind":"call","function":initialize_report,"args":[]}));
        let folded = edit.insert(json!({"kind":"call","function":walk,"args":[seed,bytes]}));
        (input, folded)
    };
    let (input, folded) = fold_view(&mut edit);
    let body = empty_block(&mut edit);
    let report = edit.insert(
        json!({"kind":"function","name":"view_report","params":[input],
        "body":body,"result":folded,"returns":summary_type}),
    );
    let (input, folded) = fold_view(&mut edit);
    let result = edit.insert(json!({"kind":"record_get","value":folded,"field":total}));
    let view_total = function(&mut edit, "view_total", &[input], &result, "i32");
    let input_path = edit.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let output_path = edit.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let output_hole = edit.insert(json!({"kind":"hole","ty":"i32"}));
    let file = function(
        &mut edit,
        "file_report",
        &[input_path, output_path],
        &output_hole,
        "i32",
    );
    let mut functions = vec![step.clone(), initialize_report.clone()];
    let mut exports = vec![
        walk.clone(),
        report.clone(),
        view_total.clone(),
        file.clone(),
    ];
    let final_projection = wide.as_ref().map(|field| {
        let state = edit.insert(json!({"kind":"parameter","name":"state","ty":summary_type}));
        let value = read(&mut edit, &state);
        let wide_value = edit.insert(json!({"kind":"record_get","value":value,"field":field}));
        let sibling = integer(&mut edit, 77);
        let accepted = edit.insert(json!({"kind":"bool","value":true}));
        let result = edit.insert(json!({"kind":"record_value","record":summary,"fields":[
            {"field":accept,"value":accepted},{"field":total,"value":sibling},
            {"field":field,"value":wide_value}
        ]}));
        let body = empty_block(&mut edit);
        let finalizer = edit.insert(json!({"kind":"function","name":"finalize_report",
            "params":[state],"body":body,"result":result,"returns":summary_type}));
        let (input, folded) = fold_view(&mut edit);
        let result = call(&mut edit, &finalizer, folded);
        let body = empty_block(&mut edit);
        let finalized = edit.insert(json!({"kind":"function","name":"final_view",
            "params":[input],"body":body,"result":result,"returns":summary_type}));
        functions.push(finalizer);
        exports.push(finalized.clone());
        (finalized, field.clone(), sibling)
    });
    functions.extend(exports.iter().cloned());
    edit.insert(
        json!({"kind":"module","name":"reporting","functions":functions,"exports":exports}),
    );
    let delegation = edit.insert(json!({"kind":"requirement","targets":[file],"retained":true,
        "statement":"Use the view report to publish byte totals",
        "delegation":{"function":report,"max_buffer_bytes":4096,"output":{"accept":accept,"fields":columns}}
    }));
    edit.ok(json!({"op":"implement_byte_fold","function":walk,"update":step}));
    edit.ok(json!({"op":"implement_delegation","requirement":delegation}));
    edit.ok(json!({"op":"set_entry","entry":file}));
    let expected_output = if unsigned_report {
        "294\n18446744073709551615\n"
    } else {
        "294\n"
    };
    let native = edit.insert(json!({"kind":"requirement","targets":[file],"retained":true,
        "statement":"Write the sum of the byte values in abc","inputs":["input","output"],"exit_code":0,
        "files":{"setup":{"input":"abc","output":"old"},"expect":{"output":expected_output}}
    }));
    edit.ok(json!({"op":"commit"}));
    edit.close();
    ByteReportFixture {
        step,
        state,
        byte,
        replacement,
        new_state,
        new_byte,
        library,
        walk,
        report,
        view_total,
        final_projection,
        file,
        delegation,
        native,
    }
}

fn check_byte_report_completion(unsigned_report: bool) {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let ByteReportFixture {
        step,
        state,
        byte,
        replacement,
        new_state,
        new_byte,
        library,
        walk,
        report,
        view_total,
        final_projection,
        file,
        native,
        ..
    } = build_byte_report(&path, unsigned_report);

    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve the byte report"],
    );
    let reference = git(dir.path(), &["rev-parse", "HEAD"]);
    let retain = |target| {
        json!({"op":"insert","node":{"kind":"requirement","targets":[target],
        "retained":true,"preserve_result_from":reference,"statement":"Keep the published byte totals"}})
    };
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let mut requirements = vec![retain(&walk), retain(&report), retain(&view_total)];
    let mut reorder = vec![json!({"op":"reorder_parameters","function":step,"order":[byte,state]})];
    if let Some((finalized, field, sibling)) = final_projection {
        requirements.push(
            json!({"op":"insert","node":{"kind":"requirement","targets":[finalized],
            "retained":true,"preserve_result_from":{"commit":reference,"field":field},
            "statement":"Keep the unsigned report field"}}),
        );
        reorder.push(json!({"op":"replace","id":sibling,"node":{"kind":"i32","value":78}}));
    }
    let (error, approved) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":requirements}),
    );
    assert!(!error, "{approved}");
    let expected: Vec<_> = approved["inserted"]
        .as_array()
        .unwrap()
        .iter()
        .map(|row| row["id"].clone())
        .collect();
    let expected = json!(expected);
    let (error, reordered) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":reorder}),
    );
    assert!(!error, "{reordered}");
    assert_eq!(reordered["verified_result_equivalence"], expected);
    mcp.close();

    let committed = std::fs::read(&path).unwrap();
    let snapshot: Value = serde_json::from_slice(&committed).unwrap();
    let file_id = file.as_u64().unwrap().to_string();
    let mut manual = snapshot["nodes"][&file_id].clone();
    manual["name"] = json!("manually_renamed_report");
    let mut draft = Session::open(&path);
    draft.ok(json!({"op":"begin","revision":3}));
    draft.ok(json!({"op":"replace","id":file,"node":manual}));
    let refused = draft.ask(json!({"op":"complete_call","function":walk,"library":library}));
    assert!(
        super::super::diagnostic(&refused, "no_satisfying_call"),
        "{refused}"
    );
    draft.ok(json!({"op":"rollback"}));
    draft.close();
    assert_eq!(std::fs::read(&path).unwrap(), committed);

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, completed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"verify":true,"edits":[
            {"op":"complete_call","function":walk,"library":library}
        ]}),
    );
    assert!(!error, "{completed}");
    assert_eq!(completed["completed_call"]["callee"], replacement);
    assert_eq!(completed["completed_call"]["refreshed_file_reports"], 1);
    assert_eq!(completed["completed_call"]["eliminated_by_equivalence"], 1);
    assert_eq!(completed["verified_requirements"], json!([native]));
    assert_eq!(completed["verified_result_equivalence"], expected);
    let saved: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    let calls_to_step = snapshot["nodes"]
        .as_object()
        .unwrap()
        .iter()
        .filter(|(_, node)| node["kind"] == "call" && node["function"] == step);
    let mut retargeted = 0;
    for (id, old) in calls_to_step {
        assert_eq!(old["args"][0]["parameter"], state);
        assert_eq!(old["args"][1]["parameter"], byte);
        assert_eq!(
            saved["nodes"][id],
            json!({"kind":"call","function":replacement,"args":[
                {"parameter":new_state,"value":old["args"][0]["value"]},
                {"parameter":new_byte,"value":old["args"][1]["value"]}
            ]})
        );
        retargeted += 1;
    }
    assert_eq!(retargeted, 2);
}

#[test]
fn explicit_file_report_layout_changes_require_release_approval() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let ByteReportFixture {
        file,
        delegation,
        native,
        ..
    } = build_byte_report(&path, true);
    let committed = std::fs::read(&path).unwrap();
    let saved: Value = serde_json::from_slice(&committed).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");

    let mut layout = saved["nodes"][delegation.as_u64().unwrap().to_string()].clone();
    layout["delegation"]["output"]["fields"]
        .as_array_mut()
        .unwrap()
        .reverse();
    let mut observation = saved["nodes"][native.as_u64().unwrap().to_string()].clone();
    observation["files"]["expect"]["output"] = json!("18446744073709551615\n294\n");
    let layout_edits = [
        json!({"op":"set_requirement_retained","id":delegation,"retained":false}),
        json!({"op":"replace","id":delegation,"node":layout}),
        json!({"op":"set_requirement_retained","id":native,"retained":false}),
        json!({"op":"replace","id":native,"node":observation}),
        json!({"op":"implement_delegation","requirement":delegation}),
    ];
    let entry = &saved["nodes"][file.as_u64().unwrap().to_string()];
    let body = &saved["nodes"][entry["body"].as_u64().unwrap().to_string()];
    let local = &body["statements"][0];
    let mut renamed = saved["nodes"][local.as_u64().unwrap().to_string()].clone();
    assert_eq!(renamed["kind"], "let");
    renamed["name"] = json!("authored_summary");
    let edited_layout: Vec<_> = [json!({"op":"replace","id":local,"node":renamed})]
        .into_iter()
        .chain(layout_edits.iter().cloned())
        .collect();
    let (error, edited) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":edited_layout}),
    );
    assert!(
        error && super::super::diagnostic(&edited, "delegation_mismatch"),
        "{edited}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), committed);

    git(dir.path(), &["init", "--quiet"]);
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &[
            "commit",
            "--quiet",
            "-m",
            "Approve the existing report layout",
        ],
    );
    let old_layout = git(dir.path(), &["rev-parse", "HEAD"]);
    let (error, refusal) = tool(
        &mut mcp,
        "deliver",
        json!({"revision":1,"edits":layout_edits,"output":"unapproved","preserve_from":old_layout}),
    );
    assert!(
        error && super::super::diagnostic(&refusal, "release_preservation_failed"),
        "{refusal}"
    );
    assert!(!dir.path().join("unapproved").exists());
    assert_eq!(std::fs::read(&path).unwrap(), committed);
    let (error, revised) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":layout_edits}),
    );
    assert!(!error, "{revised}");
    assert_eq!(revised["verified_requirements"], json!([native]));
    git(dir.path(), &["add", "project.spg.json"]);
    git(
        dir.path(),
        &["commit", "--quiet", "-m", "Approve the new report layout"],
    );
    let plan = git(dir.path(), &["rev-parse", "HEAD"]);
    let (error, released) = tool(
        &mut mcp,
        "deliver",
        json!({"revision":2,"edits":[],"output":"revised-report","preserve_from":old_layout,
            "plan_from":plan,"revise_requirements_for":file}),
    );
    assert!(!error, "{released}");
    assert_eq!(released["artifact"]["status"], "published");
    assert_eq!(
        released["preservation"]["approved_revision_scope"]["count"],
        2
    );
}

#[test]
fn a_retained_projection_depends_only_on_its_named_inputs() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("quote.spg.json");
    let mut seed = Session::open(&path);
    seed.ok(json!({"op":"begin","revision":0}));
    let order = parameter(&mut seed, "order");
    let worker = parameter(&mut seed, "worker");
    let price = seed.insert(json!({"kind":"record_field","name":"price","ty":"i32"}));
    let trace = seed.insert(json!({"kind":"record_field","name":"worker","ty":"i32"}));
    let quote = seed.insert(json!({"kind":"record_type","name":"quote","fields":[price,trace]}));
    let ty = json!({"record":quote});
    let cost = read(&mut seed, &order);
    let seen = read(&mut seed, &worker);
    let result = seed.insert(json!({"kind":"record_value","record":quote,"fields":[
        {"field":price,"value":cost},{"field":trace,"value":seen}
    ]}));
    let body = empty_block(&mut seed);
    let implementation = |params: &[Value]| json!({"kind":"function","name":"quote","params":params,"body":body,"result":result,"returns":ty});
    let target = seed.insert(implementation(&[order.clone(), worker.clone()]));
    seed.insert(json!({"kind":"module","name":"service","functions":[target],"exports":[target]}));
    seed.ok(json!({"op":"commit"}));
    seed.close();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let condition = |fields: Value| {
        json!({"op":"insert","node":{"kind":"requirement","targets":[target],"retained":true,
            "statement":"Price depends only on the order","postcondition":fields}})
    };
    let (error, accepted) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            condition(json!({"determined_by":[order],"field":price}))
        ]}),
    );
    assert!(!error, "{accepted}");
    let check = accepted["inserted"][0]["id"].clone();
    assert_eq!(accepted["verified_postconditions"], json!([check]));
    let (error, reordered) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"replace","id":target,"node":implementation(&[worker.clone(),order.clone()])}
        ]}),
    );
    assert!(!error, "{reordered}");
    assert_eq!(reordered["verified_postconditions"], json!([check]));

    let committed = std::fs::read(&path).unwrap();
    let (error, entire_record) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"verify":true,"edits":[
            condition(json!({"determined_by":[order]}))
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&entire_record, "postcondition_failed"),
        "{entire_record}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), committed);

    let (error, overview) = tool(&mut mcp, "overview", json!({}));
    assert!(!error, "{overview}");
    let new_worker_input = overview["next_id"].as_u64().unwrap();
    let order_value = new_worker_input + 1;
    let new_worker_value = new_worker_input + 2;
    let (error, changed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"parameter","name":"phase","ty":"i32"}},
            {"op":"insert","node":{"kind":"read","binding":order}},
            {"op":"insert","node":{"kind":"read","binding":new_worker_input}},
            {"op":"replace","id":target,"node":implementation(&[worker,order,json!(new_worker_input)])},
            {"op":"replace","id":cost,"node":{
                "kind":"binary","op":"add","left":order_value,"right":new_worker_value
            }}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&changed, "postcondition_failed"),
        "{changed}"
    );
    let witness = &changed["diagnostics"][0]["postcondition"];
    assert_eq!(witness["requirement"], check);
    assert_eq!(witness["inputs"][1], witness["comparison"]["inputs"][1]);
    assert_ne!(witness["inputs"][2], witness["comparison"]["inputs"][2]);
    assert_ne!(witness["result"], witness["comparison"]["result"]);
    assert_eq!(std::fs::read(&path).unwrap(), committed);
}

#[test]
fn a_linked_module_keeps_its_exported_result_condition_during_updates() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("collect.spg.json");
    let write_component = |file: &str, component: &Value| {
        let bytes = serde_json::to_vec(component).unwrap();
        std::fs::write(dir.path().join(file), &bytes).unwrap();
        json!({"component":file,"sha256":super::super::sha256(&bytes)})
    };
    let base = json!({"format":1,"nodes":{
        "10":{"kind":"module","name":"fees","functions":[20],"exports":[20],"contracts":[50]},
        "20":{"kind":"function","name":"quote","params":[21,22,23],"body":30,"result":40,"returns":"i32"},
        "21":{"kind":"parameter","name":"order","ty":"i32"},
        "22":{"kind":"parameter","name":"worker","ty":"i32"},
        "23":{"kind":"parameter","name":"region","ty":"i32"},
        "30":{"kind":"block","statements":[]},
        "40":{"kind":"read","binding":21},
        "50":{"kind":"requirement","targets":[20],"retained":true,
            "statement":"Quote depends only on the order and region","postcondition":{"determined_by":[21,23]},
            "inputs":[7,13,3],"expected_result":7,"allowed_file_effects":[]}
    }});
    let previous = write_component("fees-approved.component.json", &base);
    let mut faulty = base.clone();
    faulty["nodes"]["40"]["binding"] = json!(22);
    let faulty = write_component("fees-faulty.component.json", &faulty);
    let mut compatible = base.clone();
    compatible["nodes"]["20"]["result"] = json!(43);
    compatible["nodes"]["41"] = json!({"kind":"i32","value":0});
    compatible["nodes"]["43"] = json!({"kind":"binary","op":"add","left":40,"right":41});
    compatible["nodes"]["50"]["postcondition"]["determined_by"] = json!([23, 21]);
    let compatible = write_component("fees-compatible.component.json", &compatible);
    let mut dropped = base;
    dropped["nodes"]["10"]["contracts"] = json!([]);
    let dropped = write_component("fees-without-contract.component.json", &dropped);
    write_component(
        "collect.component.json",
        &json!({"format":1,"dependencies":[{
            "module":"fees","source":previous,
            "bindings":{"100":{"kind":"function","name":"quote"}}
        }],"entry":1,"nodes":{
            "1":{"kind":"function","name":"collect","params":[],"body":2,"result":3,"returns":"i32"},
            "2":{"kind":"block","statements":[]},
            "3":{"kind":"call","function":100,"args":[4,5,7]},
            "4":{"kind":"i32","value":7},
            "5":{"kind":"i32","value":7},
            "6":{"kind":"requirement","targets":[1],"retained":true,"statement":"Collect using the default worker","exit_code":7},
            "7":{"kind":"i32","value":3}
        }}),
    );
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, assembled) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"verify":true,"edits":[
            {"op":"assemble_component","component":"collect.component.json"}
        ]}),
    );
    assert!(!error, "{assembled}");
    assert_eq!(
        assembled["verified_postconditions"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        assembled["verified_requirements"].as_array().unwrap().len(),
        1
    );
    let postconditions = assembled["verified_postconditions"].clone();
    let committed = std::fs::read(&path).unwrap();
    let graph: Value = serde_json::from_slice(&committed).unwrap();
    let contract = &graph["nodes"][postconditions[0].as_u64().unwrap().to_string()];
    assert!(contract["allowed_file_effects"].is_null(), "{contract}");
    for (component, diagnostic) in [
        (faulty, "postcondition_failed"),
        (dropped, "module_contract_changed"),
    ] {
        let (error, release) = tool(
            &mut mcp,
            "deliver",
            json!({
                "revision":1,"output":"unapproved","edits":[
                    {"op":"update_module","module":"fees","from":previous,"to":component}
                ]
            }),
        );
        assert!(
            error && super::super::diagnostic(&release, diagnostic),
            "{release}"
        );
        assert!(!dir.path().join("unapproved").exists());
        assert_eq!(std::fs::read(&path).unwrap(), committed);
    }
    let (error, release) = tool(
        &mut mcp,
        "deliver",
        json!({"revision":1,"output":"collect","edits":[
            {"op":"update_module","module":"fees","from":previous,"to":compatible}
        ]}),
    );
    assert!(!error, "{release}");
    assert_eq!(release["verified_postconditions"], postconditions);
    let run = std::process::Command::new(dir.path().join("collect"))
        .status()
        .unwrap();
    assert_eq!(run.code(), Some(7));
}

#[test]
fn a_proven_field_determination_can_support_callers_without_covering_other_fields() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("billing.spg.json");
    let mut component: Value = serde_json::from_str(r#"{"format":1,"nodes":{
        "1":{"kind":"module","name":"quote","functions":[10,20,30,60,70],"exports":[10,20,30,60,70],"contracts":[48,49,50,51]},
        "2":{"kind":"record_type","name":"quote","fields":[3,4]},
        "3":{"kind":"record_field","name":"price","ty":"i32"},
        "4":{"kind":"record_field","name":"worker","ty":"i32"},
        "10":{"kind":"function","name":"quote","params":[11,12,17],"body":13,"result":14,"returns":{"record":2}},
        "11":{"kind":"parameter","name":"order","ty":"i32"},
        "12":{"kind":"parameter","name":"worker","ty":"i32"},
        "13":{"kind":"block","statements":[]},
        "14":{"kind":"record_value","record":2,"fields":[{"field":3,"value":15},{"field":4,"value":16}]},
        "15":{"kind":"read","binding":11},
        "16":{"kind":"read","binding":12},
        "17":{"kind":"parameter","name":"region","ty":"i32"},
        "20":{"kind":"function","name":"price","params":[21,22,28],"body":23,"result":80,"returns":"i32"},
        "21":{"kind":"parameter","name":"order","ty":"i32"},
        "22":{"kind":"parameter","name":"worker","ty":"i32"},
        "23":{"kind":"block","statements":[]},
        "24":{"kind":"record_get","value":25,"field":3},
        "25":{"kind":"call","function":10,"args":[26,27,29]},
        "26":{"kind":"read","binding":21},
        "27":{"kind":"read","binding":22},
        "28":{"kind":"parameter","name":"region","ty":"i32"},
        "29":{"kind":"read","binding":28},
        "30":{"kind":"function","name":"audit","params":[31,32,37],"body":33,"result":34,"returns":{"record":2}},
        "31":{"kind":"parameter","name":"order","ty":"i32"},
        "32":{"kind":"parameter","name":"worker","ty":"i32"},
        "33":{"kind":"block","statements":[]},
        "34":{"kind":"call","function":10,"args":[35,36,38]},
        "35":{"kind":"read","binding":31},
        "36":{"kind":"read","binding":32},
        "37":{"kind":"parameter","name":"region","ty":"i32"},
        "38":{"kind":"read","binding":37},
        "5":{"kind":"requirement","targets":[20],"retained":true,"statement":"Total depends only on the order",
              "postcondition":{"determined_by":[21]}},
        "48":{"kind":"requirement","targets":[70],"retained":true,"statement":"The rounded adjustment is constant",
              "postcondition":{"determined_by":[]}},
        "49":{"kind":"requirement","targets":[10],"retained":true,"statement":"Price depends on order and worker",
              "postcondition":{"determined_by":[11,12],"field":3}},
        "50":{"kind":"requirement","targets":[10],"retained":true,"statement":"Price depends on order and region",
              "postcondition":{"determined_by":[11,17],"field":3}},
        "51":{"kind":"requirement","targets":[60],"retained":true,"statement":"Correction depends on its first input",
              "postcondition":{"determined_by":[61]}},
        "52":{"kind":"requirement","targets":[30],"retained":true,"statement":"Audit ignores the worker",
              "postcondition":{"determined_by":[31]}},
        "60":{"kind":"function","name":"correction","params":[61,62],"body":63,"result":67,"returns":"i32"},
        "61":{"kind":"parameter","name":"worker","ty":"i32"},
        "62":{"kind":"parameter","name":"region","ty":"i32"},
        "63":{"kind":"block","statements":[]},
        "64":{"kind":"binary","op":"bit_and","left":65,"right":66},
        "65":{"kind":"read","binding":61},
        "66":{"kind":"i32","value":-2147483648},
        "67":{"kind":"binary","op":"add","left":64,"right":68},
        "68":{"kind":"call","function":70,"args":[69]},
        "69":{"kind":"read","binding":62},
        "70":{"kind":"function","name":"rounding_adjustment","params":[71],"body":72,"result":73,"returns":"i32"},
        "71":{"kind":"parameter","name":"region","ty":"i32"},
        "72":{"kind":"block","statements":[]},
        "73":{"kind":"i32","value":0},
        "80":{"kind":"binary","op":"add","left":24,"right":81},
        "81":{"kind":"call","function":60,"args":[82,85]},
        "82":{"kind":"binary","op":"bit_and","left":83,"right":84},
        "83":{"kind":"read","binding":22},
        "84":{"kind":"i32","value":2147483647},
        "85":{"kind":"read","binding":28}
    }}"#).unwrap();
    // Each routine fits the lowering depth. Inlining the quote into the caller exceeds it.
    const ADDITIONS_PER_FUNCTION: usize = 36;
    let mut fresh = 100;
    for base in [15, 80] {
        let mut expression = base;
        for _ in 0..ADDITIONS_PER_FUNCTION {
            component["nodes"][fresh.to_string()] = json!({"kind":"i32","value":0});
            component["nodes"][(fresh + 1).to_string()] = json!({
                "kind":"binary","op":"add","left":expression,"right":fresh
            });
            expression = fresh + 1;
            fresh += 2;
        }
        if base == 15 {
            component["nodes"]["14"]["fields"][0]["value"] = json!(expression);
        } else {
            component["nodes"]["20"]["result"] = json!(expression);
        }
    }
    // Correction only stays smaller than quote if its proved callee stays abstract.
    let mut rounding_steps = Vec::new();
    for step in 0..2 * ADDITIONS_PER_FUNCTION {
        component["nodes"][fresh.to_string()] = json!({"kind":"i32","value":0});
        component["nodes"][(fresh + 1).to_string()] = json!({
            "kind":"let","name":format!("rounding_step_{step}"),"ty":"i32","value":fresh
        });
        rounding_steps.push(fresh + 1);
        fresh += 2;
    }
    component["nodes"]["72"]["statements"] = json!(rounding_steps);
    std::fs::write(
        dir.path().join("billing.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, assembled) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"billing.component.json","symbols":[12,15]}
        ]}),
    );
    assert!(!error, "{assembled}");
    let (error, report) = tool(&mut mcp, "verify", json!({}));
    assert!(!error, "{report}");
    let proofs = report["postconditions"].as_array().unwrap();
    assert_eq!(proofs[0]["status"], "satisfied");
    assert_eq!(proofs[1]["status"], "satisfied");
    assert_eq!(proofs[2]["status"], "satisfied");
    assert_eq!(proofs[3]["status"], "satisfied");
    assert_eq!(proofs[4]["status"], "satisfied");
    assert_eq!(
        proofs[0]["composed_from"],
        json!([
            proofs[1]["requirement"],
            proofs[2]["requirement"],
            proofs[3]["requirement"]
        ])
    );
    assert_eq!(proofs[5]["status"], "violated");
    assert!(proofs[5]["composed_from"].is_null());
    let committed = std::fs::read(&path).unwrap();
    let (error, rejected) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":assembled["refactorings"][0]["assembled_component"]["symbols"]["15"],
             "node":{"kind":"read","binding":assembled["refactorings"][0]["assembled_component"]["symbols"]["12"]}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&rejected, "postcondition_unresolved"),
        "{rejected}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), committed);
}

#[test]
fn a_retained_record_frame_protects_fields_added_after_it_was_approved() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("policy.spg.json");
    let component = json!({"format":1,"nodes":{
        "1":{"kind":"module","name":"policies","functions":[6],"exports":[6]},
        "2":{"kind":"record_type","name":"policy","fields":[3,4]},
        "3":{"kind":"record_field","name":"days_retained","ty":"i32"},
        "4":{"kind":"record_field","name":"period_seconds","ty":"i32"},
        "6":{"kind":"function","name":"amend","params":[7,8],"body":9,"result":10,"returns":{"record":2}},
        "7":{"kind":"parameter","name":"baseline","ty":{"record":2}},
        "8":{"kind":"parameter","name":"days","ty":"i32"},
        "9":{"kind":"block","statements":[]},
        "10":{"kind":"record_update","record":2,"base":11,"fields":[{"field":3,"value":12}]},
        "11":{"kind":"read","binding":7},
        "12":{"kind":"read","binding":8},
        "15":{"kind":"requirement","targets":[6],"retained":true,
            "statement":"An amendment can change only retention days",
            "postcondition":{"keeps_fields":{"from":7,"except":[3]}}}
    }});
    std::fs::write(
        dir.path().join("policy.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, first) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"verify":true,"edits":[
            {"op":"assemble_component","component":"policy.component.json","symbols":[2,3,4,10,11,12,15]}
        ]}),
    );
    assert!(!error, "{first}");
    let symbols = &first["refactorings"][0]["assembled_component"]["symbols"];
    let checks = json!([symbols["15"]]);
    assert_eq!(first["verified_postconditions"], checks);
    let (error, overview) = tool(&mut mcp, "overview", json!({}));
    assert!(!error, "{overview}");
    let new_field = overview["next_id"].as_u64().unwrap();
    let (error, evolved) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"record_field","name":"calibration","ty":"f64"}},
            {"op":"replace","id":symbols["2"],"node":{
                "kind":"record_type","name":"policy","fields":[new_field,symbols["3"],symbols["4"]]
            }}
        ]}),
    );
    assert!(!error, "{evolved}");
    assert_eq!(evolved["verified_postconditions"], checks);
    let committed = std::fs::read(&path).unwrap();
    let (error, overview) = tool(&mut mcp, "overview", json!({}));
    assert!(!error, "{overview}");
    let new_value = overview["next_id"].as_u64().unwrap();
    let nan = json!({"bits":"9221120237041090737"});
    let (error, changed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"f64","value":nan}},
            {"op":"replace","id":symbols["10"],"node":{
                "kind":"record_update","record":symbols["2"],"base":symbols["11"],
                "fields":[{"field":symbols["3"],"value":symbols["12"]},{"field":new_field,"value":new_value}]
            }}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&changed, "postcondition_failed"),
        "{changed}"
    );
    let proof = &changed["diagnostics"][0]["postcondition"];
    assert_eq!(proof["requirement"], symbols["15"]);
    let field = new_field.to_string();
    assert_ne!(
        proof["inputs"][0]["fields"][&field],
        proof["result"]["fields"][&field]
    );
    assert_eq!(proof["result"]["fields"][&field], json!({"f64":nan}));
    assert_eq!(std::fs::read(&path).unwrap(), committed);
}

#[test]
fn a_defaulted_record_extension_keeps_old_constructors_examples_and_public_contracts() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("policy.spg.json");
    let write_component = |file: &str, component: &Value| {
        let bytes = serde_json::to_vec(component).unwrap();
        std::fs::write(dir.path().join(file), &bytes).unwrap();
        json!({"component":file,"sha256":super::super::sha256(&bytes)})
    };
    let base = json!({"format":1,"nodes":{
        "1":{"kind":"module","name":"policies","functions":[6],"exports":[6],"contracts":[15]},
        "2":{"kind":"record_type","name":"policy","fields":[3,4]},
        "3":{"kind":"record_field","name":"days_retained","ty":"i32"},
        "4":{"kind":"record_field","name":"period_seconds","ty":"i32"},
        "6":{"kind":"function","name":"amend","params":[7,8],"body":9,"result":10,"returns":{"record":2}},
        "7":{"kind":"parameter","name":"baseline","ty":{"record":2}},
        "8":{"kind":"parameter","name":"days","ty":"i32"},
        "9":{"kind":"block","statements":[]},
        "10":{"kind":"record_update","record":2,"base":11,"fields":[{"field":3,"value":12}]},
        "11":{"kind":"read","binding":7},
        "12":{"kind":"read","binding":8},
        "15":{"kind":"requirement","targets":[6],"retained":true,
            "statement":"An amendment can change only retention days",
            "postcondition":{"keeps_fields":{"from":7,"except":[3]}}}
    }});
    let prior = write_component("prior.component.json", &base);
    let mut evolved = base;
    evolved["nodes"]["2"]["fields"] = json!([3, 4, 5]);
    evolved["nodes"]["5"] = json!({"kind":"record_field","name":"quota","ty":"i32"});
    let required = write_component("required.component.json", &evolved);
    evolved["nodes"]["5"]["default"] = json!(500);
    let with_default = write_component("evolved.component.json", &evolved);
    evolved["nodes"]["10"]["fields"]
        .as_array_mut()
        .unwrap()
        .push(json!({"field":5,"value":16}));
    evolved["nodes"]["16"] = json!({"kind":"i32","value":500});
    let faulty = write_component("faulty.component.json", &evolved);

    write_component(
        "application.component.json",
        &json!({"format":1,"entry":1,"dependencies":[{
            "module":"policies","source":prior,"bindings":{
                "100":{"kind":"return_record","function":"amend"},
                "101":{"kind":"return_field","function":"amend","name":"days_retained"},
                "102":{"kind":"return_field","function":"amend","name":"period_seconds"},
                "103":{"kind":"function","name":"amend"}
            }
        }],"nodes":{
            "1":{"kind":"function","name":"check","params":[],"body":2,"result":3,"returns":"i32"},
            "2":{"kind":"block","statements":[]},
            "3":{"kind":"record_get","value":4,"field":102},
            "4":{"kind":"call","function":103,"args":[5,6]},
            "5":{"kind":"record_value","record":100,"fields":[{"field":101,"value":7},{"field":102,"value":8}]},
            "6":{"kind":"i32","value":30},
            "7":{"kind":"i32","value":15},
            "8":{"kind":"i32","value":90},
            "9":{"kind":"requirement","targets":[1],"retained":true,"statement":"The entry reports the original period","exit_code":90},
            "10":{"kind":"requirement","targets":[103],"retained":true,"statement":"An older caller passes both original fields",
                "inputs":[{"record":100,"fields":{"101":15,"102":90}},30],
                "expected_result":{"record":100,"fields":{"101":30,"102":90}}}
        }}),
    );
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, assembled) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"verify":true,"edits":[
            {"op":"assemble_component","component":"application.component.json"}
        ]}),
    );
    assert!(!error, "{assembled}");
    let before = std::fs::read(&path).unwrap();

    for (to, code) in [
        (required, "module_api_changed"),
        (faulty, "postcondition_failed"),
    ] {
        let (error, rejected) = tool(
            &mut mcp,
            "deliver",
            json!({"revision":1,"output":"refused","edits":[
                {"op":"update_module","module":"policies","from":prior,"to":to}
            ]}),
        );
        assert!(
            error && super::super::diagnostic(&rejected, code),
            "{rejected}"
        );
        assert!(!dir.path().join("refused").exists());
        assert_eq!(std::fs::read(&path).unwrap(), before);
    }

    let (error, published) = tool(
        &mut mcp,
        "deliver",
        json!({"revision":1,"output":"updated","edits":[
            {"op":"update_module","module":"policies","from":prior,"to":with_default}
        ]}),
    );
    assert!(!error, "{published}");
    assert_eq!(
        assembled["verified_postconditions"],
        published["verified_postconditions"]
    );
    assert_eq!(
        assembled["verified_requirements"],
        published["verified_requirements"]
    );
    let child = Command::new(dir.path().join("updated")).status().unwrap();
    assert_eq!(child.code(), Some(90));
}

#[test]
fn a_pinned_predicate_travels_with_a_module_without_git_history() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let provider = dir.path().join("provider.spg.json");
    let mut author = Session::open(&provider);
    author.ok(json!({"op":"begin","revision":0}));
    let amount = parameter(&mut author, "amount");
    let factor = integer(&mut author, 1000);
    let value = read(&mut author, &amount);
    let converted =
        author.insert(json!({"kind":"binary","op":"multiply","left":value,"right":factor}));
    let convert = function(&mut author, "millis", &[amount], &converted, "i32");
    let library = author
        .insert(json!({"kind":"module","name":"time","functions":[convert],"exports":[convert]}));

    let amount = parameter(&mut author, "amount");
    let result = parameter(&mut author, "result");
    let declared_scale = integer(&mut author, 1000);
    let original = read(&mut author, &amount);
    let expected = author
        .insert(json!({"kind":"binary","op":"multiply","left":original,"right":declared_scale}));
    let actual = read(&mut author, &result);
    let comparison =
        author.insert(json!({"kind":"binary","op":"equal","left":actual,"right":expected}));
    let predicate = function(
        &mut author,
        "matches_unit",
        &[amount, result],
        &comparison,
        "bool",
    );
    author.insert(json!({"kind":"module","name":"time_contract","functions":[predicate],"exports":[predicate]}));
    author.ok(json!({"op":"commit"}));
    drop(author);

    let mut mcp = Session::open_as("mcp", &provider);
    initialize(&mut mcp, "2025-11-25");
    let (error, pin) = tool(
        &mut mcp,
        "overview",
        json!({"view":"predicate_pin","function":predicate}),
    );
    assert!(!error, "{pin}");
    let next = pin["next_id"].clone();
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"requirement","targets":[convert],"retained":true,
                "statement":"Convert to the published unit","postcondition":pin["postcondition"]}},
            {"op":"replace","id":library,"node":{"kind":"module","name":"time","functions":[convert],
                "exports":[convert],"contracts":[next]}}
        ]}),
    );
    assert!(!error, "{receipt}");
    assert_eq!(receipt["verified_postconditions"], json!([next]));
    let before = std::fs::read(&provider).unwrap();
    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":declared_scale,"node":{"kind":"i32","value":1}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&receipt, "pinned_predicate_changed"),
        "{receipt}"
    );
    assert_eq!(std::fs::read(&provider).unwrap(), before);

    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"set_requirement_retained","id":next,"retained":false},
            {"op":"replace","id":next,"node":{"kind":"requirement","targets":[convert],"retained":true,
                "statement":"Use a weaker condition","postcondition":{"determined_by":[]}}},
            {"op":"replace","id":factor,"node":{"kind":"i32","value":0}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&receipt, "postcondition_requirement_changed"),
        "{receipt}"
    );
    assert_eq!(std::fs::read(&provider).unwrap(), before);

    let (error, receipt) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":library,"node":{"kind":"module","name":"time","functions":[convert],"exports":[convert]}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&receipt, "module_contract_changed"),
        "{receipt}"
    );
    assert_eq!(std::fs::read(&provider).unwrap(), before);

    let path = dir.path().join("consumer.spg.json");
    let mut consumer = Session::open_as("mcp", &path);
    initialize(&mut consumer, "2025-11-25");
    let (error, receipt) = tool(
        &mut consumer,
        "apply",
        json!({"revision":0,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"module","name":"consumer","functions":[],"exports":[]}},
            {"op":"import_module","module":"time","snapshot":"provider.spg.json","sha256":super::super::sha256(&before)}
        ]}),
    );
    assert!(!error, "{receipt}");
    let contract = receipt["verified_postconditions"][0].to_string();
    let saved = std::fs::read(&path).unwrap();
    let graph: Value = serde_json::from_slice(&saved).unwrap();
    let imported = &graph["nodes"][&contract]["postcondition"]["pinned_predicate"];
    assert_ne!(imported["function"], predicate);
    assert_eq!(
        imported["sha256"],
        pin["postcondition"]["pinned_predicate"]["sha256"]
    );
    let module = receipt["refactorings"][0]["imported_module"]["module"].clone();
    let mut broken = graph["nodes"][module.to_string()].clone();
    broken["contracts"] = json!([99999]);
    std::fs::write(
        dir.path().join("bind.component.json"),
        serde_json::to_vec(&json!({
            "format":1,"dependencies":[{"module":"time","source":{
                "snapshot":"provider.spg.json","sha256":super::super::sha256(&before)
            },"bindings":{}}],"nodes":{}
        }))
        .unwrap(),
    )
    .unwrap();
    let (error, diagnosis) = tool(
        &mut consumer,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"replace","id":module,"node":broken},
            {"op":"assemble_component","component":"bind.component.json"}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&diagnosis, "module_base_mismatch"),
        "{diagnosis}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);
    let local = receipt["refactorings"][0]["imported_module"]["exports"]["millis"].to_string();
    let computation = graph["nodes"][local]["result"].to_string();
    let factor = &graph["nodes"][computation]["right"];
    let (error, receipt) = tool(
        &mut consumer,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"replace","id":factor,"node":{"kind":"i32","value":1}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&receipt, "postcondition_failed"),
        "{receipt}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);
}

#[test]
fn a_pinned_predicate_can_observe_selected_fields_across_a_layout_extension() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let definition = json!({"format":1,"nodes":{
        "1":{"kind":"record_type","name":"quantity","fields":[2]},
        "2":{"kind":"record_field","name":"raw","ty":"i32"},
        "3":{"kind":"record_type","name":"report","fields":[4,5]},
        "4":{"kind":"record_field","name":"converted","ty":"i32"},
        "5":{"kind":"record_field","name":"version","ty":"i32"},
        "10":{"kind":"function","name":"convert","params":[11],"body":12,"result":13,"returns":{"record":3}},
        "11":{"kind":"parameter","name":"input","ty":{"record":1}},
        "12":{"kind":"block","statements":[]},
        "13":{"kind":"record_value","record":3,"fields":[{"field":4,"value":14},{"field":5,"value":18}]},
        "14":{"kind":"binary","op":"multiply","left":15,"right":17},
        "15":{"kind":"record_get","value":16,"field":2},
        "16":{"kind":"read","binding":11},
        "17":{"kind":"i32","value":3},
        "18":{"kind":"i32","value":5},
        "20":{"kind":"function","name":"observes_scale","params":[21,22],"body":23,"result":24,"returns":"bool"},
        "21":{"kind":"parameter","name":"raw","ty":"i32"},
        "22":{"kind":"parameter","name":"converted","ty":"i32"},
        "23":{"kind":"block","statements":[]},
        "24":{"kind":"binary","op":"equal","left":25,"right":26},
        "25":{"kind":"read","binding":22},
        "26":{"kind":"binary","op":"multiply","left":27,"right":28},
        "27":{"kind":"read","binding":21},
        "28":{"kind":"i32","value":3},
        "30":{"kind":"module","name":"convert","functions":[10],"exports":[10],"records":[1,3]},
        "40":{"kind":"module","name":"rule","functions":[20],"exports":[20]}
    }});
    std::fs::write(
        dir.path().join("quantity.component.json"),
        serde_json::to_vec(&definition).unwrap(),
    )
    .unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, placed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"quantity.component.json","symbols":[1,2,3,4,10,11,17,18,20,30]}
        ]}),
    );
    assert!(!error, "{placed}");
    let symbols = &placed["refactorings"][0]["assembled_component"]["symbols"];
    let (error, approval) = tool(
        &mut mcp,
        "overview",
        json!({"view":"predicate_pin","function":symbols["20"]}),
    );
    assert!(!error, "{approval}");
    let requirement = approval["next_id"].clone();
    let mut condition = approval["postcondition"].clone();
    condition["observes"] = json!([
        {"source":"input","parameter":symbols["11"],"field":symbols["2"]},
        {"source":"result","field":symbols["4"]}
    ]);
    let (error, saved) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"requirement","targets":[symbols["10"]],"retained":true,
                "statement":"The selected result is three times the selected input","postcondition":condition}},
            {"op":"replace","id":symbols["30"],"node":{"kind":"module","name":"convert","functions":[symbols["10"]],
                "exports":[symbols["10"]],"records":[symbols["1"],symbols["3"]],"contracts":[requirement]}}
        ]}),
    );
    assert!(!error, "{saved}");
    let graph: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    let new = graph["next_id"].clone();
    let (error, changed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"insert","node":{"kind":"record_field","name":"epoch","ty":"i32","default":0}},
            {"op":"replace","id":symbols["1"],"node":{"kind":"record_type","name":"quantity","fields":[symbols["2"],new]}},
            {"op":"replace","id":symbols["18"],"node":{"kind":"i32","value":6}}
        ]}),
    );
    assert!(!error, "{changed}");
    assert_eq!(changed["verified_postconditions"], json!([requirement]));
    let before = std::fs::read(&path).unwrap();
    let (error, diagnosis) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"verify":true,"edits":[
            {"op":"replace","id":symbols["17"],"node":{"kind":"i32","value":4}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&diagnosis, "postcondition_failed"),
        "{diagnosis}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), before);
}

#[test]
fn a_pinned_equation_and_frame_can_complete_a_record_update() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let definition = json!({"format":1,"nodes":{
        "1":{"kind":"record_type","name":"profile","fields":[2,3]},
        "2":{"kind":"record_field","name":"days","ty":"i32"},
        "3":{"kind":"record_field","name":"limit","ty":"i32"},
        "10":{"kind":"function","name":"amend","params":[11,12],"body":13,"result":14,"returns":{"record":1}},
        "11":{"kind":"parameter","name":"profile","ty":{"record":1}},
        "12":{"kind":"parameter","name":"increase","ty":"i32"},
        "13":{"kind":"block","statements":[15]},
        "14":{"kind":"hole","ty":{"record":1}},
        "15":{"kind":"let","name":"prior","ty":"i32","value":16},
        "16":{"kind":"i32","value":2},
        "20":{"kind":"function","name":"retention","params":[21,22],"body":23,"result":24,"returns":"i32"},
        "21":{"kind":"parameter","name":"days","ty":"i32"},
        "22":{"kind":"parameter","name":"increase","ty":"i32"},
        "23":{"kind":"block","statements":[]},
        "24":{"kind":"binary","op":"subtract","left":25,"right":26},
        "25":{"kind":"read","binding":21},
        "26":{"kind":"read","binding":22},
        "30":{"kind":"function","name":"valid","params":[31,32,33],"body":34,"result":35,"returns":"bool"},
        "31":{"kind":"parameter","name":"new_days","ty":"i32"},
        "32":{"kind":"parameter","name":"increase","ty":"i32"},
        "33":{"kind":"parameter","name":"old_days","ty":"i32"},
        "34":{"kind":"block","statements":[]},
        "35":{"kind":"binary","op":"equal","left":36,"right":37},
        "36":{"kind":"read","binding":31},
        "37":{"kind":"call","function":20,"args":[{"parameter":22,"value":38},{"parameter":21,"value":39}]},
        "38":{"kind":"read","binding":32},
        "39":{"kind":"read","binding":33},
        "40":{"kind":"module","name":"profiles","functions":[10,20,30],"exports":[10,30]}
    }});
    let file = dir.path().join("profile.component.json");
    std::fs::write(&file, serde_json::to_vec(&definition).unwrap()).unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, placed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
        {"op":"assemble_component","component":"profile.component.json","symbols":[1,2,3,10,11,12,13,14,20,30]}
        ]}),
    );
    assert!(!error, "{placed}");
    let symbols = &placed["refactorings"][0]["assembled_component"]["symbols"];
    let (error, approval) = tool(
        &mut mcp,
        "overview",
        json!({"view":"predicate_pin","function":symbols["30"]}),
    );
    assert!(!error, "{approval}");
    let equation = approval["next_id"].as_u64().unwrap();
    let frame = equation + 1;
    let saved_example = frame + 1;
    let mut condition = approval["postcondition"].clone();
    condition["observes"] = json!([
        {"source":"result","field":symbols["2"]},
        {"source":"input","parameter":symbols["12"]},
        {"source":"input","parameter":symbols["11"],"field":symbols["2"]}
    ]);
    let (error, staged) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"insert","node":{"kind":"requirement","targets":[symbols["10"]],"retained":true,
                "statement":"The days field uses the retained calculation","postcondition":condition}},
            {"op":"insert","node":{"kind":"requirement","targets":[symbols["10"]],"retained":true,
                "statement":"Keep the rest of the profile","postcondition":{"keeps_fields":{"from":symbols["11"],"except":[symbols["2"]]}}}},
            {"op":"insert","node":{"kind":"requirement","targets":[symbols["10"]],"retained":true,
                "statement":"Amend a normal profile","inputs":[{"record":symbols["1"],"fields":{(symbols["2"].to_string()):10,(symbols["3"].to_string()):23}},3],
                "expected_result":{"record":symbols["1"],"fields":{(symbols["2"].to_string()):7,(symbols["3"].to_string()):23}}}}
        ]}),
    );
    assert!(!error, "{staged}");
    let staged_snapshot = std::fs::read(&path).unwrap();
    let mut raw = Session::open(&path);
    raw.ok(json!({"op":"begin","revision":2}));
    raw.insert(json!({"kind":"requirement","targets":[symbols["10"]],"retained":true,
        "statement":"This second observation disagrees with the equation",
        "inputs":[{"record":symbols["1"],"fields":{(symbols["2"].to_string()):19,(symbols["3"].to_string()):23}},4],
        "expected_result":{"record":symbols["1"],"fields":{(symbols["2"].to_string()):99}}}));
    raw.ok(json!({"op":"complete_pinned_result","requirement":equation}));
    let failure = raw.ask(json!({"op":"commit"}));
    assert!(
        failure["diagnostics"].is_array()
            && super::super::diagnostic(&failure, "function_example_failed"),
        "{failure}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), staged_snapshot);
    raw.ok(json!({"op":"rollback"}));
    drop(raw);

    let (error, completed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"complete_pinned_result","requirement":equation}
        ]}),
    );
    assert!(!error, "{completed}");
    assert_eq!(completed["verified_requirements"], json!([saved_example]));
    assert_eq!(
        completed["verified_postconditions"],
        json!([equation, frame])
    );
    assert_eq!(
        completed["refactorings"][0]["completed_pinned_result"]["calculation"],
        symbols["20"]
    );
    let graph: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert_eq!(
        graph["nodes"][symbols["14"].to_string()]["kind"],
        "record_update"
    );
    let before = std::fs::read(&path).unwrap();
    let (error, refused) = tool(
        &mut mcp,
        "apply",
        json!({"revision":3,"edits":[
            {"op":"complete_pinned_result","requirement":equation}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&refused, "pinned_result_target_not_empty"),
        "{refused}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), before);
}

#[test]
fn a_module_equation_completes_exports_by_role_and_checks_future_exports() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let source = json!({"format":1,"nodes":{
        "1":{"kind":"parameter_role","key":"quantity.amount","name":"amount","ty":"i32"},
        "2":{"kind":"module","name":"readers","functions":[10,20,30],"exports":[10,20]},
        "10":{"kind":"function","name":"read_left","params":[11,12],"body":13,"result":14,"returns":"i32"},
        "11":{"kind":"parameter","name":"count","ty":"i32","role":1},
        "12":{"kind":"parameter","name":"tracking","ty":"i32"},
        "13":{"kind":"block","statements":[]},
        "14":{"kind":"hole","ty":"i32"},
        "20":{"kind":"function","name":"read_right","params":[21,22],"body":23,"result":24,"returns":"i32"},
        "21":{"kind":"parameter","name":"tracking","ty":"i32"},
        "22":{"kind":"parameter","name":"records","ty":"i32","role":1},
        "23":{"kind":"block","statements":[]},
        "24":{"kind":"hole","ty":"i32"},
        "30":{"kind":"function","name":"unverified","params":[31,34],"body":32,"result":33,"returns":"i32"},
        "31":{"kind":"parameter","name":"count","ty":"i32","role":1},
        "32":{"kind":"block","statements":[]},
        "33":{"kind":"call","function":49,"args":[35]},
        "34":{"kind":"parameter","name":"tracking","ty":"i32"},
        "35":{"kind":"read","binding":34},
        "40":{"kind":"module","name":"rule","functions":[41,49],"exports":[41,49]},
        "41":{"kind":"function","name":"scaled","params":[42,43],"body":44,"result":45,"returns":"bool"},
        "42":{"kind":"parameter","name":"amount","ty":"i32"},
        "43":{"kind":"parameter","name":"total","ty":"i32"},
        "44":{"kind":"block","statements":[]},
        "45":{"kind":"binary","op":"equal","left":46,"right":47},
        "46":{"kind":"read","binding":43},
        "47":{"kind":"call","function":49,"args":[48]},
        "48":{"kind":"read","binding":42},
        "49":{"kind":"function","name":"scale","params":[50],"body":51,"result":52,"returns":"i32"},
        "50":{"kind":"parameter","name":"quantity","ty":"i32"},
        "51":{"kind":"block","statements":[]},
        "52":{"kind":"binary","op":"multiply","left":53,"right":54},
        "53":{"kind":"read","binding":50},
        "54":{"kind":"i32","value":3}
    }});
    std::fs::write(
        dir.path().join("readers.component.json"),
        serde_json::to_vec(&source).unwrap(),
    )
    .unwrap();
    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, placed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"readers.component.json","symbols":[1,2,10,20,30,41,49]}
        ]}),
    );
    assert!(!error, "{placed}");
    let symbols = &placed["refactorings"][0]["assembled_component"]["symbols"];
    let (error, approval) = tool(
        &mut mcp,
        "overview",
        json!({"view":"predicate_pin","function":symbols["41"]}),
    );
    assert!(!error, "{approval}");
    let requirement = approval["next_id"].clone();
    let mut condition = approval["postcondition"].clone();
    condition["observes"] =
        json!([{"source":"input_role","role":symbols["1"]},{"source":"result"}]);
    let (error, completed) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"insert","node":{"kind":"requirement","retained":true,"targets":[symbols["2"]],
                "statement":"Every reader scales the declared quantity","postcondition":condition}},
            {"op":"replace","id":symbols["2"],"node":{"kind":"module","name":"readers","functions":[symbols["10"],symbols["20"],symbols["30"]],
                "exports":[symbols["10"],symbols["20"]],"contracts":[requirement]}},
            {"op":"insert","node":{"kind":"requirement","retained":true,"targets":[symbols["10"]],
                "statement":"Read an amount first","inputs":[7,17],"expected_result":21}},
            {"op":"insert","node":{"kind":"requirement","retained":true,"targets":[symbols["20"]],
                "statement":"Read an amount second","inputs":[17,7],"expected_result":21}},
            {"op":"complete_pinned_result","requirement":requirement}
        ]}),
    );
    assert!(!error, "{completed}");
    assert_eq!(completed["verified_postconditions"], json!([requirement]));
    assert_eq!(
        completed["verified_requirements"].as_array().unwrap().len(),
        2
    );
    let derived = &completed["refactorings"][0]["completed_pinned_result"];
    assert_eq!(derived["completed_functions"], 2);
    assert_eq!(derived["calculation"], symbols["49"]);
    let without_solver = Command::new(env!("CARGO_BIN_EXE_mizume"))
        .arg("call")
        .arg(&path)
        .args(["verify", "{}"])
        .env("MIZUME_Z3", dir.path().join("solver-missing"))
        .output()
        .unwrap();
    assert!(without_solver.status.success(), "{without_solver:?}");
    let checked: Value = serde_json::from_slice(&without_solver.stdout).unwrap();
    let properties = checked["postconditions"].as_array().unwrap();
    assert_eq!(properties.len(), 2, "{checked}");
    assert!(
        properties
            .iter()
            .all(|check| check["status"] == "satisfied"),
        "{checked}"
    );
    let before = std::fs::read(&path).unwrap();
    let (error, rejected) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"export_function","module":symbols["2"],"function":symbols["30"]}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&rejected, "postcondition_failed"),
        "{rejected}"
    );
    assert_eq!(
        rejected["diagnostics"][0]["postcondition"]["function"],
        symbols["30"]
    );
    assert_eq!(std::fs::read(&path).unwrap(), before);
}

#[test]
fn a_frame_can_construct_every_selected_field_from_approved_equations() {
    if !solver_available() {
        return;
    }
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut edit = Session::open(&path);
    edit.ok(json!({"op":"begin","revision":0}));
    let balance = edit.insert(json!({"kind":"record_field","name":"balance","ty":"i64"}));
    let count = edit.insert(json!({"kind":"record_field","name":"count","ty":"size"}));
    let flagged = edit.insert(json!({"kind":"record_field","name":"flagged","ty":"bool"}));
    let record = edit.insert(json!({"kind":"record_type","name":"ledger",
        "fields":[balance,count,flagged]}));
    let ty = json!({"record":record});
    let previous = edit.insert(json!({"kind":"parameter","name":"previous","ty":ty}));
    let returned = edit.insert(json!({"kind":"hole","ty":ty}));
    let body = empty_block(&mut edit);
    let update = edit.insert(
        json!({"kind":"function","name":"advance","params":[previous],
        "body":body,"result":returned,"returns":ty}),
    );
    let scope = edit.insert(
        json!({"kind":"module","name":"ledgers","functions":[update],
        "exports":[update],"records":[record]}),
    );
    let rules = [
        ("i64", "advance_balance", "i64_add", "i64_equal", &balance),
        ("size", "advance_count", "size_add", "size_equal", &count),
    ]
    .map(|(ty, name, add, equal, field)| {
        let input = edit.insert(json!({"kind":"parameter","name":"previous","ty":ty}));
        let value = read(&mut edit, &input);
        let one = edit.insert(json!({"kind":ty,"value":1}));
        let addition = edit.insert(json!({"kind":"binary","op":add,"left":value,"right":one}));
        let calculation = function(&mut edit, name, &[input], &addition, ty);
        let output = edit.insert(json!({"kind":"parameter","name":"current","ty":ty}));
        let input = edit.insert(json!({"kind":"parameter","name":"past","ty":ty}));
        let past = read(&mut edit, &input);
        let computed = call(&mut edit, &calculation, past);
        let current = read(&mut edit, &output);
        let comparison = edit.insert(json!({"kind":"binary","op":equal,
            "left":current,"right":computed}));
        (
            field,
            function(
                &mut edit,
                &format!("verify_{name}"),
                &[output, input],
                &comparison,
                "bool",
            ),
            calculation,
        )
    });
    let private_input = edit.insert(json!({"kind":"parameter","name":"past","ty":"i64"}));
    let past = read(&mut edit, &private_input);
    let via_public = call(&mut edit, &rules[0].2, past);
    let private = function(
        &mut edit,
        "private_advance",
        &[private_input],
        &via_public,
        "i64",
    );
    let output = edit.insert(json!({"kind":"parameter","name":"current","ty":"i64"}));
    let input = edit.insert(json!({"kind":"parameter","name":"past","ty":"i64"}));
    let past = read(&mut edit, &input);
    let expected = call(&mut edit, &private, past);
    let current = read(&mut edit, &output);
    let same =
        edit.insert(json!({"kind":"binary","op":"i64_equal","left":current,"right":expected}));
    let private_rule = function(&mut edit, "verify_private", &[output, input], &same, "bool");
    edit.insert(
        json!({"kind":"module","name":"rules","functions":[rules[0].1,rules[1].1,private,private_rule],
        "exports":[rules[0].1,rules[1].1,private_rule]}),
    );
    let frame = edit.insert(
        json!({"kind":"requirement","statement":"Keep every other field",
        "retained":true,"targets":[update],"postcondition":{"keeps_fields":{
            "from":previous,"except":[balance,count]}}}),
    );
    let values = |balance_input: Value, count_input| {
        json!({"record":record,"fields":{
            balance.as_u64().unwrap().to_string(): {"i64":balance_input},
            count.as_u64().unwrap().to_string(): {"size":count_input},
            flagged.as_u64().unwrap().to_string(): true
        }})
    };
    edit.insert(
        json!({"kind":"requirement","statement":"Change just the approved fields",
        "targets":[update],"retained":true,"inputs":[values(json!("9223372036854775807"), 8)],
        "expected_result":values(json!("-9223372036854775808"), 9)}),
    );
    edit.ok(json!({"op":"commit"}));
    edit.close();

    let mut mcp = Session::open_as("mcp", &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, blocked) = tool(
        &mut mcp,
        "overview",
        json!({"view":"result_completion","module":scope}),
    );
    assert!(!error, "{blocked}");
    assert_eq!(blocked["blockers"][0]["function"], update);
    let missing: Vec<_> = blocked["blockers"][0]["diagnostics"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| &item["node"])
        .collect();
    assert_eq!(missing, [&balance, &count]);
    let equation = |mcp: &mut Session, field: &Value, predicate: &Value, target: &Value| {
        let (error, approval) = tool(
            mcp,
            "overview",
            json!({
                "view":"predicate_pin","function":predicate
            }),
        );
        assert!(!error, "{approval}");
        let mut condition = approval["postcondition"].clone();
        condition["observes"] = json!([{"source":"result","field":field},
            {"source":"input","parameter":previous,"field":field}]);
        super::super::insert(
            json!({"kind":"requirement","statement":"For each approved field",
            "targets":[target],"retained":true,"postcondition":condition}),
        )
    };
    let equations =
        rules.map(|(field, predicate, _)| equation(&mut mcp, field, &predicate, &scope));
    let private_equation = equation(&mut mcp, &balance, &private_rule, &update);
    let construct = json!({"op":"complete_pinned_result","requirement":frame});
    let saved = std::fs::read(&path).unwrap();
    let (error, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,
        "edits":[private_equation,equations[1],construct]}),
    );
    assert!(
        error && super::super::diagnostic(&result, "pinned_result_field_unresolved"),
        "{result}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);

    let mut contrary = equations[0].clone();
    contrary["node"]["postcondition"]["observes"]
        .as_array_mut()
        .unwrap()
        .swap(0, 1);
    let (error, conflict) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,
        "edits":[equations[0],equations[1],contrary,construct]}),
    );
    assert!(
        error && super::super::diagnostic(&conflict, "postcondition_failed"),
        "{conflict}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);

    let (error, result) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,
        "edits":[private_equation,equations[0],equations[1],construct]}),
    );
    assert!(!error, "{result}");
    assert_eq!(
        result["refactorings"][0]["completed_pinned_result"]["completed_fields"],
        2
    );
    assert_eq!(
        result["verified_postconditions"].as_array().unwrap().len(),
        4
    );
    let snapshot: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    let update = &snapshot["nodes"][returned.as_u64().unwrap().to_string()];
    assert_eq!(update["kind"], "record_update");
    assert_eq!(update["fields"].as_array().unwrap().len(), 2);
    mcp.close();
}

#[test]
fn a_module_frame_constructs_and_checks_each_export_by_record_role() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut definition = json!({"format":1,"nodes":{
        "1":{"kind":"record_type","name":"amount","fields":[2,3]},
        "2":{"kind":"record_field","name":"total","ty":"i64"},
        "3":{"kind":"record_field","name":"marked","ty":"bool"},
        "4":{"kind":"parameter_role","key":"amount.previous","name":"previous","ty":{"record":1}},
        "5":{"kind":"parameter","name":"earlier","ty":{"record":1},"role":4},
        "6":{"kind":"parameter","name":"control","ty":"bool"},
        "7":{"kind":"parameter","name":"latest","ty":{"record":1},"role":4},
        "10":{"kind":"function","name":"first","params":[5],"body":11,"result":12,"returns":{"record":1}},
        "11":{"kind":"block","statements":[]},
        "12":{"kind":"hole","ty":{"record":1}},
        "20":{"kind":"function","name":"second","params":[6,7],"body":21,"result":22,"returns":{"record":1}},
        "21":{"kind":"block","statements":[]},
        "22":{"kind":"hole","ty":{"record":1}},
        "30":{"kind":"module","name":"amounts","functions":[10,20],"exports":[10,20],"records":[1]}
    }});
    let rules = json!({
        "40":{"kind":"function","name":"advance","params":[41],"body":42,"result":43,"returns":"i64"},
        "41":{"kind":"parameter","name":"old","ty":"i64"},
        "42":{"kind":"block","statements":[]},
        "43":{"kind":"binary","op":"i64_add","left":44,"right":45},
        "44":{"kind":"read","binding":41},
        "45":{"kind":"i64","value":1},
        "50":{"kind":"function","name":"check","params":[51,52],"body":53,"result":54,"returns":"bool"},
        "51":{"kind":"parameter","name":"old","ty":"i64"},
        "52":{"kind":"parameter","name":"new","ty":"i64"},
        "53":{"kind":"block","statements":[]},
        "54":{"kind":"binary","op":"i64_equal","left":55,"right":56},
        "55":{"kind":"read","binding":52},
        "56":{"kind":"call","function":40,"args":[57]},
        "57":{"kind":"read","binding":51},
        "60":{"kind":"module","name":"rules","functions":[40,50],"exports":[40,50]},
        "70":{"kind":"requirement","targets":[10],"statement":"First argument is the base","retained":true,
            "inputs":[{"record":1,"fields":{"2":{"i64":5},"3":true}}],
            "expected_result":{"record":1,"fields":{"2":{"i64":6},"3":true}}},
        "71":{"kind":"requirement","targets":[20],"statement":"Second argument is the base","retained":true,
            "inputs":[false,{"record":1,"fields":{"2":{"i64":7},"3":false}}],
            "expected_result":{"record":1,"fields":{"2":{"i64":8},"3":false}}}
    });
    definition["nodes"]
        .as_object_mut()
        .unwrap()
        .extend(rules.as_object().unwrap().clone());
    std::fs::write(
        dir.path().join("amounts.component.json"),
        serde_json::to_vec(&definition).unwrap(),
    )
    .unwrap();
    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env("MIZUME_Z3", dir.path().join("without-solver"));
    let mut mcp = Session::start(&mut process, &["mcp"], &path);
    initialize(&mut mcp, "2025-11-25");
    let (error, placement) = tool(
        &mut mcp,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"assemble_component","component":"amounts.component.json","symbols":[1,2,3,4,7,10,20,30,50]}
        ]}),
    );
    assert!(!error, "{placement}");
    let symbols = &placement["refactorings"][0]["assembled_component"]["symbols"];
    let (error, pin) = tool(
        &mut mcp,
        "overview",
        json!({"view":"predicate_pin","function":symbols["50"]}),
    );
    assert!(!error, "{pin}");
    let frame = pin["next_id"].clone();
    let mut predicate = pin["postcondition"].clone();
    predicate["observes"] = json!([{"source":"input_role","role":symbols["4"],"field":symbols["2"]},
        {"source":"result","field":symbols["2"]}]);
    let (error, complete) = tool(
        &mut mcp,
        "apply",
        json!({"revision":1,"edits":[
            super::super::insert(json!({"kind":"requirement","targets":[symbols["30"]],"retained":true,
                "statement":"Keep the base record except the total","postcondition":{"keeps_fields":{
                    "from":{"role":symbols["4"]},"except":[symbols["2"]]}}})),
            super::super::insert(json!({"kind":"requirement","targets":[symbols["30"]],"retained":true,
                "statement":"Advance each total","postcondition":predicate})),
            super::super::insert(json!({"kind":"requirement","targets":[symbols["20"]],"retained":true,
                "statement":"Also preserve the second export's record outside its declared columns",
                "postcondition":{"keeps_fields":{"from":symbols["7"],"except":[symbols["2"],symbols["3"]]}}})),
            {"op":"replace","id":symbols["30"],"node":{"kind":"module","name":"amounts",
            "functions":[symbols["10"],symbols["20"]],"exports":[symbols["10"],symbols["20"]],
            "records":[symbols["1"]],"contracts":[frame,frame.as_u64().unwrap()+1]}},
            {"op":"complete_pinned_result","module":symbols["30"]}
        ]}),
    );
    assert!(!error, "{complete}");
    let receipt = &complete["refactorings"][0]["completed_pinned_result"];
    assert_eq!(receipt["module"], symbols["30"]);
    assert_eq!(receipt["completed_functions"], 2);
    assert_eq!(
        complete["verified_postconditions"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
    assert_eq!(
        complete["verified_requirements"].as_array().unwrap().len(),
        2
    );

    let saved = std::fs::read(&path).unwrap();
    for verify in [false, true] {
        let (error, report) = tool(
            &mut mcp,
            "apply",
            json!({"revision":2,"verify":verify,"edits":[
                {"op":"replace","id":symbols["30"],"node":{"kind":"module","name":"amounts",
                    "functions":[symbols["10"],symbols["20"]],"exports":[symbols["10"],symbols["20"]],
                    "records":[symbols["1"]],"contracts":[frame.as_u64().unwrap()+1]}}
            ]}),
        );
        assert!(
            error && super::super::diagnostic(&report, "module_contract_changed"),
            "{report}"
        );
        assert_eq!(std::fs::read(&path).unwrap(), saved);
    }
    let (error, report) = tool(
        &mut mcp,
        "apply",
        json!({"revision":2,"edits":[
            {"op":"replace","id":symbols["7"],"node":{"kind":"parameter","name":"latest",
                "ty":{"record":symbols["1"]}}}
        ]}),
    );
    assert!(
        error && super::super::diagnostic(&report, "invalid_postcondition"),
        "{report}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), saved);
    mcp.close();
}

#[test]
fn a_module_completes_different_results_from_its_retained_contracts_in_one_edit() {
    let _native = native_process_guard();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("project.spg.json");
    let mut author = Session::open(&path);
    author.ok(json!({"op":"begin","revision":0}));

    let mut targets = Vec::new();
    let mut rules = Vec::new();
    let mut calculations = Vec::new();
    for (name, factor) in [("twice", 2), ("thrice", 3)] {
        let input = parameter(&mut author, "input");
        let hole = author.insert(json!({"kind":"hole","ty":"i32"}));
        let target = function(&mut author, name, &[input], &hole, "i32");
        targets.push(target);

        let value = parameter(&mut author, "value");
        let source = read(&mut author, &value);
        let factor = integer(&mut author, factor);
        let result =
            author.insert(json!({"kind":"binary","op":"multiply","left":source,"right":factor}));
        let calculation = function(
            &mut author,
            &format!("calculate_{name}"),
            &[value],
            &result,
            "i32",
        );
        let original = parameter(&mut author, "original");
        let actual = parameter(&mut author, "actual");
        let source = read(&mut author, &original);
        let expected = call(&mut author, &calculation, source);
        let seen = read(&mut author, &actual);
        let equal =
            author.insert(json!({"kind":"binary","op":"equal","left":seen,"right":expected}));
        rules.push(function(
            &mut author,
            &format!("verify_{name}"),
            &[original, actual],
            &equal,
            "bool",
        ));
        calculations.push(calculation);
    }
    let other_result = integer(&mut author, 17);
    let other = function(&mut author, "already_built", &[], &other_result, "i32");
    let module = author.insert(json!({"kind":"module","name":"product",
        "functions":[targets[0],targets[1],other],"exports":[targets[0],targets[1],other]}));
    author.insert(json!({"kind":"module","name":"rules","functions":[rules[0],rules[1],calculations[0],calculations[1]],
        "exports":[rules[0],rules[1],calculations[0],calculations[1]]}));
    author.ok(json!({"op":"commit"}));
    author.close();

    let mut process = Command::new(env!("CARGO_BIN_EXE_mizume"));
    process.env("MIZUME_Z3", dir.path().join("without-solver"));
    let mut session = Session::start(&mut process, &["mcp"], &path);
    initialize(&mut session, "2025-11-25");
    let mut conditions = Vec::new();
    for (target, rule) in targets.iter().zip(&rules) {
        let (failed, pin) = tool(
            &mut session,
            "overview",
            json!({"view":"predicate_pin","function":rule}),
        );
        assert!(!failed, "{pin}");
        conditions.push(super::super::insert(
            json!({"kind":"requirement","statement":"The result follows the fixed calculation",
            "targets":[target],"retained":true,"postcondition":pin["postcondition"]}),
        ));
    }
    let complete = json!({"op":"complete_pinned_result","module":"product"});
    let before = std::fs::read(&path).unwrap();
    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[conditions[0],complete]}),
    );
    assert!(
        failed && super::super::diagnostic(&report, "pinned_result_not_determined"),
        "{report}"
    );
    assert_eq!(report["diagnostics"][0]["node"], targets[1]);
    assert_eq!(std::fs::read(&path).unwrap(), before);

    let (failed, retained) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[conditions[0]]}),
    );
    assert!(!failed, "{retained}");
    let (failed, blocked) = tool(
        &mut session,
        "overview",
        json!({"view":"result_completion","module":"product"}),
    );
    assert!(!failed, "{blocked}");
    assert_eq!(blocked["status"], "blocked");
    assert_eq!(blocked["derivable"], 1);
    assert_eq!(blocked["blocker_count"], 1);
    assert_eq!(blocked["blockers"][0]["function"], targets[1]);
    assert!(blocked.get("candidate_call").is_none());

    let example = |index: usize, expected| {
        super::super::insert(
            json!({"kind":"requirement","statement":"Verify the selected implementation",
        "targets":[targets[index]],"inputs":[7],"expected_result":expected,"retained":true}),
        )
    };
    let (failed, retained) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[conditions[1],example(0,14),example(1,21)]}),
    );
    assert!(!failed, "{retained}");
    let frozen = std::fs::read(&path).unwrap();
    let (failed, offered) = tool(
        &mut session,
        "overview",
        json!({"view":"result_completion","module":module}),
    );
    assert!(!failed, "{offered}");
    assert_eq!(offered["status"], "candidate");
    assert_eq!(offered["derivable"], 2);
    assert_eq!(offered["candidate_call"]["tool"], "apply");
    let mut wrong_base = offered["candidate_call"]["arguments"].clone();
    wrong_base["snapshot_sha256"] = json!("0".repeat(64));
    let (failed, rejected) = tool(&mut session, "apply", wrong_base);
    assert!(
        failed && super::super::diagnostic(&rejected, "stale_snapshot"),
        "{rejected}"
    );
    assert_eq!(std::fs::read(&path).unwrap(), frozen);
    let (failed, report) = tool(
        &mut session,
        "apply",
        offered["candidate_call"]["arguments"].clone(),
    );
    assert!(!failed, "{report}");
    let change = &report["refactorings"][0]["completed_pinned_result"];
    assert_eq!(change["module"], module);
    assert_eq!(change["completed_functions"], 2);
    assert_eq!(report["verified_postconditions_count"], 2);
    assert_eq!(report["verified_requirements_count"], 2);
    let snapshot: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert_eq!(
        snapshot["nodes"][other.as_u64().unwrap().to_string()]["result"],
        other_result
    );
    assert_eq!(
        snapshot["nodes"][other_result.as_u64().unwrap().to_string()]["value"],
        17
    );
    let (failed, done) = tool(
        &mut session,
        "overview",
        json!({"view":"result_completion","module":module}),
    );
    assert!(!failed, "{done}");
    assert_eq!(done["status"], "no_result_holes");
    assert!(done.get("candidate_call").is_none());
    session.close();

    let saturated = dir.path().join("saturated.spg.json");
    let mut no_ids: Value = serde_json::from_slice(&frozen).unwrap();
    no_ids["next_id"] = json!(u32::MAX - 1);
    std::fs::write(&saturated, serde_json::to_vec(&no_ids).unwrap()).unwrap();
    let mut saturated = Session::open_as("mcp", &saturated);
    initialize(&mut saturated, "2025-11-25");
    let (failed, rejected) = tool(
        &mut saturated,
        "overview",
        json!({"view":"result_completion","module":module}),
    );
    assert!(
        failed && super::super::diagnostic(&rejected, "id_exhausted"),
        "{rejected}"
    );
    saturated.close();
}
