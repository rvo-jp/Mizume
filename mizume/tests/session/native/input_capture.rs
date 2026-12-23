use super::{Session, diagnostic, fs, git, initialize, insert, native_process_guard, tool};
use serde_json::json;
use std::{
    io,
    os::unix::process::ExitStatusExt,
    process::{Command, Stdio},
};

#[test]
fn publication_verifies_staged_bytes_with_evidence_from_the_same_execution() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("outcome.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let input = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let cancel = session.insert(json!({"kind":"parameter","name":"cancel","ty":"bool"}));
    let limit = session.insert(json!({"kind":"parameter","name":"limit","ty":"i32"}));
    let source = session.insert(json!({"kind":"read","binding":input}));
    let source_bytes =
        session.insert(json!({"kind":"byte_buffer","name":"source","source":source}));
    let report = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let append = session.insert(json!({"kind":"append_text","buffer":report,"text":"seven\n"}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let stage = session.insert(json!({"kind":"save_bytes","buffer":report,"path":destination}));
    let body =
        session.insert(json!({"kind":"block","statements":[source_bytes,report,append,stage]}));
    let input_length =
        session.insert(json!({"kind":"record_field","name":"input_length","ty":"i32"}));
    let audit_evidence =
        session.insert(json!({"kind":"record_type","name":"Evidence","fields":[input_length]}));
    let publish = session
        .insert(json!({"kind":"sum_variant","name":"Publish","payload":{"record":audit_evidence}}));
    let refuse = session.insert(json!({"kind":"sum_variant","name":"Refuse"}));
    let sum =
        session.insert(json!({"kind":"sum_type","name":"Completion","variants":[publish,refuse]}));
    let length = session.insert(json!({"kind":"byte_len","buffer":source_bytes}));
    let evidence = session.insert(json!({"kind":"record_value","record":audit_evidence,
        "fields":[{"field":input_length,"value":length}]}));
    let accepted =
        session.insert(json!({"kind":"sum_value","sum":sum,"variant":publish,"payload":evidence}));
    let rejected = session.insert(json!({"kind":"sum_value","sum":sum,"variant":refuse}));
    let cancelled = session.insert(json!({"kind":"read","binding":cancel}));
    let result = session.insert(
        json!({"kind":"if_value","condition":cancelled,"when_true":rejected,
        "when_false":accepted,"returns":{"sum":sum}}),
    );
    let entry = session.insert(
        json!({"kind":"function","name":"report","params":[input,output,cancel,limit],
        "body":body,"result":result,"returns":{"sum":sum}}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));

    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"path"}));
    let evidence = session
        .insert(json!({"kind":"parameter","name":"evidence","ty":{"record":audit_evidence}}));
    let ceiling = session.insert(json!({"kind":"parameter","name":"ceiling","ty":"i32"}));
    let candidate_path = session.insert(json!({"kind":"read","binding":candidate}));
    let generated =
        session.insert(json!({"kind":"byte_buffer","name":"generated","source":candidate_path}));
    let length = session.insert(json!({"kind":"byte_len","buffer":generated}));
    let evidence_value = session.insert(json!({"kind":"read","binding":evidence}));
    let observed =
        session.insert(json!({"kind":"record_get","value":evidence_value,"field":input_length}));
    let equal =
        session.insert(json!({"kind":"binary","op":"equal","left":length,"right":observed}));
    let candidate_length = session.insert(json!({"kind":"byte_len","buffer":generated}));
    let bound = session.insert(json!({"kind":"read","binding":ceiling}));
    let within = session
        .insert(json!({"kind":"binary","op":"less_than","left":candidate_length,"right":bound}));
    let acceptable =
        session.insert(json!({"kind":"binary","op":"and","left":equal,"right":within}));
    let audit = session.insert(json!({"kind":"byte_buffer","name":"audit"}));
    let message = session.insert(json!({"kind":"append_text","buffer":audit,"text":"audited\n"}));
    let stderr = session.insert(json!({"kind":"write_stream","buffer":audit,"stream":"stderr"}));
    let check_body =
        session.insert(json!({"kind":"block","statements":[generated,audit,message,stderr]}));
    let verifier = session.insert(json!({"kind":"function","name":"audit_report",
        "params":[candidate,evidence,ceiling],"body":check_body,"result":acceptable,"returns":"bool"}));
    session.insert(
        json!({"kind":"module","name":"reporting","functions":[entry,verifier],
        "exports":[entry],"opaque_records":[audit_evidence]}),
    );
    let mut publication = json!({"kind":"requirement","targets":[entry],
        "statement":"Audit the candidate against the observed input from this execution",
        "publish_output_on_success":{"destination":output,"protect_completed_input_reads":true,
                                     "verify_candidate":{"function":verifier,"success_variant":publish,
                                                         "arguments":[limit]}}});
    let requirement = session.insert(publication.clone());
    session.ok(json!({"op":"commit"}));
    let program = temp.path().join("report");
    session.ok(json!({"op":"compile","output":program}));
    session.close();

    let input = temp.path().join("source");
    let output = temp.path().join("out");
    let run = |source: &[u8], cancel, limit, destination: &std::path::Path| {
        fs::write(&input, source).unwrap();
        fs::write(&output, b"previous").unwrap();
        Command::new(&program)
            .arg(&input)
            .arg(destination)
            .arg(cancel)
            .arg(limit)
            .output()
            .unwrap()
    };
    let accepted = run(b"source", "false", "7", &output);
    assert!(accepted.status.success());
    assert_eq!(accepted.stderr, b"audited\n");
    assert_eq!(fs::read(&output).unwrap(), b"seven\n");
    let rejected = run(b"short", "false", "7", &output);
    assert_eq!(rejected.status.code(), Some(65));
    assert_eq!(rejected.stderr, b"audited\n");
    assert_eq!(fs::read(&output).unwrap(), b"previous");
    let over_limit = run(b"source", "false", "6", &output);
    assert_eq!(over_limit.status.code(), Some(65));
    assert_eq!(over_limit.stderr, b"audited\n");
    assert_eq!(fs::read(&output).unwrap(), b"previous");
    let cancelled = run(b"source", "true", "7", &output);
    assert_eq!(cancelled.status.code(), Some(65));
    assert!(cancelled.stderr.is_empty());
    assert_eq!(fs::read(&output).unwrap(), b"previous");
    let alias = run(b"source", "false", "7", &input);
    assert_eq!(alias.status.code(), Some(65));
    assert_eq!(
        alias.stderr,
        b"audited\n{\"error\":\"output_input_alias\"}\n"
    );
    assert_eq!(fs::read(&input).unwrap(), b"source");

    let mut agent = Session::open_as("mcp", &snapshot);
    initialize(&mut agent, "2025-11-25");
    let (error, contract) = tool(&mut agent, "overview", json!({"view":"entry_contract"}));
    assert!(!error, "{contract}");
    assert_eq!(
        contract["publication_verification"]["success_variant"],
        publish
    );
    assert_eq!(
        contract["publication_verification"]["arguments"],
        json!([limit])
    );
    let (error, refused) = tool(
        &mut agent,
        "apply",
        json!({"revision":1,"edits":[
            {"op":"reorder_parameters","function":verifier,"order":[candidate,ceiling,evidence]}
        ]}),
    );
    assert!(
        error && diagnostic(&refused, "external_signature"),
        "{refused}"
    );
    agent.close();

    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":1}));
    publication["publish_output_on_success"]["verify_candidate"]["success_variant"] = refuse;
    session.ok(json!({"op":"replace","id":requirement,"node":publication}));
    let refusal = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&refusal, "invalid_publication_outcome"),
        "{refusal}"
    );
    session.close();
}

#[test]
fn publication_protects_the_inputs_read_in_the_successful_execution() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("report.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let input = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let output = session.insert(json!({"kind":"parameter","name":"report","ty":"path"}));
    let detailed = session.insert(json!({"kind":"parameter","name":"detailed","ty":"bool"}));
    let required = session.insert(json!({"kind":"parameter","name":"required","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":required}));
    let read = session.insert(json!({"kind":"byte_buffer","name":"required","source":path}));
    let capture = session.insert(json!({"kind":"block","statements":[read]}));
    let success = session.insert(json!({"kind":"bool","value":true}));
    let verify = session.insert(json!({"kind":"function","name":"require_input",
        "params":[required],"body":capture,"result":success,"returns":"bool"}));
    let path_argument = session.insert(json!({"kind":"read","binding":input}));
    let call = session.insert(json!({"kind":"call","function":verify,"args":[path_argument]}));
    let discard = session.insert(json!({"kind":"discard","value":call}));
    let old_result = session.insert(json!({"kind":"read","binding":output}));
    let old_report = session.insert(json!({"kind":"byte_buffer","name":"old","source":old_result}));
    let confirm = session.insert(json!({"kind":"block","statements":[old_report,discard]}));
    let skip = session.insert(json!({"kind":"block","statements":[]}));
    let condition = session.insert(json!({"kind":"read","binding":detailed}));
    let choose = session.insert(json!({"kind":"if","condition":condition,
        "then_block":confirm,"else_block":skip}));
    let report = session.insert(json!({"kind":"byte_buffer","name":"report"}));
    let append = session.insert(json!({"kind":"append_text","buffer":report,"text":"ready\n"}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":report,"path":destination}));
    let body = session.insert(json!({"kind":"block","statements":[report,append,save,choose]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(json!({"kind":"function","name":"prepare_report",
        "params":[input,output,detailed],"body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.insert(json!({"kind":"requirement","targets":[entry],
        "statement":"Publish without replacing a file the invocation needed to read",
        "publish_output_on_success":{"destination":output,"protect_completed_input_reads":true}}));
    session.ok(json!({"op":"commit"}));

    let program = temp.path().join("prepare-report");
    session.ok(json!({"op":"compile","output":program}));
    session.close();

    let input = temp.path().join("optional");
    let output = temp.path().join("report");
    let run = |destination: &std::path::Path, detailed| {
        Command::new(&program)
            .arg(&input)
            .arg(destination)
            .arg(detailed)
            .output()
            .unwrap()
    };

    // Compact mode does not depend on the optional path, even for publication.
    assert!(run(&output, "false").status.success());
    assert_eq!(fs::read(&output).unwrap(), b"ready\n");
    fs::write(&output, b"previous").unwrap();
    // This read affects successful publication even though none of its bytes
    // reach the report, and even though it runs after the save was prepared.
    assert_eq!(run(&output, "true").status.code(), Some(74));
    assert_eq!(fs::read(&output).unwrap(), b"previous");

    fs::write(&input, b"source").unwrap();
    let alias = temp.path().join("other-name");
    fs::hard_link(&input, &alias).unwrap();
    let refusal = run(&alias, "true");
    assert_eq!(refusal.status.code(), Some(65));
    assert_eq!(refusal.stderr, b"{\"error\":\"output_input_alias\"}\n");
    assert_eq!(fs::read(&alias).unwrap(), b"source");
    assert!(run(&output, "true").status.success());
    assert!(run(&alias, "false").status.success());
    assert_eq!(fs::read(&input).unwrap(), b"source");
    assert_eq!(fs::read(&alias).unwrap(), b"ready\n");

    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":1}));
    let extent = session.insert(json!({"kind":"parameter","name":"extent","ty":"size"}));
    let window = session.insert(json!({"kind":"block","statements":[]}));
    session.ok(json!({"op":"replace","id":read,"node":{
        "kind":"with_file_input","path":path,"extent":extent,"body":window
    }}));
    let refusal = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&refusal, "untracked_publication_read"),
        "{refusal}"
    );
    assert!(
        refusal["diagnostics"]
            .as_array()
            .unwrap()
            .iter()
            .any(|record| {
                record["file_effect"]["witness"]["operation"] == read
                    && record["file_effect"]["witness"]["first_call"] == call
            }),
        "{refusal}"
    );
    session.close();
}

#[test]
fn a_selected_path_keeps_its_read_budget_and_publication_protection() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("selected.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));

    let first = session.insert(json!({"kind":"parameter","name":"first","ty":"path"}));
    let second = session.insert(json!({"kind":"parameter","name":"second","ty":"path"}));
    let alternate = session.insert(json!({"kind":"parameter","name":"alternate","ty":"bool"}));
    let condition = session.insert(json!({"kind":"read","binding":alternate}));
    let when_true = session.insert(json!({"kind":"read","binding":second}));
    let when_false = session.insert(json!({"kind":"read","binding":first}));
    let path = session.insert(json!({"kind":"if_value","condition":condition,
        "when_true":when_true,"when_false":when_false,"returns":"path"}));
    let body = session.insert(json!({"kind":"block","statements":[]}));
    let select = session.insert(json!({"kind":"function","name":"select_source",
        "params":[first,second,alternate],"body":body,"result":path,"returns":"path"}));

    let source = session.insert(json!({"kind":"parameter","name":"source","ty":"path"}));
    let backup = session.insert(json!({"kind":"parameter","name":"backup","ty":"path"}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let prefer_backup =
        session.insert(json!({"kind":"parameter","name":"prefer_backup","ty":"bool"}));
    let args = [&source, &backup, &prefer_backup]
        .map(|binding| session.insert(json!({"kind":"read","binding":binding})));
    let input = session.insert(json!({"kind":"call","function":select,"args":args}));
    let contents = session.insert(json!({"kind":"byte_buffer","name":"input","source":input}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":contents,"path":destination}));
    let body = session.insert(json!({"kind":"block","statements":[contents,save]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(json!({"kind":"function","name":"copy_selected",
        "params":[source,backup,output,prefer_backup],"body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    let rule = json!({"kind":"requirement","targets":[entry],
        "statement":"Copy the selected input without overwriting it",
        "allowed_file_effects":[{"effect":"read","parameter":source},
            {"effect":"read","parameter":backup},{"effect":"write","parameter":output}],
        "file_read_limits":[{"parameter":source,"max_bytes":4},{"parameter":backup,"max_bytes":8}],
        "publish_output_on_success":{"destination":output,"protect_completed_input_reads":true}});
    let requirement = session.insert(rule.clone());
    for (mode, label, input) in [
        (false, "Read the primary in default mode", &source),
        (true, "Read the backup in backup mode", &backup),
    ] {
        session.insert(
            json!({"kind":"requirement","targets":[entry],"retained":true,
            "statement":label,"allowed_file_effects":{
                "when":{"parameter":prefer_backup,"equals":mode},
                "allow":[{"effect":"read","parameter":input},{"effect":"write","parameter":output}]
            }}),
        );
    }
    session.ok(json!({"op":"commit"}));
    session.close();

    let mut session = Session::open(&snapshot);
    let program = temp.path().join("copy-selected");
    session.ok(json!({"op":"compile","output":program}));
    let primary = temp.path().join("primary");
    let alternate = temp.path().join("backup");
    let output = temp.path().join("report");
    let run = |primary: &std::path::Path, destination: &std::path::Path, mode| {
        Command::new(&program)
            .args([primary, &alternate, destination])
            .arg(mode)
            .output()
            .unwrap()
    };
    fs::write(&primary, b"one").unwrap();
    assert!(run(&primary, &output, "false").status.success());
    assert_eq!(fs::read(&output).unwrap(), b"one");
    fs::write(&alternate, b"backup").unwrap();
    assert!(run(&alternate, &output, "true").status.success());
    assert_eq!(fs::read(&output).unwrap(), b"backup");
    fs::write(&output, b"old").unwrap();
    // Passing the same file twice still gives the selected role its own limit.
    assert_eq!(run(&alternate, &output, "false").status.code(), Some(65));
    assert_eq!(fs::read(&output).unwrap(), b"old");
    let refusal = run(&primary, &alternate, "true");
    assert_eq!(refusal.status.code(), Some(65));
    assert_eq!(refusal.stderr, b"{\"error\":\"output_input_alias\"}\n");
    assert_eq!(fs::read(&alternate).unwrap(), b"backup");
    assert!(run(&primary, &primary, "true").status.success());
    assert_eq!(fs::read(&primary).unwrap(), b"backup");

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":path,"node":{
        "kind":"if_value","condition":condition,
        "when_true":when_false,"when_false":when_true,"returns":"path"
    }}));
    let swapped = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&swapped, "file_path_not_allowed"), "{swapped}");
    session.ok(json!({"op":"rollback"}));

    for disallowed in [0, 1] {
        session.ok(json!({"op":"begin","revision":1}));
        let mut narrowed = rule.clone();
        narrowed["allowed_file_effects"]
            .as_array_mut()
            .unwrap()
            .remove(disallowed);
        session.ok(json!({"op":"replace","id":requirement,"node":narrowed}));
        let refused = session.ask(json!({"op":"commit"}));
        assert!(diagnostic(&refused, "file_path_not_allowed"), "{refused}");
        session.ok(json!({"op":"rollback"}));
    }
    // Neither of the two allowed arguments can replace the call that selects
    // the source without discarding the evaluation of that call.
    session.ok(json!({"op":"begin","revision":1}));
    let mut narrowed = rule;
    let destination = narrowed["allowed_file_effects"][2]["parameter"].clone();
    narrowed["allowed_file_effects"][0] = json!({"effect":"read","parameter":destination});
    session.ok(json!({"op":"replace","id":requirement,"node":narrowed}));
    let refused = session.ask(json!({"op":"enforce_file_policy","requirement":requirement}));
    assert!(
        diagnostic(&refused, "file_path_evaluation_required"),
        "{refused}"
    );
    assert!(refused["diagnostics"][0].get("file_routing").is_none());
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    let left = session.insert(json!({"kind":"parameter","name":"left","ty":"path"}));
    let right = session.insert(json!({"kind":"parameter","name":"right","ty":"path"}));
    let result_path = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let choose_right =
        session.insert(json!({"kind":"parameter","name":"choose_right","ty":"bool"}));
    let condition = session.insert(json!({"kind":"read","binding":choose_right}));
    let yes = session.insert(json!({"kind":"bool","value":true}));
    let no = session.insert(json!({"kind":"bool","value":false}));
    let inverted = session.insert(json!({"kind":"if_value","condition":condition,
        "when_true":no,"when_false":yes,"returns":"bool"}));
    let [read_left, read_right, target] = [&left, &right, &result_path]
        .map(|binding| session.insert(json!({"kind":"read","binding":binding})));
    let delegated = session.insert(json!({"kind":"call","function":entry,
        "args":[read_right,read_left,target,inverted]}));
    let body = session.insert(json!({"kind":"block","statements":[]}));
    let wrapper = session.insert(json!({"kind":"function","name":"copy_with_reordered_inputs",
        "params":[left,right,result_path,choose_right],"body":body,"result":delegated,"returns":"i32"}));
    for (choice, argument) in [(false, 0), (true, 1)] {
        session.insert(json!({"kind":"requirement","targets":[wrapper],
            "statement":"Preserve the input role through the reordered call",
            "allowed_file_effects":{"when":{"parameter":choose_right,"equals":choice},
                "allow":[{"effect":"read","argument":argument},{"effect":"write","argument":2}]}}));
    }
    session.ok(json!({"op":"commit"}));

    session.ok(json!({"op":"begin","revision":2}));
    session.ok(
        json!({"op":"replace","id":delegated,"node":{"kind":"call","function":entry,
        "args":[read_left,read_right,target,inverted]}}),
    );
    let wrong_input = session.ask(json!({"op":"commit"}));
    assert!(
        diagnostic(&wrong_input, "file_path_not_allowed"),
        "{wrong_input}"
    );
    let evidence = &wrong_input["diagnostics"][0]["file_effect"];
    assert_eq!(evidence["target"], wrapper);
    assert_eq!(evidence["witness"]["first_call"], delegated);
    session.close();
}

#[test]
fn a_path_hole_is_completed_from_both_modes_of_a_saved_contract() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("mode-selection.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let edits: Vec<_> = [
        json!({"kind":"parameter","name":"primary","ty":"path"}),
        json!({"kind":"parameter","name":"backup","ty":"path"}),
        json!({"kind":"parameter","name":"output","ty":"path"}),
        json!({"kind":"parameter","name":"use_backup","ty":"bool"}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"byte_buffer","name":"report","source":5}),
        json!({"kind":"read","binding":3}),
        json!({"kind":"save_bytes","buffer":6,"path":7}),
        json!({"kind":"block","statements":[6,8]}),
        json!({"kind":"i32","value":0}),
        json!({"kind":"function","name":"copy_report","params":[1,2,3,4,18],"body":9,"result":10,"returns":"i32"}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"Copy a permitted input to the report",
            "allowed_file_effects":[{"effect":"read","parameter":1},{"effect":"read","parameter":2},
                                    {"effect":"write","parameter":3}]}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"Read the primary by default",
            "allowed_file_effects":{"when":{"parameter":4,"equals":false},
                "allow":[{"effect":"read","parameter":1},"write"]}}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"Read the backup in backup mode",
            "allowed_file_effects":{"when":{"parameter":4,"equals":true},
                "allow":[{"effect":"read","parameter":2},"write"]}}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"Publish once the selected input is copied",
            "publish_output_on_success":{"destination":3,"protect_completed_input_reads":true}}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"The default mode opens the primary","inputs":["primary","absent","report",false,true],
            "exit_code":0,"files":{"setup":{"primary":"original"},"expect":{"report":"original"}}}),
        json!({"kind":"requirement","targets":[11],"retained":true,
            "statement":"The backup mode opens the backup","inputs":["absent","backup","report",true,true],
            "exit_code":0,"files":{"setup":{"backup":"fallback"},"expect":{"report":"fallback"}}}),
        json!({"kind":"parameter","name":"audit","ty":"bool"}),
        json!({"kind":"requirement","targets":[11],"retained":true,"statement":"Audit permits file effects",
            "allowed_file_effects":{"when":{"parameter":18,"equals":true},"allow":["read","write"]}}),
    ].into_iter().map(insert).chain([
        json!({"op":"set_entry","entry":11}),
        json!({"op":"enforce_file_policy","requirement":12}),
        insert(json!({"kind":"requirement","targets":[11],"statement":"Keep an independent note"})),
    ]).collect();
    let mut one_mode = edits.clone();
    one_mode[13]["node"] =
        json!({"kind":"requirement","targets":[11],"statement":"Backup behavior open"});
    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":one_mode,"verify":true}),
    );
    assert!(
        failed && diagnostic(&report, "ambiguous_file_destination"),
        "{report}"
    );
    assert!(!path.exists());

    let mut authored = edits.clone();
    authored[4]["node"] = json!({"kind":"read","binding":1});
    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":authored}),
    );
    assert!(
        failed && diagnostic(&report, "file_path_not_allowed"),
        "{report}"
    );
    assert!(!path.exists());

    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits,"verify":true}),
    );
    assert!(!failed, "{report}");
    assert_eq!(report["verified_requirements"], json!([16, 17]));
    assert_eq!(report["refactorings"][0]["routed_file_operations"], 1);
    assert_eq!(
        report["inserted"].as_array().unwrap().last().unwrap()["id"],
        23
    );
    session.close();
}

#[test]
fn a_path_selection_can_be_derived_from_intersecting_mode_rules() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("file-modes.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits: Vec<_> = [
        json!({"kind":"parameter","name":"original","ty":"path"}),
        json!({"kind":"parameter","name":"backup","ty":"path"}),
        json!({"kind":"parameter","name":"archive","ty":"path"}),
        json!({"kind":"parameter","name":"recover","ty":"bool"}),
        json!({"kind":"parameter","name":"historical","ty":"bool"}),
        json!({"kind":"hole","ty":"path"}),
        json!({"kind":"byte_buffer","name":"input","source":6}),
        json!({"kind":"block","statements":[7]}),
        json!({"kind":"byte_len","buffer":7}),
        json!({"kind":"function","name":"measure","params":[1,2,3,4,5],"body":8,"result":9,"returns":"i32"}),
        json!({"kind":"requirement","targets":[10],"retained":true,
            "statement":"Read the file selected for this report","allowed_file_effects":[
                {"effect":"read","parameter":1},{"effect":"read","parameter":2},
                {"effect":"read","parameter":3}]}),
    ].into_iter().map(insert).collect();
    let allow = |parameters: &[i32]| {
        parameters
            .iter()
            .map(|parameter| json!({"effect":"read","parameter":parameter}))
            .collect::<Vec<_>>()
    };
    for (parameter, equals, paths) in [
        (4, false, &[1][..]),
        (4, true, &[2, 3]),
        (5, false, &[1, 2]),
        (5, true, &[1, 3]),
    ] {
        edits.push(insert(json!({"kind":"requirement","targets":[10],"retained":true,
            "statement":"Limit the source for this flag",
            "allowed_file_effects":{"when":{"parameter":parameter,"equals":equals},"allow":allow(paths)}})));
    }
    for (flags, args, name, data) in [
        (
            [false, false],
            ["original", "absent1", "absent2"],
            "original",
            "ordinary",
        ),
        (
            [false, true],
            ["original", "absent1", "absent2"],
            "original",
            "ordinary",
        ),
        (
            [true, false],
            ["absent1", "backup", "absent2"],
            "backup",
            "cached",
        ),
        (
            [true, true],
            ["absent1", "absent2", "archive"],
            "archive",
            "old",
        ),
    ] {
        let [original, backup, archive] = args;
        let [recover, historical] = flags;
        edits.push(insert(
            json!({"kind":"requirement","targets":[10],"retained":true,
            "statement":"Measure the selected file even when the others are absent",
            "inputs":[original,backup,archive,recover,historical],"exit_code":data.len(),
            "files":{"setup":{(name):data},"expect":{}}}),
        ));
    }
    edits.extend([
        json!({"op":"set_entry","entry":10}),
        json!({"op":"enforce_file_policy","requirement":11}),
    ]);
    for (rule, allowed) in [(13, &[1][..]), (14, &[1, 2, 3][..])] {
        let mut incomplete = edits.clone();
        incomplete[rule]["node"]["allowed_file_effects"]["allow"] = json!(allow(allowed));
        let (failed, report) = tool(
            &mut session,
            "apply",
            json!({"revision":0,"edits":incomplete}),
        );
        assert!(
            failed && diagnostic(&report, "ambiguous_file_destination"),
            "{report}"
        );
        assert!(!path.exists());
    }
    let (failed, report) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":edits,"verify":true}),
    );
    assert!(!failed, "{report}");
    assert_eq!(report["verified_requirements"], json!([16, 17, 18, 19]));
    assert_eq!(report["refactorings"][0]["routed_file_operations"], 1);
    session.close();
}

#[test]
fn module_mode_permissions_follow_new_exports_by_argument_position() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("shared-modes.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut policies = vec![
        insert(json!({"kind":"module","name":"reports","functions":[],"exports":[]})),
        insert(json!({"kind":"requirement","targets":[1],"retained":true,
            "statement":"Read one report input","allowed_file_effects":["read"]})),
    ];
    for (mode, source) in [(false, 0), (true, 1)] {
        policies.push(insert(
            json!({"kind":"requirement","targets":[1],"retained":true,
            "statement":"Choose the input by mode","allowed_file_effects":{
                "when":{"argument":2,"equals":mode},"allow":[{"effect":"read","argument":source}]
            }}),
        ));
    }
    let (failed, stored) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":policies}),
    );
    assert!(!failed, "{stored}");
    session.close();

    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = Vec::new();
    let mut exports = Vec::new();
    let mut flags = Vec::new();
    for name in ["measure", "measure_now"] {
        let first = 5 + edits.len();
        exports.push(first + 7);
        flags.push(first + 2);
        edits.extend(
            [
                json!({"kind":"parameter","name":"primary","ty":"path"}),
                json!({"kind":"parameter","name":"alternate","ty":"path"}),
                json!({"kind":"parameter","name":"use_alternate","ty":"bool"}),
                json!({"kind":"hole","ty":"path"}),
                json!({"kind":"byte_buffer","name":"contents","source":first+3}),
                json!({"kind":"block","statements":[first+4]}),
                json!({"kind":"byte_len","buffer":first+4}),
                json!({"kind":"function","name":name,"params":[first,first+1,first+2],
                "body":first+5,"result":first+6,"returns":"i32"}),
            ]
            .into_iter()
            .map(insert),
        );
    }
    let entry = exports[0];
    edits.extend([
        json!({"op":"replace","id":1,"node":{"kind":"module","name":"reports",
            "functions":exports,"exports":exports}}),
        json!({"op":"set_entry","entry":entry}),
        insert(json!({"kind":"requirement","targets":[entry],"statement":"Check the alternate mode",
            "inputs":["absent","other",true],"exit_code":6,"files":{"setup":{"other":"backup"},"expect":{}}})),
        json!({"op":"enforce_file_policy","requirement":2}),
    ]);

    let mut foreign = edits.clone();
    foreign.pop();
    foreign.push(insert(json!({"kind":"requirement","targets":exports,
        "statement":"Only the first function may read its own primary input in this mode",
        "allowed_file_effects":{"when":{"argument":2,"equals":true},
            "allow":[{"effect":"read","parameter":5}]}})));
    let (failed, refused) = tool(&mut session, "apply", json!({"revision":1,"edits":foreign}));
    assert!(
        failed && diagnostic(&refused, "file_effect_not_allowed"),
        "{refused}"
    );
    assert_eq!(
        refused["diagnostics"][0]["file_effect"]["target"],
        exports[1]
    );

    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":edits,"verify":true}),
    );
    assert!(!failed, "{applied}");
    assert_eq!(applied["refactorings"][0]["routed_file_operations"], 2);
    assert_eq!(applied["verified_requirements"], json!([21]));

    let approved = fs::read(&path).unwrap();
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[{
            "op":"replace","id":flags[1],"node":{"kind":"parameter","name":"use_alternate","ty":"i32"}
        }]}),
    );
    assert!(
        failed && diagnostic(&refused, "invalid_file_effect_requirement"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), approved);
    session.close();
}

#[test]
fn file_roles_recompute_opted_in_paths_after_a_saved_rule_changes() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("rules.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let module =
        session.insert(json!({"kind":"module","name":"reports","functions":[],"exports":[]}));
    let role = |session: &mut Session, name, ty| {
        session.insert(
            json!({"kind":"parameter_role","key":format!("reports/{name}"),"name":name,"ty":ty}),
        )
    };
    let roles = [
        role(&mut session, "primary", "path"),
        role(&mut session, "alternate", "path"),
        role(&mut session, "fallback", "path"),
        role(&mut session, "mode", "bool"),
    ];
    let rule = |mode, selected: usize| {
        json!({"kind":"requirement","targets":[module],"retained":true,
        "statement":"Choose the named input in this mode","allowed_file_effects":{
            "when":{"role":roles[3],"equals":mode},"allow":[{"effect":"read","role":roles[selected]}]
        }})
    };
    let default = session.insert(rule(false, 0));
    let alternate = session.insert(rule(true, 1));
    let definition =
        session.insert(json!({"kind":"policy_path_definition","requirements":[default,alternate]}));
    let inputs = |session: &mut Session, order: [usize; 4]| {
        order.map(|index| {
            let ty = if index == 3 { "bool" } else { "path" };
            let name = format!("parameter_{index}");
            session.insert(json!({"kind":"parameter","name":name,"ty":ty,"role":roles[index]}))
        })
    };
    let helper_order = [3, 1, 2, 0];
    let helper_params = inputs(&mut session, helper_order);
    let first = session.insert(json!({"kind":"hole","ty":"path"}));
    let a = session.insert(json!({"kind":"byte_buffer","name":"a","source":first}));
    let body = session.insert(json!({"kind":"block","statements":[a]}));
    let len_a = session.insert(json!({"kind":"byte_len","buffer":a}));
    let helper = session.insert(
        json!({"kind":"function","name":"measure","params":helper_params,
        "body":body,"result":len_a,"returns":"i32"}),
    );
    let params = inputs(&mut session, [0, 1, 2, 3]);
    let second = session.insert(json!({"kind":"hole","ty":"path"}));
    let b = session.insert(json!({"kind":"byte_buffer","name":"b","source":second}));
    let body = session.insert(json!({"kind":"block","statements":[b]}));
    let copied =
        helper_order.map(|index| session.insert(json!({"kind":"read","binding":params[index]})));
    let call = session.insert(json!({"kind":"call","function":helper,"args":copied}));
    let len_b = session.insert(json!({"kind":"byte_len","buffer":b}));
    let sum = session.insert(json!({"kind":"binary","op":"add","left":call,"right":len_b}));
    let entry = session.insert(json!({"kind":"function","name":"run","params":params,
        "body":body,"result":sum,"returns":"i32"}));
    let unreachable = session.insert(json!({"kind":"hole","ty":"i32"}));
    let empty = session.insert(json!({"kind":"block","statements":[]}));
    let sibling = session.insert(json!({"kind":"function","name":"unfinished","params":[],
        "body":empty,"result":unreachable,"returns":"i32"}));
    session.ok(
        json!({"op":"replace","id":module,"node":{"kind":"module","name":"reports",
        "functions":[helper,entry,sibling],"exports":[helper,entry]}}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"replace","id":first,
        "node":{"kind":"policy_path","requirements":[default]}}));
    let incomplete = session.ask(json!({"op":"commit"}));
    assert_eq!(incomplete["ok"], false, "{incomplete}");
    assert!(
        diagnostic(&incomplete, "policy_path_not_unique"),
        "{incomplete}"
    );
    let witness = &incomplete["diagnostics"][0]["file_selection"];
    assert_eq!(witness["function"], helper);
    assert_eq!(witness["effects"], json!(["read"]));
    assert_eq!(
        witness["when"],
        json!([{"parameter":helper_params[0],"equals":true}])
    );
    let alternatives = witness["paths"].as_array().unwrap();
    assert_eq!(alternatives.len(), 2);
    assert_ne!(alternatives[0], alternatives[1]);
    assert!(
        alternatives
            .iter()
            .all(|parameter| helper_params[1..].contains(parameter))
    );

    session.ok(json!({"op":"replace","id":first,"node":{"kind":"hole","ty":"path"}}));
    let deny_alternate = session.insert(json!({"kind":"requirement","targets":[module],
        "statement":"Only the fallback is allowed in alternate mode",
        "allowed_file_effects":{"when":{"role":roles[3],"equals":true},"allow":[{"effect":"read","role":roles[2]}]}}));
    let uncovered = session
        .ask(json!({"op":"bind_file_paths","requirements":[default,alternate,deny_alternate]}));
    assert!(
        diagnostic(&uncovered, "policy_path_not_unique"),
        "{uncovered}"
    );
    let witness = &uncovered["diagnostics"][0]["file_selection"];
    assert_eq!(witness["function"], helper);
    assert_eq!(
        witness["when"],
        json!([{"parameter":helper_params[0],"equals":true}])
    );
    assert!(
        witness.get("paths").is_some_and(serde_json::Value::is_null),
        "{uncovered}"
    );
    session.ok(json!({"op":"remove","id":deny_alternate}));
    let bound = session.ok(json!({"op":"bind_file_paths","definition":definition}));
    assert_eq!(bound["bound_file_paths"], 2);
    let example = |mode, exit| {
        json!({"kind":"requirement","targets":[entry],
        "statement":"Read the selected input twice","inputs":["one","two","three",mode],
        "exit_code":exit,"files":{"setup":{"one":"a","two":"bb","three":"ccc"},"expect":{}}})
    };
    session.insert(example(false, 2));
    let fixture = session.insert(example(true, 4));
    session.ok(json!({"op":"commit"}));
    let initial = temp.path().join("initial");
    session.ok(json!({"op":"compile","output":initial}));
    session.close();

    let mut session = Session::open_as("mcp", &snapshot);
    initialize(&mut session, "2025-11-25");
    let approved = fs::read(&snapshot).unwrap();
    let old: serde_json::Value = serde_json::from_slice(&approved).unwrap();
    let replacement = old["next_id"].as_u64().unwrap();
    let mut duplicated = old["nodes"][helper_params[3].to_string()].clone();
    duplicated["role"] = roles[1].clone();
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({
            "revision":1,"edits":[{"op":"replace","id":helper_params[3],"node":duplicated}]
        }),
    );
    assert!(
        failed && diagnostic(&refused, "duplicate_parameter_role"),
        "{refused}"
    );
    assert_eq!(fs::read(&snapshot).unwrap(), approved);
    let change = [
        json!({"op":"set_requirement_retained","id":alternate,"retained":false}),
        json!({"op":"remove","id":alternate}),
        json!({"op":"insert","node":rule(true,2)}),
        json!({"op":"replace","id":definition,"node":{
            "kind":"policy_path_definition","requirements":[default,replacement]}}),
    ];
    let (failed, verified) = tool(&mut session, "verify", json!({"strict":true}));
    assert!(!failed, "{verified}");
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":change,"verify":true,"reuse":true}),
    );
    assert!(
        failed && diagnostic(&refused, "acceptance_failed"),
        "{refused}"
    );
    assert_eq!(fs::read(&snapshot).unwrap(), approved);
    let mut edits = change.to_vec();
    let mut renamed = old["nodes"][helper_params[3].to_string()].clone();
    renamed["name"] = json!("source");
    edits.push(json!({"op":"replace","id":helper_params[3],"node":renamed}));
    edits.push(json!({"op":"replace","id":fixture,"node":example(true, 6)}));
    let (failed, applied) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"verify":true,"edits":edits}),
    );
    assert!(!failed, "{applied}");
    let new: serde_json::Value = serde_json::from_slice(&fs::read(&snapshot).unwrap()).unwrap();
    assert_eq!(new["next_id"], replacement + 1);
    assert_eq!(
        old["nodes"][first.to_string()],
        new["nodes"][first.to_string()]
    );
    assert_eq!(
        old["nodes"][second.to_string()],
        new["nodes"][second.to_string()]
    );
    session.close();
}

#[test]
fn retained_role_permission_enables_file_call_completion() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("completion.spg.json");
    let mut draft = Session::open(&path);
    draft.ok(json!({"op":"begin","revision":0}));
    let library =
        draft.insert(json!({"kind":"module","name":"library","functions":[],"exports":[]}));
    let role = draft
        .insert(json!({"kind":"parameter_role","key":"library/input","name":"input","ty":"path"}));
    let parameter = |draft: &mut Session| {
        draft.insert(json!({"kind":"parameter","name":"path","ty":"path","role":role}))
    };
    let input = parameter(&mut draft);
    let read = draft.insert(json!({"kind":"read","binding":input}));
    let data = draft.insert(json!({"kind":"byte_buffer","name":"data","source":read}));
    let body = draft.insert(json!({"kind":"block","statements":[data]}));
    let length = draft.insert(json!({"kind":"byte_len","buffer":data}));
    let reader = draft.insert(json!({"kind":"function","name":"length","params":[input],
        "body":body,"result":length,"returns":"i32"}));
    draft.ok(json!({"op":"export_function","module":library,"function":reader}));
    let input = parameter(&mut draft);
    let body = draft.insert(json!({"kind":"block","statements":[]}));
    let hole = draft.insert(json!({"kind":"hole","ty":"i32"}));
    let entry = draft.insert(json!({"kind":"function","name":"run","params":[input],
        "body":body,"result":hole,"returns":"i32"}));
    draft.ok(json!({"op":"set_entry","entry":entry}));
    draft.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Read only the designated input","allowed_file_effects":[{"effect":"read","role":role}]}));
    let example = draft.insert(
        json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Count the bytes of the given file","inputs":["input"],"exit_code":3,
        "files":{"setup":{"input":"abc"},"expect":{}}}),
    );
    draft.ok(json!({"op":"commit"}));
    draft.close();

    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, completed) = tool(
        &mut session,
        "apply",
        json!({
            "revision":1,"edits":[{"op":"complete_call","function":entry,"library":library}]
        }),
    );
    assert!(!failed, "{completed}");
    assert_eq!(completed["completed_call"]["callee"], reader);
    assert_eq!(completed["verified_requirements"], json!([example]));
    session.close();
}

#[test]
fn a_caller_proves_file_roles_using_multiple_forwarded_booleans() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("mode.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let params = |session: &mut Session| {
        ["primary", "alternate", "fallback", "mode"].map(|name| {
            let ty = if name == "mode" { "bool" } else { "path" };
            session.insert(json!({"kind":"parameter","name":name,"ty":ty}))
        })
    };
    let rule = |session: &mut Session,
                function: &serde_json::Value,
                guard: &serde_json::Value,
                equals,
                allowed: &[serde_json::Value]| {
        let permissions: Vec<_> = allowed
            .iter()
            .map(|parameter| json!({"effect":"read","parameter":parameter}))
            .collect();
        session.insert(json!({"kind":"requirement","targets":[function],"statement":"Keep the input role",
            "allowed_file_effects":{"when":{"parameter":guard,"equals":equals},"allow":permissions}}))
    };
    let fixed = session.insert(json!({"kind":"parameter","name":"always_fallback","ty":"bool"}));
    let [primary, alternate, fallback, mode] = params(&mut session);
    let choose = session.insert(json!({"kind":"hole","ty":"path"}));
    let read = session.insert(json!({"kind":"byte_buffer","name":"read","source":choose}));
    let len = session.insert(json!({"kind":"byte_len","buffer":read}));
    let body = session.insert(json!({"kind":"block","statements":[read]}));
    let helper = session.insert(json!({"kind":"function","name":"helper","returns":"i32",
        "params":[fixed,primary,alternate,fallback,mode],"body":body,"result":len}));
    let policies = [
        rule(
            &mut session,
            &helper,
            &fixed,
            false,
            &[primary.clone(), alternate.clone()],
        ),
        rule(
            &mut session,
            &helper,
            &fixed,
            true,
            std::slice::from_ref(&fallback),
        ),
        rule(
            &mut session,
            &helper,
            &mode,
            false,
            &[primary, fallback.clone()],
        ),
        rule(&mut session, &helper, &mode, true, &[alternate, fallback]),
    ];
    session.ok(
        json!({"op":"replace","id":choose,"node":{"kind":"policy_path","requirements":policies}}),
    );
    let flags = params(&mut session);
    let literal = session.insert(json!({"kind":"bool","value":false}));
    let mut args = vec![literal];
    for binding in &flags {
        args.push(session.insert(json!({"kind":"read","binding":binding})));
    }
    let call = session.insert(json!({"kind":"call","function":helper,"args":args}));
    let empty = session.insert(json!({"kind":"block","statements":[]}));
    let entry = session.insert(json!({"kind":"function","name":"run","returns":"i32",
        "params":flags,"body":empty,"result":call}));
    rule(&mut session, &entry, &flags[3], false, &flags[..1]);
    rule(&mut session, &entry, &flags[3], true, &flags[1..2]);
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));

    let executable = temp.path().join("run");
    session.ok(json!({"op":"compile","output":executable}));
    fs::write(temp.path().join("one"), b"x").unwrap();
    fs::write(temp.path().join("two"), b"xx").unwrap();
    for (mode, expected) in [("false", 1), ("true", 2)] {
        let result = Command::new(&executable)
            .current_dir(temp.path())
            .args(["one", "two", "absent", mode])
            .output()
            .unwrap();
        assert_eq!(result.status.code(), Some(expected), "{result:?}");
    }

    let approved = fs::read(&path).unwrap();
    session.ok(json!({"op":"begin","revision":1}));
    let mut other_args = vec![session.insert(json!({"kind":"bool","value":true}))];
    for binding in &flags {
        other_args.push(session.insert(json!({"kind":"read","binding":binding})));
    }
    let other_call = session.insert(json!({"kind":"call","function":helper,"args":other_args}));
    let discard = session.insert(json!({"kind":"discard","value":other_call}));
    session.ok(json!({"op":"replace","id":empty,"node":{"kind":"block","statements":[discard]}}));
    let refused = session.ask(json!({"op":"commit"}));
    assert!(
        !refused["ok"].as_bool().unwrap() && diagnostic(&refused, "file_path_not_allowed"),
        "{refused}"
    );
    assert_eq!(fs::read(&path).unwrap(), approved);
    session.close();
}

#[test]
fn a_file_output_flag_cannot_prove_a_constant_input_role() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("guard.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let primary = session.insert(json!({"kind":"parameter","name":"primary","ty":"path"}));
    let backup = session.insert(json!({"kind":"parameter","name":"backup","ty":"path"}));
    let output = session.insert(json!({"kind":"parameter","name":"output","ty":"path"}));
    let mode = session.insert(json!({"kind":"parameter","name":"mode","ty":"bool"}));
    let no = session.insert(json!({"kind":"bool","value":false}));
    let used_stdout =
        session.insert(json!({"kind":"let","name":"used_stdout","ty":"bool","value":no}));
    let source = session.insert(json!({"kind":"read","binding":primary}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let state = session.insert(json!({"kind":"parameter","name":"state","ty":"i32"}));
    let byte = session.insert(json!({"kind":"parameter","name":"byte","ty":"i32"}));
    let initial = session.insert(json!({"kind":"i32","value":0}));
    let update = session.insert(json!({"kind":"read","binding":state}));
    let octet = session.insert(json!({"kind":"read","binding":byte}));
    let fold = session.insert(json!({"kind":"fold_file","path":source,
        "state":state,"byte":byte,"initial":initial,"update":update,"max_buffer_bytes":64,
        "output":{"path":destination,"max_bytes":32,"stdout_on_dash":true,
            "stdout_used":used_stdout,"on_byte":[{"value":octet}]}}));
    let copy = session.insert(json!({"kind":"discard","value":fold}));
    let condition = session.insert(json!({"kind":"read","binding":used_stdout}));
    let when_true = session.insert(json!({"kind":"read","binding":backup}));
    let when_false = session.insert(json!({"kind":"read","binding":primary}));
    let chosen = session.insert(json!({"kind":"if_value","condition":condition,
        "when_true":when_true,"when_false":when_false,"returns":"path"}));
    let observed = session.insert(json!({"kind":"byte_buffer","name":"checked","source":chosen}));
    let body = session.insert(json!({"kind":"block","statements":[used_stdout,copy,observed]}));
    let length = session.insert(json!({"kind":"byte_len","buffer":observed}));
    let entry = session.insert(json!({"kind":"function","name":"inspect",
        "params":[primary,backup,output,mode],"body":body,"result":length,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let executable = temp.path().join("inspect");
    session.ok(json!({"op":"compile","output":executable}));
    fs::write(temp.path().join("primary"), b"x").unwrap();
    fs::write(temp.path().join("backup"), b"xxxx").unwrap();
    let run = Command::new(executable)
        .current_dir(temp.path())
        .args(["primary", "backup", "-", "false"])
        .output()
        .unwrap();
    assert_eq!(run.status.code(), Some(4), "{run:?}");
    assert_eq!(run.stdout, b"x");

    session.ok(json!({"op":"begin","revision":1}));
    session.insert(json!({"kind":"requirement","targets":[entry],
        "statement":"Only read the primary in default mode",
        "allowed_file_effects":{"when":{"parameter":mode,"equals":false},
            "allow":[{"effect":"read","parameter":primary},{"effect":"write","parameter":output}]}}));
    let refused = session.ask(json!({"op":"commit"}));
    assert_eq!(refused["ok"], false, "{refused}");
    assert!(diagnostic(&refused, "file_path_not_allowed"), "{refused}");
    assert_eq!(
        refused["diagnostics"][0]["file_effect"]["parameter"],
        backup
    );
    session.close();
}

#[test]
fn an_input_mismatch_exits_with_bad_data_even_when_stderr_is_unavailable() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("input.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let file = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let inspect = session.insert(json!({"kind":"parameter","name":"inspect","ty":"bool"}));
    let path = session.insert(json!({"kind":"read","binding":file}));
    let empty = session.insert(json!({"kind":"byte_buffer","name":"empty"}));
    let expectation = session.insert(json!({"kind":"buffer_view","buffer":empty}));
    let captured = session.insert(json!({"kind":"byte_buffer","name":"captured","source":path,
                                        "expected_contents":expectation}));
    let examine = session.insert(json!({"kind":"block","statements":[captured]}));
    let text = session.insert(json!({"kind":"append_text","buffer":empty,"text":"hello\n"}));
    let write = session.insert(json!({"kind":"write_stream","buffer":empty,"stream":"stdout"}));
    let display = session.insert(json!({"kind":"block","statements":[text,write]}));
    let condition = session.insert(json!({"kind":"read","binding":inspect}));
    let mode = session.insert(
        json!({"kind":"if","condition":condition,"then_block":examine,"else_block":display}),
    );
    let body = session.insert(json!({"kind":"block","statements":[empty,mode]}));
    let result = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"check_input","params":[file,inspect],
                                     "body":body,"result":result,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let program = temp.path().join("check-input");
    session.ok(json!({"op":"compile","output":program}));
    session.close();

    let input = temp.path().join("data");
    fs::write(&input, b"").unwrap();
    assert!(
        Command::new(&program)
            .arg(&input)
            .arg("true")
            .status()
            .unwrap()
            .success()
    );

    fs::write(&input, b"x").unwrap();
    let pipe_without_reader = || {
        let (read_end, write_end) = io::pipe().unwrap();
        drop(read_end);
        Stdio::from(write_end)
    };
    let status = Command::new(&program)
        .arg(&input)
        .arg("true")
        .stderr(pipe_without_reader())
        .status()
        .unwrap();
    assert_eq!(status.code(), Some(65), "{status}");

    let stderr = fs::File::create(temp.path().join("limited-stderr")).unwrap();
    let status = Command::new("/bin/sh")
        .args(["-c", "ulimit -f 0 && exec \"$@\"", "mizume-test"])
        .arg(&program)
        .arg(&input)
        .arg("true")
        .stderr(stderr)
        .status()
        .unwrap();
    assert_eq!(status.code(), Some(65), "{status}");

    let status = Command::new(&program)
        .arg(&input)
        .arg("false")
        .stdout(pipe_without_reader())
        .status()
        .unwrap();
    assert_eq!(status.signal(), Some(nix::libc::SIGPIPE), "{status}");
}

#[test]
fn a_report_can_use_only_the_input_bytes_it_checked() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("report.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));

    let input_role = session
        .insert(json!({"kind":"parameter_role","key":"orders/input","name":"input","ty":"path"}));
    let output_role = session
        .insert(json!({"kind":"parameter_role","key":"orders/report","name":"output","ty":"path"}));
    let input =
        session.insert(json!({"kind":"parameter","name":"orders","ty":"path","role":input_role}));
    let output =
        session.insert(json!({"kind":"parameter","name":"report","ty":"path","role":output_role}));
    let include_report =
        session.insert(json!({"kind":"parameter","name":"include_report","ty":"bool"}));
    let source = session.insert(json!({"kind":"read","binding":input}));
    let expected = session.insert(json!({"kind":"byte_view_literal","bytes":b"A,2\n"}));
    let captured = session.insert(json!({
        "kind":"byte_buffer","name":"captured","source":source,"expected_contents":expected
    }));
    let report = session.insert(json!({"kind":"byte_buffer","name":"formatted"}));
    let heading = session.insert(json!({"kind":"append_text","buffer":report,"text":"orders\n"}));
    let view = session.insert(json!({"kind":"buffer_view","buffer":captured}));
    let append = session.insert(json!({"kind":"append_view","buffer":report,"view":view}));
    let format = session.insert(json!({"kind":"block","statements":[heading,append]}));
    let empty = session.insert(json!({"kind":"block","statements":[]}));
    let condition = session.insert(json!({"kind":"read","binding":include_report}));
    let choose = session.insert(json!({"kind":"if","condition":condition,
        "then_block":format,"else_block":empty}));
    let destination = session.insert(json!({"kind":"read","binding":output}));
    let save = session.insert(json!({"kind":"save_bytes","buffer":report,"path":destination}));
    let body = session.insert(json!({"kind":"block","statements":[captured,report,choose,save]}));
    let success = session.insert(json!({"kind":"i32","value":0}));
    let entry = session.insert(
        json!({"kind":"function","name":"report_orders","params":[input,output,include_report],
        "body":body,"result":success,"returns":"i32"}),
    );
    session.ok(json!({"op":"set_entry","entry":entry}));

    let candidate = session.insert(json!({"kind":"parameter","name":"candidate","ty":"path"}));
    let path = session.insert(json!({"kind":"read","binding":candidate}));
    let content = session.insert(json!({"kind":"byte_buffer","name":"written","source":path}));
    let observed = session.insert(json!({"kind":"byte_len","buffer":content}));
    let threshold = session.insert(json!({"kind":"i32","value":1}));
    let calculation = session.insert(json!({"kind":"block","statements":[]}));
    let minimum = session.insert(json!({"kind":"function","name":"minimum_report_length",
        "params":[],"body":calculation,"result":threshold,"returns":"i32"}));
    let expected_minimum = session.insert(json!({"kind":"call","function":minimum,"args":[]}));
    let enough = session
        .insert(json!({"kind":"binary","op":"less_than","left":expected_minimum,"right":observed}));
    let inspection = session.insert(json!({"kind":"block","statements":[content]}));
    let verifier = session.insert(
        json!({"kind":"function","name":"inspect_report","params":[candidate],
        "body":inspection,"result":enough,"returns":"bool"}),
    );

    session.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Replace the report only after successfully processing the input",
        "allowed_file_effects":[{"effect":"read","role":input_role},{"effect":"write","role":output_role}],
        "file_read_limits":[{"role":input_role,"max_bytes":4,"scope":"per_invocation"}],
        "publish_output_on_success":{"from_file_effects":true,"regular_destination":true,
                                     "verify_candidate":{"function":verifier}}}));
    let accepted = session.insert(
        json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Use the approved order bytes and add a heading",
        "exit_code":0,"argv":["input.csv","report.csv","true"],"streams":{"stdout":"","stderr":""},
        "files":{"setup":{"input.csv":"A,2\n"},"expect":{"report.csv":"orders\nA,2\n"}}}),
    );
    let rejected = session.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Keep the old report when the input contents differ",
        "exit_code":65,"argv":["input.csv","report.csv","true"],
        "streams":{"stdout":"","stderr":"{\"error\":\"input_contents_mismatch\"}\n"},
        "files":{"setup":{"input.csv":"A,9\n","report.csv":"previous\n"},"expect":{"report.csv":"previous\n"}}}));
    let refused_candidate = session.insert(json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Keep the old report when the completed candidate is empty",
        "exit_code":65,"argv":["input.csv","report.csv","false"],"streams":{"stdout":"","stderr":""},
        "files":{"setup":{"input.csv":"A,2\n","report.csv":"previous\n"},"expect":{"report.csv":"previous\n"}}}));
    session.ok(json!({"op":"commit"}));
    session.close();
    git(temp.path(), &["init", "--quiet"]);
    git(temp.path(), &["add", "--", "report.spg.json"]);
    git(
        temp.path(),
        &["commit", "--quiet", "-m", "Approve report publication"],
    );
    let approval = git(temp.path(), &["rev-parse", "HEAD"]);

    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":1}));
    let unused_body = session.insert(json!({"kind":"block","statements":[]}));
    let unused_result = session.insert(json!({"kind":"bool","value":false}));
    session.insert(
        json!({"kind":"function","name":"unrelated","params":[],"returns":"bool",
        "body":unused_body,"result":unused_result}),
    );
    session.ok(json!({"op":"commit"}));
    session.close();

    let mut session = Session::open_as("mcp", &snapshot);
    initialize(&mut session, "2025-11-25");
    let (error, release) = tool(
        &mut session,
        "deliver",
        json!({"revision":2,"output":"report","edits":[],"preserve_from":approval}),
    );
    assert!(!error, "{release}");
    assert_eq!(
        release["verified_requirements"],
        json!([accepted, rejected, refused_candidate])
    );
    assert_eq!(release["artifact"]["status"], "published");
    assert!(fs::metadata(temp.path().join("report")).unwrap().is_file());

    // The saved cases still pass with this threshold, but it changes the approved verifier.
    let (error, edit) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"verify":true,"edits":[
            {"op":"replace","id":threshold,"node":{"kind":"i32","value":2}}
        ]}),
    );
    assert!(!error, "{edit}");
    assert_eq!(
        edit["verified_requirements"],
        json!([accepted, rejected, refused_candidate])
    );
    let (error, blocked) = tool(
        &mut session,
        "deliver",
        json!({"revision":3,"output":"changed","edits":[],"preserve_from":approval}),
    );
    assert!(
        error && diagnostic(&blocked, "release_preservation_needs_review"),
        "{blocked}"
    );
    assert_eq!(
        blocked["diagnostics"][0]["release_preservation"]["checks"]["output_verifier_revision"]["approved"],
        false,
        "{blocked}"
    );
    assert!(!temp.path().join("changed").exists());
    session.close();
}
#[test]
fn a_borrowed_file_keeps_identity_and_budget_across_module_calls() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let project = temp.path().join("loan.spg.json");
    let mut session = Session::open(&project);
    session.ok(json!({"op":"begin","revision":0}));
    let source = session.insert(json!({"kind":"parameter","name":"input","ty":"file_view"}));
    let view = session.insert(json!({"kind":"read","binding":source}));
    let hold = session.insert(json!({"kind":"discard","value":view}));
    let extent = session.insert(json!({"kind":"parameter","name":"extent","ty":"size"}));
    let count = session.insert(json!({"kind":"parameter","name":"sum","ty":"i32"}));
    let byte = session.insert(json!({"kind":"parameter","name":"byte","ty":"i32"}));
    let previous = session.insert(json!({"kind":"read","binding":count}));
    let input = session.insert(json!({"kind":"read","binding":byte}));
    let accumulate =
        session.insert(json!({"kind":"binary","op":"add","left":previous,"right":input}));
    let offset = session.insert(json!({"kind":"size","value":0}));
    let length = session.insert(json!({"kind":"size","value":1}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let scan = session.insert(json!({"kind":"fold_file","range":{"input":hold,
        "offset":offset,"length":length},"initial":zero,"state":count,"byte":byte,
        "update":accumulate,"max_buffer_bytes":32}));
    let initial = session.insert(json!({"kind":"i32","value":0}));
    let total = session.insert(json!({"kind":"let","name":"result","ty":"i32","value":initial}));
    let set = session.insert(json!({"kind":"set","binding":total,"value":scan}));
    let consume = session.insert(json!({"kind":"block","statements":[set]}));
    session.ok(
        json!({"op":"replace","id":hold,"node":{"kind":"with_file_input","view":view,
        "extent":extent,"body":consume}}),
    );
    let reader_body = session.insert(json!({"kind":"block","statements":[total,hold]}));
    let load = session.insert(json!({"kind":"read","binding":total}));
    let reader = session.insert(
        json!({"kind":"function","name":"sum_range","params":[source],
        "body":reader_body,"result":load,"returns":"i32"}),
    );
    session
        .insert(json!({"kind":"module","name":"reader","functions":[reader],"exports":[reader]}));

    let path = session.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let name = session.insert(json!({"kind":"read","binding":path}));
    let opened = session.insert(json!({"kind":"discard","value":name}));
    let measure = session.insert(json!({"kind":"parameter","name":"extent","ty":"size"}));
    let replacement = session.insert(json!({"kind":"byte_buffer","name":"new"}));
    let fill = session.insert(json!({"kind":"append_text","buffer":replacement,"text":"Z"}));
    let replace_name = session.insert(json!({"kind":"read","binding":path}));
    let replace =
        session.insert(json!({"kind":"save_bytes","buffer":replacement,"path":replace_name}));
    let first_loan = session.insert(json!({"kind":"file_borrow","input":opened}));
    let first = session.insert(json!({"kind":"call","function":reader,"args":[first_loan]}));
    let first = session.insert(json!({"kind":"discard","value":first}));
    let second_loan = session.insert(json!({"kind":"file_borrow","input":opened}));
    let second = session.insert(json!({"kind":"call","function":reader,"args":[second_loan]}));
    let status_value = session.insert(json!({"kind":"i32","value":1}));
    let status =
        session.insert(json!({"kind":"let","name":"status","ty":"i32","value":status_value}));
    let save = session.insert(json!({"kind":"set","binding":status,"value":second}));
    let inside =
        session.insert(json!({"kind":"block","statements":[replacement,fill,replace,first,save]}));
    session.ok(
        json!({"op":"replace","id":opened,"node":{"kind":"with_file_input","path":name,
        "extent":measure,"body":inside}}),
    );
    let body = session.insert(json!({"kind":"block","statements":[status,opened]}));
    let result = session.insert(json!({"kind":"read","binding":status}));
    let entry = session.insert(json!({"kind":"function","name":"main","params":[path],
        "body":body,"result":result,"returns":"i32"}));
    session.ok(json!({"op":"set_entry","entry":entry}));
    session.ok(json!({"op":"commit"}));
    let run = |session: &mut Session, name, before: &[u8], expected| {
        let binary = temp.path().join(name);
        let source = temp.path().join("input");
        fs::write(&source, before).unwrap();
        session.ok(json!({"op":"compile","output":binary}));
        let output = Command::new(binary).arg(&source).output().unwrap();
        assert_eq!(output.status.code(), Some(expected), "{output:?}");
        assert_eq!(fs::read(source).unwrap(), b"Z");
    };
    run(&mut session, "identity", b"old", i32::from(b'o'));
    session.ok(json!({"op":"begin","revision":1}));
    let reused = session.insert(json!({"kind":"read","binding":source}));
    let alias =
        session.insert(json!({"kind":"let","name":"alias","ty":"file_view","value":reused}));
    session.ok(
        json!({"op":"replace","id":reader_body,"node":{"kind":"block",
        "statements":[alias,total,hold]}}),
    );
    let refused = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&refused, "escaping_file_view"), "{refused}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(
        json!({"op":"replace","id":hold,"node":{"kind":"with_file_input","artifact":view,
        "extent":extent,"body":consume}}),
    );
    let refused = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&refused, "type_mismatch"), "{refused}");
    session.ok(json!({"op":"rollback"}));

    session.ok(json!({"op":"begin","revision":1}));
    let budget = session.insert(
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"Both loans share the original one-byte budget",
        "file_read_limits":[{"parameter":path,"scope":"per_invocation","max_bytes":1}]}),
    );
    session.ok(json!({"op":"commit"}));
    run(&mut session, "shared_budget", b"old", 65);

    session.ok(json!({"op":"begin","revision":2}));
    session.ok(json!({"op":"set_requirement_retained","id":budget,"retained":false}));
    session.ok(json!({"op":"remove","id":budget}));
    const OVERSIZE: usize = 8 * 1024 * 1024 + 1;
    session.ok(json!({"op":"replace","id":length,"node":{"kind":"size","value":OVERSIZE}}));
    session.ok(json!({"op":"commit"}));
    run(&mut session, "default_limit", &vec![0; OVERSIZE], 65);

    session.ok(json!({"op":"begin","revision":3}));
    let child_name = session.insert(json!({"kind":"byte_view_literal","bytes":b"relative.bin"}));
    let expected_length = session.insert(json!({"kind":"size","value":OVERSIZE}));
    let relative = session.insert(json!({"kind":"block","statements":[opened]}));
    let unavailable = session.insert(json!({"kind":"block","statements":[]}));
    let root = session.insert(json!({"kind":"with_directory_input","path":name,
        "body":relative,"on_unavailable":unavailable}));
    session.ok(
        json!({"op":"replace","id":opened,"node":{"kind":"with_file_input",
        "relative":{"directory":root,"name":child_name,"length":expected_length,"status":status},
        "extent":measure,"body":inside}}),
    );
    session
        .ok(json!({"op":"replace","id":inside,"node":{"kind":"block","statements":[first,save]}}));
    session
        .ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":[status,root]}}));
    for detached in [replacement, fill, replace_name, replace] {
        session.ok(json!({"op":"remove","id":detached}));
    }
    session.ok(json!({"op":"commit"}));
    let directory = temp.path().join("root");
    fs::create_dir(&directory).unwrap();
    fs::File::create(directory.join("relative.bin"))
        .unwrap()
        .set_len(OVERSIZE as u64)
        .unwrap();
    let binary = temp.path().join("relative_limit");
    session.ok(json!({"op":"compile","output":binary}));
    let output = Command::new(binary).arg(&directory).output().unwrap();
    assert_eq!(output.status.code(), Some(65), "{output:?}");

    session.ok(json!({"op":"begin","revision":4}));
    let file = b"abcdefg";
    fs::write(directory.join("relative.bin"), file).unwrap();
    session
        .ok(json!({"op":"replace","id":expected_length,"node":{"kind":"size","value":file.len()}}));
    session.ok(json!({"op":"replace","id":length,"node":{"kind":"size","value":1}}));
    let outer_section = session.insert(json!({"kind":"discard","value":result}));
    let outer_length =
        session.insert(json!({"kind":"parameter","name":"section_length","ty":"size"}));
    let skip = session.insert(json!({"kind":"size","value":1}));
    let width = session.insert(json!({"kind":"size","value":4}));
    let selected = session.insert(json!({"kind":"block","statements":[first,save]}));
    let inner_length =
        session.insert(json!({"kind":"parameter","name":"selected_length","ty":"size"}));
    let inner_offset = session.insert(json!({"kind":"size","value":1}));
    let inner_width = session.insert(json!({"kind":"size","value":2}));
    let inner = session.insert(json!({"kind":"with_file_input","section":{"status":status,
        "range":{"input":outer_section,"offset":inner_offset,"length":inner_width}},
        "extent":inner_length,"body":selected}));
    let descend = session.insert(json!({"kind":"block","statements":[inner]}));
    session.ok(
        json!({"op":"replace","id":outer_section,"node":{"kind":"with_file_input",
        "section":{"status":status,"range":{"input":opened,"offset":skip,"length":width}},
        "extent":outer_length,"body":descend}}),
    );
    for loan in [first_loan, second_loan] {
        session.ok(json!({"op":"replace","id":loan,"node":{"kind":"file_borrow","input":inner}}));
    }
    session.ok(
        json!({"op":"replace","id":inside,"node":{"kind":"block","statements":[outer_section]}}),
    );
    session.ok(json!({"op":"commit"}));
    let section = |session: &mut Session, name, expected| {
        let program = temp.path().join(name);
        session.ok(json!({"op":"compile","output":program}));
        let output = Command::new(program).arg(&directory).output().unwrap();
        assert_eq!(output.status.code(), Some(expected), "{output:?}");
        assert_eq!(fs::read(directory.join("relative.bin")).unwrap(), file);
    };
    section(&mut session, "nested_sections", i32::from(b'c'));
    session.ok(json!({"op":"begin","revision":5}));
    session.ok(json!({"op":"replace","id":length,"node":{"kind":"size","value":3}}));
    session.ok(json!({"op":"commit"}));
    section(&mut session, "forbid_access_to_sibling_bytes", 65);

    session.ok(json!({"op":"begin","revision":6}));
    for (id, value) in [(&inner_offset, 4), (&inner_width, 0), (&length, 0)] {
        session.ok(json!({"op":"replace","id":id,"node":{"kind":"size","value":value}}));
    }
    session.ok(json!({"op":"commit"}));
    section(&mut session, "empty_section_at_end", 0);
    session.ok(json!({"op":"begin","revision":7}));
    session.ok(json!({"op":"replace","id":inner_offset,"node":{"kind":"size","value":5}}));
    session.ok(json!({"op":"commit"}));
    section(&mut session, "empty_section_outside_parent", 65);

    let read_limit = |max_bytes| {
        json!({"kind":"requirement","retained":true,"targets":[entry],
        "statement":"Nested reads use the original invocation budget", "file_read_limits":[
            {"parameter":path,"max_bytes":max_bytes,"scope":"per_invocation"}]})
    };
    session.ok(json!({"op":"begin","revision":8}));
    for (id, value) in [(&inner_offset, 1), (&inner_width, 2), (&length, 1)] {
        session.ok(json!({"op":"replace","id":id,"node":{"kind":"size","value":value}}));
    }
    let limit = session.insert(read_limit(3));
    session.ok(json!({"op":"commit"}));
    section(&mut session, "two_reads_and_close", i32::from(b'c'));
    session.ok(json!({"op":"begin","revision":9}));
    session.ok(json!({"op":"set_requirement_retained","id":limit,"retained":false}));
    session.ok(json!({"op":"replace","id":limit,"node":read_limit(1)}));
    session.ok(json!({"op":"commit"}));
    section(&mut session, "nested_loan_spends_original_budget", 65);
    session.close();
    let mut mcp = Session::open_as("mcp", &project);
    initialize(&mut mcp, "2025-11-25");
    let (failed, contract) = tool(
        &mut mcp,
        "overview",
        json!({"view":"entry_contract",
        "include_file_effects":true}),
    );
    assert!(!failed, "{contract}");
    assert_eq!(
        contract["file_effects"]["file_view_read"]["function"],
        reader
    );
    assert!(
        contract["file_effects"].get("candidate_read").is_none(),
        "{contract}"
    );
    mcp.close();
}
