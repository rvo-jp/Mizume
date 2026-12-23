use super::{Session, initialize, native_process_guard, sha256, tool};
use serde_json::json;
use std::{fs, process::Command};

#[test]
fn one_signed_key_orders_both_inputs_and_protects_the_previous_output() {
    let _native = native_process_guard();
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let library = include_bytes!("../../../stdlib/numeric.spg.json");
    fs::write(root.join("numeric.spg.json"), library).unwrap();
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
        "24":{"kind":"if_value","condition":19,"when_true":22,"when_false":23,"returns":"i32"},
        "25":{"kind":"read","binding":12},
        "26":{"kind":"bool","value":false},
        "27":{"kind":"if_value","condition":25,"when_true":26,"when_false":46,"returns":"bool"},
        "28":{"kind":"read","binding":11},
        "29":{"kind":"bool","value":false},
        "30":{"kind":"if_value","condition":28,"when_true":29,"when_false":47,"returns":"bool"}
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
            "output":{"path":6,"max_bytes":2048,"keep_left":27,"keep_right":30,"ensure_lf":true}},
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
        "46":{"kind":"bool","value":true},
        "47":{"kind":"bool","value":true},
        "60":{"kind":"parameter","name":"shared_row","ty":"byte_view"},
        "61":{"kind":"read","binding":60},
        "62":{"kind":"call","function":100,"args":[61]}
    });
    component["nodes"]
        .as_object_mut()
        .unwrap()
        .extend(execution.as_object().unwrap().clone());
    let cases = [
        (
            "-9223372036854775808\n-4\n+1\n9223372036854775807",
            "-10\n-4\n01\n2\n",
            0,
            "-9223372036854775808\n-10\n2\n9223372036854775807\n",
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
