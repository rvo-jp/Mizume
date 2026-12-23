use super::{Session, initialize, native_process_guard, sha256, tool};
use serde_json::{Value, json};
use std::{fs, process::Command};

fn ordered_pair(library: &[u8]) -> Value {
    let mut component = json!({"format":1,"entry":40,"nodes":{
        "1":{"kind":"parameter","name":"left","ty":"path"},
        "2":{"kind":"parameter","name":"right","ty":"path"},
        "3":{"kind":"parameter","name":"delta","ty":"path"},
        "4":{"kind":"read","binding":1},
        "5":{"kind":"read","binding":2},
        "6":{"kind":"read","binding":3},
        "7":{"kind":"parameter","name":"left_row","ty":"byte_view"},
        "8":{"kind":"parameter","name":"right_row","ty":"byte_view"},
        "9":{"kind":"parameter","name":"left_present","ty":"bool"},
        "10":{"kind":"parameter","name":"right_present","ty":"bool"},
        "11":{"kind":"parameter","name":"left_selected","ty":"bool"},
        "12":{"kind":"parameter","name":"right_selected","ty":"bool"},
        "13":{"kind":"parameter","name":"matches","ty":"i32"},
        "14":{"kind":"i32","value":0},
        "15":{"kind":"let","name":"status","ty":"i32","value":14},
        "16":{"kind":"i32","value":0},
        "17":{"kind":"read","binding":11},
        "18":{"kind":"read","binding":12},
        "19":{"kind":"binary","op":"and","left":17,"right":18},
        "20":{"kind":"read","binding":13},
        "21":{"kind":"i32","value":1},
        "22":{"kind":"binary","op":"add","left":20,"right":21},
        "23":{"kind":"read","binding":13},
        "24":{"kind":"if_value","condition":19,"when_true":22,"when_false":23,"returns":"i32"}
    },"dependencies":[{"module":"decimal","source":{
        "snapshot":"numeric.spg.json","sha256":sha256(library)
    },"bindings":{
        "100":{"kind":"function","name":"parse_signed_checked"},
        "101":{"kind":"return_variant","function":"parse_signed_checked","name":"parsed"},
        "102":{"kind":"return_sum","function":"parse_signed_checked"}
    }}]});
    let execution = json!({
        "31":{"kind":"fold_line_pair",
            "left":{"path":4,"binding":7,"present":9},"right":{"path":5,"binding":8,"present":10},
            "order":{"row":60,"key":62,"sum":102,"success":101,"left_selected":11,"right_selected":12},
            "initial":16,"state":13,"update":24,"status":15,"max_buffer_bytes":8,"max_line_bytes":32,
            "output":{"path":6,"max_bytes":2048}},
        "32":{"kind":"let","name":"matched_count","ty":"i32","value":31},
        "33":{"kind":"byte_buffer","name":"report"},
        "34":{"kind":"read","binding":32},
        "35":{"kind":"append_i32","buffer":33,"value":34},
        "36":{"kind":"write_stream","buffer":33,"stream":"stdout"},
        "37":{"kind":"block","statements":[33,35,36]},
        "38":{"kind":"read","binding":15},
        "39":{"kind":"block","statements":[15,32,45]},
        "40":{"kind":"function","name":"delta","params":[1,2,3],"body":39,"result":38,"returns":"i32"},
        "41":{"kind":"read","binding":15},
        "42":{"kind":"i32","value":0},
        "43":{"kind":"binary","op":"equal","left":41,"right":42},
        "44":{"kind":"block","statements":[]},
        "45":{"kind":"if","condition":43,"then_block":37,"else_block":44},
        "60":{"kind":"parameter","name":"shared_row","ty":"byte_view"},
        "61":{"kind":"read","binding":60},
        "62":{"kind":"call","function":100,"args":[61]}
    });
    component["nodes"]
        .as_object_mut()
        .unwrap()
        .extend(execution.as_object().unwrap().clone());
    component
}

#[test]
fn one_signed_key_orders_both_inputs_and_protects_the_previous_output() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
    let mut component = ordered_pair(library);
    component["nodes"]["31"]["output"]["keep_left"] = json!(25);
    component["nodes"]["31"]["output"]["keep_right"] = json!(26);
    component["nodes"]["31"]["output"]["ensure_lf"] = json!(true);
    // The left keep condition is true even while that row is parked.
    component["nodes"]["25"] = json!({"kind":"read","binding":9});
    component["nodes"]["26"] =
        json!({"kind":"if_value","condition":27,"when_true":28,"when_false":29,"returns":"bool"});
    component["nodes"]["27"] = json!({"kind":"read","binding":11});
    component["nodes"]["28"] = json!({"kind":"bool","value":false});
    component["nodes"]["29"] = json!({"kind":"bool","value":true});
    let cases = [
        (
            "-9223372036854775808\n-4\n+1\n9223372036854775807",
            "-10\n-4\n01\n2\n",
            0,
            "-9223372036854775808\n-10\n-4\n+1\n2\n9223372036854775807\n",
            "2",
        ),
        ("", "-9\n0\n2", 0, "-9\n0\n2\n", "0"),
        ("-3\n2\n", "", 0, "-3\n2\n", "0"),
        ("", "", 0, "", "0"),
        ("-8\n0\n4\n3\n", "7\n", 65, "prior\n", ""),
        ("-8\n0\n4\n", "7\n8\n+08\n", 65, "prior\n", ""),
        ("-8\n0\n4\n", "7\n9x\n", 65, "prior\n", ""),
    ];
    for (index, (left, right, status, delta, stdout)) in cases.iter().enumerate() {
        component["nodes"][(50 + index).to_string()] = json!({"kind":"requirement",
            "statement":"Compare a sorted pair without changing the output on invalid input",
            "targets":[40],"retained":true,"argv":["left","right","delta"],"exit_code":status,
            "files":{"setup":{"left":left,"right":right,"delta":"prior\n"},"expect":{"delta":delta}},
            "streams":{"stdout":stdout,"stderr":""}});
    }
    fs::write(
        root.join("delta.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"delta",
        "edits":[{"op":"assemble_component","component":"delta.component.json"}]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(
        result["verified_requirements"].as_array().unwrap().len(),
        cases.len()
    );
    session.close();
    let wide = Command::new(root.join("delta"))
        .current_dir(root)
        .args(["numeric.spg.json", "numeric.spg.json", "unpublished.txt"])
        .output()
        .unwrap();
    assert_eq!(wide.status.code(), Some(65));
    assert!(!root.join("unpublished.txt").exists());
}

#[test]
fn paired_output_can_render_one_record_from_two_borrowed_rows() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
    let mut component = ordered_pair(library);
    component["dependencies"][0]["bindings"]["100"]["name"] = json!("parse_unsigned_checked");
    for id in ["101", "102"] {
        component["dependencies"][0]["bindings"][id]["function"] = json!("parse_unsigned_checked");
    }
    component["nodes"]["31"]["order"]["selected_key"] = json!(68);
    component["nodes"]["31"]["captures"] = json!([{"from":63,"binding":64}]);
    component["nodes"]["40"]["params"] = json!([1, 2, 3, 63]);
    component["nodes"]["31"]["output"] = json!({"path":6,"max_bytes":100,"ensure_lf":true,"stdout_on_dash":true,
        "render":{"when":25,"parts":[
            {"kind":"decimal","value":69},
            {"kind":"literal","bytes":[9],"when":70},
            {"kind":"view","value":28,"when":73},
            {"kind":"literal","bytes":[9],"when":76},
            {"kind":"view","value":29,"when":79}
        ]}
    });
    let mut nodes = json!({
        "25":{"kind":"read","binding":64},
        "68":{"kind":"parameter","name":"canonical_key","ty":"size"},
        "69":{"kind":"read","binding":68},
        "63":{"kind":"parameter","name":"render_report","ty":"bool"},
        "64":{"kind":"parameter","name":"report","ty":"bool"},
        "67":{"kind":"command_line","entry":40,"choice":{"parameter":63,"option":"--emit",
            "when_false":"none","when_true":"report","default":true},"help":"Usage: join LEFT RIGHT OUTPUT"},
        "28":{"kind":"read","binding":7},
        "29":{"kind":"read","binding":8}
    });
    for condition in [70, 73, 76, 79] {
        nodes[condition.to_string()] =
            json!({"kind":"binary","op":"and","left":condition + 1,"right":condition + 2});
        nodes[(condition + 1).to_string()] = json!({"kind":"read","binding":11});
        nodes[(condition + 2).to_string()] = json!({"kind":"read","binding":12});
    }
    component["nodes"]
        .as_object_mut()
        .unwrap()
        .extend(nodes.as_object().unwrap().clone());
    let cases = [
        (
            "001\n9223372036854775808\n9223372036854775810",
            "1\n2\n9223372036854775808\n",
            0,
            concat!(
                "1\t001\t1\n2\n",
                "9223372036854775808\t9223372036854775808\t9223372036854775808\n",
                "9223372036854775810\n"
            ),
            "2",
        ),
        ("0\n01\n5", "2\n9\n", 0, "0\n1\n2\n5\n9\n", "0"),
        (
            "9223372036854775808\n18446744073709551615\n",
            "9223372036854775808\n18446744073709551615\n",
            65,
            "prior\n",
            "",
        ),
        ("0\n01\n5", "1\n1\n", 65, "prior\n", ""),
    ];
    for (index, (left, right, status, output, stdout)) in cases.iter().enumerate() {
        component["nodes"][(50 + index).to_string()] = json!({"kind":"requirement",
            "statement":"Compose the current matching rows without publishing a partial report",
            "targets":[40],"retained":true,"argv":["left","right","joined"],"exit_code":status,
            "files":{"setup":{"left":left,"right":right,"joined":"prior\n"},"expect":{"joined":output}},
            "streams":{"stdout":stdout,"stderr":""}});
    }
    component["nodes"]["57"] = json!({"kind":"requirement",
        "statement":"A frozen outer option controls rendering without changing the matched count",
        "targets":[40],"retained":true,"argv":["--emit","none","left","right","joined"],"exit_code":0,
        "files":{"setup":{"left":"001\n","right":"1\n","joined":"prior\n"},"expect":{"joined":""}},
        "streams":{"stdout":"1","stderr":""}});
    component["nodes"]["58"] = json!({"kind":"requirement",
        "statement":"The same paired renderer can stage its results for stdout",
        "targets":[40],"retained":true,"argv":["left","right","-"],"exit_code":0,
        "files":{"setup":{"left":"001\n","right":"1\n"}},
        "streams":{"stdout":"1\t001\t1\n1","stderr":""}});
    fs::write(
        root.join("join.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"join",
        "edits":[{"op":"assemble_component","component":"join.component.json"}]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(
        result["verified_requirements"].as_array().unwrap().len(),
        cases.len() + 2
    );
    session.close();
}

#[test]
fn ordered_input_outcomes_separate_key_rejection_from_output_failure() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
    let mut component = ordered_pair(library);
    component["nodes"]["31"]["order"]["selected_key"] = json!(70);
    component["nodes"]["31"]
        .as_object_mut()
        .unwrap()
        .remove("status");
    component["nodes"]["31"]["output"] = json!({
        "path":6,"max_bytes":45,"ensure_lf":true,
        "render":{"when":71,"parts":[{"kind":"signed_decimal","value":72}]}
    });
    component["nodes"]["31"]["outcome"] = json!({"sum":74,"complete":75,"failed":76,
        "key_error":{"rejected":77,"duplicate":78,"descending":79,"right":81,"ordinal":82}});
    component["nodes"]["40"]["result"] = json!(73);
    for node in [14, 15, 32, 34, 38, 41, 42, 43, 44, 45] {
        component["nodes"]
            .as_object_mut()
            .unwrap()
            .remove(&node.to_string());
    }
    for nodes in [
        json!({
        "39":{"kind":"block","statements":[]},
        "70":{"kind":"parameter","name":"selected_key","ty":"i64"},
        "71":{"kind":"bool","value":true},
        "72":{"kind":"read","binding":70},
        "73":{"kind":"match_sum","sum":74,"value":31,"returns":"i32","arms":[
            {"variant":75,"binding":83,"result":85},
            {"variant":76,"binding":84,"result":87},
            {"variant":77,"binding":88,"result":89},
            {"variant":78,"binding":90,"result":91},
            {"variant":79,"binding":92,"result":93}
        ]},
        "74":{"kind":"sum_type","name":"reconciliation","variants":[75,76,77,78,79]},
        "75":{"kind":"sum_variant","name":"complete","payload":"i32"},
        "76":{"kind":"sum_variant","name":"file_failed","payload":"i32"},
        "77":{"kind":"sum_variant","name":"key_rejected","payload":{"record":80}},
        "78":{"kind":"sum_variant","name":"duplicate_key","payload":{"record":80}},
        "79":{"kind":"sum_variant","name":"descending_key","payload":{"record":80}}
        }),
        json!({
        "80":{"kind":"record_type","name":"input_position","fields":[81,82]},
        "81":{"kind":"record_field","name":"right","ty":"bool"},
        "82":{"kind":"record_field","name":"line","ty":"size"},
        "83":{"kind":"parameter","name":"matches","ty":"i32"},
        "84":{"kind":"parameter","name":"code","ty":"i32"},
        "85":{"kind":"call","function":103,"args":[86]},
        "86":{"kind":"read","binding":83},
        "87":{"kind":"read","binding":84},
        "88":{"kind":"parameter","name":"position","ty":{"record":80}},
        "89":{"kind":"call","function":109,"args":[96,97]},
        "90":{"kind":"parameter","name":"position","ty":{"record":80}},
        "91":{"kind":"call","function":109,"args":[98,99]},
        "92":{"kind":"parameter","name":"position","ty":{"record":80}},
        "93":{"kind":"call","function":109,"args":[110,111]},
        "96":{"kind":"read","binding":88},
        "97":{"kind":"i32","value":91},
        "98":{"kind":"read","binding":90},
        "99":{"kind":"i32","value":92},
        "103":{"kind":"function","name":"summary","params":[104],"body":37,"result":105,"returns":"i32"},
        "104":{"kind":"parameter","name":"count","ty":"i32"},
        "34":{"kind":"read","binding":104},
        "105":{"kind":"i32","value":0},
        "109":{"kind":"function","name":"report","params":[112,113],"body":117,"result":118,"returns":"i32"},
        "110":{"kind":"read","binding":92},
        "111":{"kind":"i32","value":93},
        "112":{"kind":"parameter","name":"where","ty":{"record":80}},
        "113":{"kind":"parameter","name":"code","ty":"i32"},
        "114":{"kind":"byte_buffer","name":"diagnostic"},
        "115":{"kind":"append_json_line","buffer":114,"record":119},
        "116":{"kind":"write_stream","buffer":114,"stream":"stderr"},
        "117":{"kind":"block","statements":[114,115,116]},
        "118":{"kind":"read","binding":113},
        "119":{"kind":"read","binding":112}
        }),
    ] {
        component["nodes"]
            .as_object_mut()
            .unwrap()
            .extend(nodes.as_object().unwrap().clone());
    }
    let cases = [
        (
            "-9223372036854775808\n+01",
            "-0\n1\n9223372036854775807",
            0,
            "-9223372036854775808\n0\n1\n9223372036854775807\n",
            "1",
            json!(""),
        ),
        (
            "-9223372036854775808\n-09",
            "-1\n1\n9223372036854775807",
            65,
            "prior\n",
            "",
            json!(""),
        ),
        (
            "1\n2\nmalformed",
            "0\n4",
            91,
            "prior\n",
            "",
            json!({"json":{"right":false,"line":3}}),
        ),
        (
            "1\n23",
            "0\n2\n+2",
            92,
            "prior\n",
            "",
            json!({"json":{"right":true,"line":3}}),
        ),
        (
            "0\n3\n2",
            "2\n7",
            93,
            "prior\n",
            "",
            json!({"json":{"right":false,"line":3}}),
        ),
    ];
    for (index, (left, right, code, output, count, stderr)) in cases.iter().enumerate() {
        component["nodes"][(50 + index).to_string()] = json!({"kind":"requirement",
            "statement":"Keep the prior output and classify the exact failing input row",
            "targets":[40],"retained":true,"argv":["left","right","keys"],"exit_code":code,
            "files":{"setup":{"left":left,"right":right,"keys":"prior\n"},"expect":{"keys":output}},
            "streams":{"stdout":count,"stderr":stderr}});
    }
    fs::write(
        root.join("keys.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"keys",
        "edits":[{"op":"assemble_component","component":"keys.component.json"}]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(
        result["verified_requirements"].as_array().unwrap().len(),
        cases.len()
    );
    session.close();
}

#[test]
fn a_paired_candidate_keeps_publication_and_input_ownership_at_the_cli() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
    let mut component = ordered_pair(library);
    component["nodes"]["31"]["output"] = json!({
        "candidate":true,"max_bytes":64,"keep_left":70,"keep_right":71,"ensure_lf":true
    });
    component["nodes"]["40"]["params"] = json!([1, 2]);
    component["nodes"]["39"]["statements"] = json!([15, 72]);
    for node in [6, 32, 33, 34, 35, 36, 37, 41, 42, 43, 44, 45] {
        component["nodes"]
            .as_object_mut()
            .unwrap()
            .remove(&node.to_string());
    }
    let publication = json!({
        "70":{"kind":"read","binding":11},
        "71":{"kind":"if_value","condition":73,"when_true":74,"when_false":75,"returns":"bool"},
        "72":{"kind":"discard","value":31},
        "73":{"kind":"read","binding":11},
        "74":{"kind":"bool","value":false},
        "75":{"kind":"bool","value":true},
        "76":{"kind":"command_line","entry":40,"output":3,"help":"Usage: reconcile LEFT RIGHT OUTPUT"},
        "77":{"kind":"requirement","statement":"Keep either input intact and publish the same result to a file or stdout",
            "targets":[40],"retained":true,"publish_output_on_success":{
                "destination":3,"stdout_on_dash":true,"protect_completed_input_reads":true,"regular_destination":true
            }}
    });
    component["nodes"]
        .as_object_mut()
        .unwrap()
        .extend(publication.as_object().unwrap().clone());
    for (id, destination, right, code, stdout, file) in [
        (50, "result", "0\n2\n3", 0, "", "-1\n0\n2\n3\n"),
        (51, "-", "0\n2\n3", 0, "-1\n0\n2\n3\n", "prior\n"),
        (52, "-", "0\n2\n02", 65, "", "prior\n"),
    ] {
        component["nodes"][id.to_string()] = json!({"kind":"requirement",
            "statement":"Publish the full reconciliation or leave the destination intact",
            "targets":[40],"retained":true,"argv":["left","right",destination],"exit_code":code,
            "files":{"setup":{"left":"-1\n2\n","right":right,"result":"prior\n"},
                     "expect":{"result":file}},
            "streams":{"stdout":stdout,"stderr":""}});
    }
    fs::write(
        root.join("candidate.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"reconcile",
        "edits":[{"op":"assemble_component","component":"candidate.component.json"}]}),
    );
    assert!(!failed, "{result}");
    assert_eq!(result["verified_requirements"].as_array().unwrap().len(), 3);
    let (failed, contract) = tool(
        &mut session,
        "overview",
        json!({"view":"entry_contract","include_file_paths":true}),
    );
    assert!(!failed, "{contract}");
    assert!(contract["file_effects"]["candidate_write"]["operation"].is_number());
    session.close();

    fs::write(root.join("left"), b"-1\n2\n").unwrap();
    fs::write(root.join("right"), b"0\n2\n3").unwrap();
    for name in ["left", "right"] {
        fs::hard_link(root.join(name), root.join("alias")).unwrap();
        let before = fs::read(root.join(name)).unwrap();
        let rejected = Command::new(root.join("reconcile"))
            .current_dir(root)
            .args(["left", "right", "alias"])
            .output()
            .unwrap();
        assert_eq!(rejected.status.code(), Some(65), "{rejected:?}");
        assert_eq!(rejected.stderr, b"{\"error\":\"output_input_alias\"}\n");
        assert_eq!(fs::read(root.join(name)).unwrap(), before);
        assert_eq!(fs::read(root.join("alias")).unwrap(), before);
        fs::remove_file(root.join("alias")).unwrap();
    }
}

#[test]
fn a_paired_append_can_recover_from_late_rejection_without_leaking_rows() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
    let mut component = ordered_pair(library);
    let nodes = component["nodes"].as_object_mut().unwrap();
    for node in [6, 32, 33, 34, 35, 36, 37, 38, 41, 42, 43, 44, 45] {
        nodes.remove(&node.to_string());
    }
    nodes.get_mut("31").unwrap()["max_buffer_bytes"] = json!(512);
    nodes.get_mut("31").unwrap()["output"] = json!({
        "artifact":200,"max_bytes":65536,"keep_left":70,"keep_right":71,"ensure_lf":true
    });
    nodes.get_mut("40").unwrap()["name"] = json!("reconcile_rows");
    nodes.get_mut("40").unwrap()["params"] = json!([1, 2, 200]);
    nodes.get_mut("40").unwrap()["result"] = json!(89);
    nodes.get_mut("39").unwrap()["statements"] = json!([15, 72]);
    nodes.extend(json!({
        "70":{"kind":"read","binding":11},
        "71":{"kind":"read","binding":12},
        "72":{"kind":"discard","value":31},
        "76":{"kind":"command_line","entry":204,"output":3,"help":"Usage: reconcile LEFT RIGHT REPAIR OUTPUT"},
        "77":{"kind":"requirement","statement":"Publish only a complete staged reconciliation report",
            "targets":[204],"retained":true,"publish_output_on_success":{
                "destination":3,"protect_inputs":[201,202,203],"regular_destination":true
            }},
        "80":{"kind":"with_artifact","max_bytes":65536,"build":81,"extent":82,"body":83,"status":84,"on_failure":85},
        "81":{"kind":"block","statements":[87,205,91]},
        "82":{"kind":"parameter","name":"length","ty":"size"},
        "83":{"kind":"block","statements":[86]},
        "84":{"kind":"parameter","name":"failure","ty":"i32"},
        "85":{"kind":"block","statements":[]},
        "86":{"kind":"submit_artifact","artifact":80},
        "87":{"kind":"append_artifact","artifact":80,"view":88},
        "88":{"kind":"byte_view_literal","bytes":b"Report\n"},
        "89":{"kind":"read","binding":15},
        "90":{"kind":"i32","value":0},
        "91":{"kind":"if","condition":92,"then_block":93,"else_block":94},
        "92":{"kind":"binary","op":"equal","left":206,"right":90},
        "93":{"kind":"block","statements":[]},
        "94":{"kind":"block","statements":[96]},
        "95":{"kind":"i32","value":0},
        "96":{"kind":"discard","value":207},
        "98":{"kind":"requirement","statement":"A complete pair appends after the report header",
            "targets":[204],"retained":true,"argv":["left","right","repair","report"],"exit_code":0,
            "files":{"setup":{"left":"1\n","right":"2\n","repair":"7\n"},"expect":{"report":"Report\n1\n2\n"}}}
    }).as_object().unwrap().clone());
    nodes.extend(json!({
        "200":{"kind":"parameter","name":"output","ty":"artifact_output"},
        "201":{"kind":"parameter","name":"left_path","ty":"path"},
        "202":{"kind":"parameter","name":"right_path","ty":"path"},
        "203":{"kind":"parameter","name":"repair","ty":"path"},
        "204":{"kind":"function","name":"assemble_report","params":[201,202,203],"body":214,"result":95,"returns":"i32"},
        "205":{"kind":"let","name":"first_status","ty":"i32","value":208},
        "206":{"kind":"read","binding":205},
        "207":{"kind":"call","function":40,"args":[209,210,211]},
        "208":{"kind":"call","function":40,"args":[212,213,215]},
        "209":{"kind":"read","binding":203},
        "210":{"kind":"read","binding":203},
        "211":{"kind":"artifact_borrow","artifact":80,"writable":true},
        "212":{"kind":"read","binding":201},
        "213":{"kind":"read","binding":202},
        "214":{"kind":"block","statements":[80]},
        "215":{"kind":"artifact_borrow","artifact":80,"writable":true},
        "216":{"kind":"module","name":"reconciliation","functions":[40],"exports":[40]}
    }).as_object().unwrap().clone());
    component["entry"] = json!(204);
    fs::write(
        root.join("report.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let mut session = Session::open_as("mcp", &root.join("project.spg.json"));
    initialize(&mut session, "2025-11-25");
    component["nodes"]["31"]["output"]["artifact"] = json!(1);
    fs::write(
        root.join("invalid.component.json"),
        serde_json::to_vec(&component).unwrap(),
    )
    .unwrap();
    let (failed, rejection) = tool(
        &mut session,
        "apply",
        json!({"revision":0,
        "edits":[{"op":"assemble_component","component":"invalid.component.json"}]}),
    );
    assert!(
        failed
            && rejection["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|diagnostic| diagnostic["code"] == "invalid_artifact_writer"),
        "{rejection}"
    );
    let (failed, result) = tool(
        &mut session,
        "deliver",
        json!({"revision":0,"output":"reconcile",
        "edits":[{"op":"assemble_component","component":"report.component.json","symbols":[31]}]}),
    );
    assert!(!failed, "{result}");
    let fold = result["refactorings"][0]["assembled_component"]["symbols"]["31"].clone();
    let (failed, observed) = tool(
        &mut session,
        "overview",
        json!({"names":["reconcile_rows"],
        "module":"reconciliation","include_file_effects":true}),
    );
    assert!(!failed, "{observed}");
    let effects = &observed["roots"][0]["file_effects"];
    assert_eq!(effects["artifact_write"]["operation"], fold, "{observed}");
    assert!(effects["write"].is_null() && effects["candidate_write"].is_null());
    session.close();

    let range = (0..6000).map(|n| format!("{n}\n")).collect::<String>();
    let run = |right: &str| {
        fs::write(root.join("left"), &range).unwrap();
        fs::write(root.join("right"), right).unwrap();
        fs::write(root.join("repair"), b"7\n").unwrap();
        let result = Command::new(root.join("reconcile"))
            .current_dir(root)
            .args(["left", "right", "repair", "report"])
            .output()
            .unwrap();
        assert!(result.status.success(), "{result:?}");
        fs::read_to_string(root.join("report")).unwrap()
    };
    assert_eq!(run("6000\n"), format!("Report\n{range}6000\n"));
    assert_eq!(run("6000\n5999\n"), "Report\n7\n7\n");
}
