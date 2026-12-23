#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
use super::native_process_guard;
use super::{Session, diagnostic, empty_block, entry, initialize, insert, tool};
use serde_json::json;
use std::{fs, process::Command};

#[test]
fn importing_a_policy_path_carries_its_definition_without_entry_conditions() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("source.spg.json");
    let mut author = Session::open(&source);
    author.ok(json!({"op":"begin","revision":0}));
    let param = author.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
    let path = author.insert(json!({"kind":"policy_path","requirements":[8]}));
    let data = author.insert(json!({"kind":"byte_buffer","name":"data","source":path}));
    let body = author.insert(json!({"kind":"block","statements":[data]}));
    let result = author.insert(json!({"kind":"byte_len","buffer":data}));
    let entry = author.insert(json!({"kind":"function","name":"length","params":[param],
        "body":body,"result":result,"returns":"i32"}));
    author.insert(json!({"kind":"module","name":"reports","functions":[entry],"exports":[entry]}));
    assert_eq!(
        author.insert(
            json!({"kind":"requirement","targets":[entry],"retained":true,
        "statement":"Read an input under the source CLI budget",
        "allowed_file_effects":[{"effect":"read","parameter":param}],
        "file_read_limits":[{"parameter":param,"max_bytes":4}]})
        ),
        8
    );
    author.ok(json!({"op":"set_entry","entry":entry}));
    author.ok(json!({"op":"commit"}));
    author.close();

    let destination = temp.path().join("destination.spg.json");
    let mut consumer = Session::open(&destination);
    consumer.ok(json!({"op":"begin","revision":0}));
    consumer.ok(
        json!({"op":"import_module","snapshot":"source.spg.json","module":"reports",
        "sha256":super::sha256(&fs::read(&source).unwrap())}),
    );
    consumer.ok(json!({"op":"commit"}));
    let imported: serde_json::Value =
        serde_json::from_slice(&fs::read(destination).unwrap()).unwrap();
    assert!(imported["entry"].is_null());
    let nodes = imported["nodes"].as_object().unwrap();
    let policy = nodes
        .values()
        .find(|node| node["kind"] == "requirement")
        .unwrap();
    assert!(policy.get("file_read_limits").is_none());
    assert_eq!(policy["retained"], true);
    assert_eq!(policy["allowed_file_effects"][0]["effect"], "read");
    consumer.close();
}

#[test]
fn larger_module_import_does_not_rewrite_a_reused_policy_projection() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("source.spg.json");
    let mut author = Session::open(&source);
    author.ok(json!({"op":"begin","revision":0}));
    let base =
        author.insert(json!({"kind":"module","name":"base_reader","functions":[],"exports":[]}));
    let combined = author
        .insert(json!({"kind":"module","name":"combined_reader","functions":[],"exports":[]}));
    let policy = author.insert(json!({"kind":"requirement","targets":[base,combined],"retained":true,
        "statement":"Read only the first path","allowed_file_effects":[{"effect":"read","argument":0}]}));
    let mut callee = None;
    for (module, name) in [(base, "base_reader"), (combined, "combined_reader")] {
        let input = author.insert(json!({"kind":"parameter","name":"input","ty":"path"}));
        let source = author.insert(json!({"kind":"policy_path","requirements":[policy]}));
        let bytes = author.insert(json!({"kind":"byte_buffer","name":"data","source":source}));
        let mut statements = vec![bytes.clone()];
        if let Some(target) = &callee {
            let arg = author.insert(json!({"kind":"read","binding":input}));
            let call = author.insert(json!({"kind":"call","function":target,"args":[arg]}));
            statements.push(author.insert(json!({"kind":"discard","value":call})));
        }
        let body = author.insert(json!({"kind":"block","statements":statements}));
        let result = author.insert(json!({"kind":"byte_len","buffer":bytes}));
        let function = author.insert(
            json!({"kind":"function","name":name,"params":[input],"returns":"i32",
            "body":body,"result":result}),
        );
        author.ok(
            json!({"op":"replace","id":module,"node":{"kind":"module","name":name,
            "functions":[function],"exports":[function]}}),
        );
        callee = Some(function);
    }
    author.ok(json!({"op":"commit"}));
    author.close();
    let digest = super::sha256(&fs::read(source).unwrap());
    let host = temp.path().join("host.spg.json");
    let mut consumer = Session::open_as("mcp", &host);
    initialize(&mut consumer, "2025-11-25");
    let import = |module| json!({"op":"import_module","snapshot":"source.spg.json","module":module,"sha256":digest});
    let (failed, saved) = tool(
        &mut consumer,
        "apply",
        json!({"revision":0,"edits":[import("base_reader")]}),
    );
    assert!(!failed, "{saved}");
    let approved = fs::read(&host).unwrap();
    let (failed, rejected) = tool(
        &mut consumer,
        "apply",
        json!({"revision":1,"edits":[import("combined_reader")]}),
    );
    assert!(
        failed && diagnostic(&rejected, "module_dependency_conflict"),
        "{rejected}"
    );
    assert_eq!(fs::read(host).unwrap(), approved);
    consumer.close();
}

#[test]
fn module_update_keeps_and_reuses_a_retained_policy_unlinked_from_its_definition() {
    let temp = tempfile::tempdir().unwrap();
    let initial = temp.path().join("initial.spg.json");
    let revised = temp.path().join("revised.spg.json");
    let graph = json!({"format":1,"revision":1,"next_id":11,"entry":null,"nodes":{
        "1":{"kind":"parameter","name":"input","ty":"path"},
        "2":{"kind":"policy_path","definition":10},
        "3":{"kind":"byte_buffer","name":"data","source":2},
        "4":{"kind":"block","statements":[3]},
        "5":{"kind":"byte_len","buffer":3},
        "6":{"kind":"function","name":"length","params":[1],"body":4,"result":5,"returns":"i32"},
        "7":{"kind":"module","name":"reader","functions":[6],"exports":[6]},
        "8":{"kind":"requirement","targets":[7],"retained":true,"statement":"Read the input",
             "allowed_file_effects":[{"effect":"read","argument":0},"write"]},
        "9":{"kind":"requirement","targets":[7],"retained":true,"statement":"No named writes",
             "allowed_file_effects":["read"]},
        "10":{"kind":"policy_path_definition","requirements":[8,9]}
    }});
    let original = serde_json::to_vec(&graph).unwrap();
    fs::write(&initial, &original).unwrap();
    let mut modified = graph;
    modified["nodes"]["10"]["requirements"] = json!([8]);
    let modified = serde_json::to_vec(&modified).unwrap();
    fs::write(revised, &modified).unwrap();
    let from = json!({"snapshot":"initial.spg.json","sha256":super::sha256(&original)});
    let to = json!({"snapshot":"revised.spg.json","sha256":super::sha256(&modified)});
    let path = temp.path().join("consumer.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, imported) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
        {"op":"import_module","module":"reader","snapshot":from["snapshot"],"sha256":from["sha256"]}]}),
    );
    assert!(!failed, "{imported}");
    let retained = |snapshot: &std::path::Path| -> serde_json::Value {
        let graph: serde_json::Value =
            serde_json::from_slice(&fs::read(snapshot).unwrap()).unwrap();
        json!(
            graph["nodes"]
                .as_object()
                .unwrap()
                .iter()
                .filter_map(|(id, node)| (node["statement"] == "No named writes").then_some(id))
                .collect::<Vec<_>>()
        )
    };
    let installed = retained(&path);
    assert_eq!(installed.as_array().unwrap().len(), 1);
    for (revision, old, new) in [(1, &from, &to), (2, &to, &from)] {
        let (failed, updated) = tool(
            &mut session,
            "apply",
            json!({"revision":revision,"edits":[
            {"op":"update_module","module":"reader","from":old,"to":new}]}),
        );
        assert!(!failed, "{updated}");
        assert_eq!(retained(&path), installed);
    }
    session.close();
}

#[test]
fn a_module_update_preserves_wire_contracts_for_every_published_stamp() {
    let temp = tempfile::tempdir().unwrap();
    let initial = json!({"format":1,"revision":1,"next_id":11,"entry":null,"nodes":{
        "1":{"kind":"module","name":"reader","functions":[],"exports":[],"records":[4],"formats":[10]},
        "2":{"kind":"record_field","name":"start","ty":"i32"},
        "3":{"kind":"record_field","name":"end","ty":"i32"},
        "4":{"kind":"record_type","name":"interval","fields":[2,3]},
        "5":{"kind":"record_field","name":"origin","ty":"i64"},
        "6":{"kind":"record_field","name":"length","ty":"i64"},
        "7":{"kind":"record_type","name":"measures","fields":[5,6]},
        "8":{"kind":"record_projection","name":"extent","source":4,"view":7,"axes":[2,3],
            "rows":[{"field":5,"factors":[1,0],"offset":0},{"field":6,"factors":[-1,1],"offset":0}]},
        "9":{"kind":"binary_record_layout","name":"version_one","record":4,"width":24,
            "stamp":[77,90,76,1],"fields":[{"field":2,"offset":4,"endian":"big"},
            {"field":3,"offset":8,"endian":"little"}],
            "observations":[{"projection":8,"field":6,"offset":16,"endian":"little","nonnegative":true}]},
        "10":{"kind":"binary_layout_family","name":"interval_on_disk","members":[{"layout":9,"writable":true}]}
    }});
    let snapshot = |name: &str, graph: &serde_json::Value| {
        let bytes = serde_json::to_vec(graph).unwrap();
        fs::write(temp.path().join(name), &bytes).unwrap();
        json!({"snapshot":name,"sha256":super::sha256(&bytes)})
    };
    let old = snapshot("initial.spg.json", &initial);
    let mut revised = initial.clone();
    revised["revision"] = json!(2);
    revised["next_id"] = json!(13);
    let mut next_layout = revised["nodes"]["9"].clone();
    next_layout["name"] = json!("version_two");
    next_layout["stamp"][3] = json!(2);
    next_layout["fields"][0]["endian"] = json!("little");
    revised["nodes"]["11"] = next_layout;
    revised["nodes"]["9"]["fields"]
        .as_array_mut()
        .unwrap()
        .reverse();
    revised["nodes"]["8"]["axes"] = json!([3, 2]);
    revised["nodes"]["8"]["rows"] = json!([
        {"field":6,"factors":[1,-1],"offset":0},{"field":5,"factors":[0,1],"offset":0}]);
    revised["nodes"]["4"]["fields"] = json!([2, 3, 12]);
    revised["nodes"]["12"] = json!({"kind":"record_field","name":"edition","ty":"i32","default":1});
    revised["nodes"]["10"]["members"] =
        json!([{"layout":11,"writable":true},{"layout":9,"writable":true}]);
    let newer = snapshot("revised.spg.json", &revised);

    let path = temp.path().join("consumer.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let component = |format| {
        json!({"format":1,"entry":null,"dependencies":[{
            "module":"reader","source":old,"bindings":{
                "20":{"kind":"binary_format","name":format},
                "21":{"kind":"record","name":"interval"}
            }
        }],"nodes":{
            "1":{"kind":"parameter","name":"bytes","ty":"byte_view"},
            "2":{"kind":"block","statements":[]},
            "3":{"kind":"read","binding":1},
            "4":{"kind":"size","value":0},
            "5":{"kind":"read_binary_record","layout":20,"source":3,"offset":4,
                "outcome":{"sum":6,"decoded":7,"invalid":8}},
            "6":{"kind":"sum_type","name":"outcome","variants":[7,8]},
            "7":{"kind":"sum_variant","name":"decoded","payload":{"record":21}},
            "8":{"kind":"sum_variant","name":"invalid"},
            "9":{"kind":"function","name":"decode_interval","params":[1],"body":2,"result":5,"returns":{"sum":6}}
        }})
    };
    let component_path = temp.path().join("client.component.json");
    let assemble = json!({"op":"assemble_component","component":"client.component.json"});
    fs::write(&component_path, component("version_one").to_string()).unwrap();
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[assemble]}),
    );
    assert!(
        failed && diagnostic(&rejected, "unresolved_component_binding"),
        "{rejected}"
    );
    assert!(!path.exists());
    fs::write(&component_path, component("interval_on_disk").to_string()).unwrap();
    let (failed, imported) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
        {"op":"import_module","module":"reader","snapshot":old["snapshot"],"sha256":old["sha256"]},
        assemble]}),
    );
    assert!(!failed, "{imported}");
    let format = &imported["refactorings"][0]["imported_module"]["formats"]["interval_on_disk"];
    assert!(format.is_u64(), "{imported}");
    let update = |revision, from: &serde_json::Value, to: &serde_json::Value| json!({"revision":revision,"edits":[{"op":"update_module","module":"reader","from":from,"to":to}]});
    let saved = fs::read(&path).unwrap();
    let mut standalone = initial["nodes"]["9"].clone();
    standalone["name"] = json!("interval_on_disk");
    for (index, (field, changed)) in [
        ("/nodes/9/fields/0/offset", json!(12)),
        ("/nodes/9/fields/0/endian", json!("little")),
        ("/nodes/8/rows/1/offset", json!(1)),
        ("/nodes/9/observations/0/nonnegative", json!(false)),
        ("/nodes/10/members/0", json!({"layout":9})),
        ("/nodes/10", standalone),
        ("/nodes/1/formats", json!([])),
    ]
    .into_iter()
    .enumerate()
    {
        let mut incompatible = initial.clone();
        *incompatible.pointer_mut(field).unwrap() = changed;
        let after = snapshot(&format!("changed-{index}.spg.json"), &incompatible);
        let (failed, rejected) = tool(&mut session, "apply", update(1, &old, &after));
        assert!(
            failed && diagnostic(&rejected, "module_format_changed"),
            "{field}: {rejected}"
        );
        assert_eq!(fs::read(&path).unwrap(), saved);
    }
    let (failed, updated) = tool(&mut session, "apply", update(1, &old, &newer));
    assert!(!failed, "{updated}");
    assert_eq!(
        &updated["refactorings"][0]["updated_module"]["formats"]["interval_on_disk"],
        format
    );
    let saved = fs::read(&path).unwrap();
    revised["nodes"]["10"]["members"] = json!([{"layout":9,"writable":true}]);
    let lost_stamp = snapshot("lost-stamp.spg.json", &revised);
    let (failed, rejected) = tool(&mut session, "apply", update(2, &newer, &lost_stamp));
    assert!(
        failed && diagnostic(&rejected, "module_format_changed"),
        "{rejected}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);
    session.close();
}

#[test]
fn updating_a_module_protects_peer_formats_that_share_its_layouts() {
    let temp = tempfile::tempdir().unwrap();
    let initial = json!({"format":1,"revision":1,"next_id":8,"entry":null,"nodes":{
        "1":{"kind":"module","name":"producer","functions":[],"exports":[],"records":[3],"formats":[5]},
        "2":{"kind":"record_field","name":"value","ty":"i32"},
        "3":{"kind":"record_type","name":"measurement","fields":[2]},
        "4":{"kind":"binary_record_layout","name":"wire","record":3,"width":8,
            "stamp":[77,90,76,1],"fields":[{"field":2,"offset":4,"endian":"big"}]},
        "5":{"kind":"binary_layout_family","name":"producer_formats","members":[{"layout":4}]},
        "6":{"kind":"module","name":"other","functions":[],"exports":[],"formats":[7]},
        "7":{"kind":"binary_layout_family","name":"other_formats","members":[{"layout":4}]}
    }});
    let snapshot = |name: &str, graph: &serde_json::Value| {
        let bytes = serde_json::to_vec(graph).unwrap();
        fs::write(temp.path().join(name), &bytes).unwrap();
        json!({"snapshot":name,"sha256":super::sha256(&bytes)})
    };
    let old = snapshot("initial.spg.json", &initial);
    let mut revised = initial.clone();
    revised["next_id"] = json!(9);
    revised["nodes"]["8"] = initial["nodes"]["4"].clone();
    revised["nodes"]["8"]["name"] = json!("next");
    revised["nodes"]["8"]["stamp"][3] = json!(2);
    revised["nodes"]["5"]["members"] = json!([{"layout":4},{"layout":8}]);
    let good = snapshot("add-new-layout.spg.json", &revised);
    // The producer could still read its old stamp through 8, but the other
    // module would silently reinterpret the original layout 4.
    revised["nodes"]["4"]["stamp"][3] = json!(2);
    revised["nodes"]["8"]["stamp"][3] = json!(1);
    let bad = snapshot("move-old-stamp.spg.json", &revised);

    let path = temp.path().join("consumer.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, imported) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
        {"op":"import_module","module":"other","snapshot":old["snapshot"],"sha256":old["sha256"]}]}),
    );
    assert!(!failed, "{imported}");
    let peer = &imported["refactorings"][0]["imported_module"]["formats"]["other_formats"];
    let saved = fs::read(&path).unwrap();
    let update = |to| {
        json!({"revision":1,"edits":[
        {"op":"update_module","module":"producer","from":old,"to":to}]})
    };
    let (failed, rejected) = tool(&mut session, "apply", update(bad));
    assert!(
        failed && diagnostic(&rejected, "module_format_changed"),
        "{rejected}"
    );
    assert_eq!(&rejected["diagnostics"][0]["node"], peer);
    assert_eq!(fs::read(&path).unwrap(), saved);
    let (failed, updated) = tool(&mut session, "apply", update(good));
    assert!(!failed, "{updated}");
    session.close();
}

#[test]
fn a_module_update_preserves_the_element_type_of_a_public_array_view() {
    let temp = tempfile::tempdir().unwrap();
    let initial = json!({"format":1,"revision":1,"next_id":9,"entry":null,"nodes":{
        "1":{"kind":"array_view_type","name":"counts","element":{"record":7}},
        "2":{"kind":"parameter","name":"counts","ty":{"array_view":1}},
        "3":{"kind":"block","statements":[]},
        "4":{"kind":"i32","value":0},
        "5":{"kind":"function","name":"inspect","params":[2],"body":3,"result":4,"returns":"i32"},
        "6":{"kind":"module","name":"reader","functions":[5],"exports":[5]},
        "7":{"kind":"record_type","name":"count","fields":[8]},
        "8":{"kind":"record_field","name":"value","ty":"i32"}
    }});
    let snapshot = |name: &str, graph: &serde_json::Value| {
        let bytes = serde_json::to_vec(graph).unwrap();
        fs::write(temp.path().join(name), &bytes).unwrap();
        json!({"snapshot":name,"sha256":super::sha256(&bytes)})
    };
    let old = snapshot("old.spg.json", &initial);
    let mut revised = initial;
    revised["revision"] = json!(2);
    revised["nodes"]["4"]["value"] = json!(1);
    let compatible = snapshot("revised.spg.json", &revised);
    revised["revision"] = json!(3);
    revised["nodes"]["6"]["opaque_records"] = json!([7]);
    let sealed = snapshot("sealed.spg.json", &revised);
    revised["nodes"]["8"]["ty"] = json!("i64");
    let changed_while_sealing = snapshot("changed-while-sealing.spg.json", &revised);
    revised["revision"] = json!(4);
    revised["nodes"]["8"]["ty"] = json!("i32");
    revised["nodes"]["1"]["element"] = json!("i64");
    let incompatible = snapshot("changed.spg.json", &revised);

    let path = temp.path().join("consumer.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let component = |index| {
        json!({"format":1,"entry":null,"dependencies":[{
            "module":"reader","source":old,"bindings":{
                "20":{"kind":"function","name":"inspect"},
                "21":{"kind":"parameter_type","function":"inspect","index":index}
            }
        }],"nodes":{
            "1":{"kind":"parameter","name":"counts","ty":{"array_view":21}},
            "2":{"kind":"block","statements":[]},
            "3":{"kind":"read","binding":1},
            "4":{"kind":"call","function":20,"args":[3]},
            "5":{"kind":"function","name":"relay","params":[1],"body":2,"result":4,"returns":"i32"}
        }})
    };
    let file = temp.path().join("relay.component.json");
    let assemble = json!({"revision":0,"edits":[{
        "op":"assemble_component","component":"relay.component.json"
    }]});
    fs::write(&file, component(1).to_string()).unwrap();
    let (failed, rejected) = tool(&mut session, "apply", assemble.clone());
    assert!(
        failed && diagnostic(&rejected, "unresolved_component_binding"),
        "{rejected}"
    );
    assert!(!path.exists());
    fs::write(&file, component(0).to_string()).unwrap();
    let (failed, imported) = tool(&mut session, "apply", assemble);
    assert!(!failed, "{imported}");
    let (failed, updated) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[{"op":"update_module","module":"reader",
            "from":old,"to":compatible}]}),
    );
    assert!(!failed, "{updated}");
    let saved = fs::read(&path).unwrap();
    let graph: serde_json::Value = serde_json::from_slice(&saved).unwrap();
    let view: u32 = graph["nodes"]
        .as_object()
        .unwrap()
        .iter()
        .find(|(_, node)| node["kind"] == "array_view_type")
        .unwrap()
        .0
        .parse()
        .unwrap();
    let (failed, lookup) = tool(
        &mut session,
        "nodes",
        json!({"subtree":view,"matching":{"name":"counts"}}),
    );
    assert!(!failed, "{lookup}");
    assert_eq!(
        lookup["subtree"]["nodes"].as_array().unwrap().len(),
        1,
        "{lookup}"
    );
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[{"op":"update_module","module":"reader",
            "from":compatible,"to":changed_while_sealing}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "module_api_changed"),
        "{rejected}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);
    let (failed, sealed_update) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[{"op":"update_module","module":"reader",
            "from":compatible,"to":sealed}]}),
    );
    assert!(!failed, "{sealed_update}");
    let saved = fs::read(&path).unwrap();
    let (failed, rejected) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":[{"op":"update_module","module":"reader",
            "from":sealed,"to":incompatible}]}),
    );
    assert!(
        failed && diagnostic(&rejected, "module_api_changed"),
        "{rejected}"
    );
    assert_eq!(fs::read(&path).unwrap(), saved);
    session.close();
}

#[test]
fn a_module_update_preserves_existing_public_parameter_roles() {
    let temp = tempfile::tempdir().unwrap();
    let old = json!({"format":1,"revision":1,"next_id":5,"entry":null,"nodes":{
        "1":{"kind":"module","name":"reader","functions":[],"exports":[]},
        "2":{"kind":"parameter_role","key":"reader/source","name":"source","ty":"path"},
        "3":{"kind":"parameter_role","key":"reader/backup","name":"backup","ty":"path"},
        "4":{"kind":"requirement","targets":[1],"retained":true,"statement":"Read only the source",
             "allowed_file_effects":[{"effect":"read","role":2}]}
    }});
    let mut first_export = old.clone();
    first_export["revision"] = json!(2);
    first_export["next_id"] = json!(12);
    first_export["nodes"].as_object_mut().unwrap().extend([
        ("1", json!({"kind":"module","name":"reader","functions":[11],"exports":[11]})),
        ("5", json!({"kind":"parameter","name":"input","ty":"path","role":2})),
        ("6", json!({"kind":"parameter","name":"spare","ty":"path","role":3})),
        ("7", json!({"kind":"policy_path","requirements":[4]})),
        ("8", json!({"kind":"byte_buffer","name":"data","source":7})),
        ("9", json!({"kind":"block","statements":[8]})),
        ("10", json!({"kind":"byte_len","buffer":8})),
        ("11", json!({"kind":"function","name":"length","params":[5,6],"body":9,"result":10,"returns":"i32"})),
    ].into_iter().map(|(id, node)| (id.to_owned(), node)));
    let mut swapped = first_export.clone();
    swapped["revision"] = json!(3);
    swapped["nodes"]["11"]["params"] = json!([6, 5]);
    let mut refreshed = first_export.clone();
    refreshed["revision"] = json!(3);
    refreshed["next_id"] = json!(14);
    let nodes = refreshed["nodes"].as_object_mut().unwrap();
    let primary = nodes.remove("5").unwrap();
    let spare = nodes.remove("6").unwrap();
    nodes.insert("12".into(), primary);
    nodes.insert("13".into(), spare);
    refreshed["nodes"]["11"]["params"] = json!([12, 13]);
    let save = |filename, graph| {
        let bytes = serde_json::to_vec(&graph).unwrap();
        fs::write(temp.path().join(filename), &bytes).unwrap();
        json!({"snapshot":filename,"sha256":super::sha256(&bytes)})
    };
    let old = save("empty.spg.json", old);
    let first_export = save("first.spg.json", first_export);
    let swapped = save("swapped.spg.json", swapped);
    let refreshed = save("refreshed.spg.json", refreshed);
    let host = temp.path().join("consumer.spg.json");
    let mut session = Session::open_as("mcp", &host);
    initialize(&mut session, "2025-11-25");
    let (failed, imported) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[{
            "op":"import_module","module":"reader","snapshot":old["snapshot"],"sha256":old["sha256"]
        }]}),
    );
    assert!(!failed, "{imported}");
    let update = |from, to| json!({"op":"update_module","module":"reader","from":from,"to":to});
    let (failed, installed) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[update(&old,&first_export)]}),
    );
    assert!(!failed, "{installed}");
    let approved = fs::read(&host).unwrap();
    let graph: serde_json::Value = serde_json::from_slice(&approved).unwrap();
    let role = graph["nodes"]
        .as_object()
        .unwrap()
        .iter()
        .find(|(_, node)| node["kind"] == "parameter_role" && node["key"] == "reader/source")
        .and_then(|(id, _)| id.parse::<u32>().ok())
        .unwrap();
    let (failed, found) = tool(
        &mut session,
        "overview",
        json!({"view":"public_api","module":"reader",
        "for_call":{"require_retained":true,"allowed_file_effects":[{"effect":"read","role":role}]}}),
    );
    assert!(!failed && found["status"] == "unique", "{found}");
    assert_eq!(found["entry"]["parameters"][0]["role"], role);
    let (failed, refused) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[update(&first_export,&swapped)]}),
    );
    assert!(
        failed && diagnostic(&refused, "module_api_changed"),
        "{refused}"
    );
    assert_eq!(fs::read(&host).unwrap(), approved);
    let length = &installed["refactorings"][0]["updated_module"]["exports"]["length"];
    let key = length.as_u64().unwrap().to_string();
    let params = &graph["nodes"][&key]["params"];
    let next = graph["next_id"].as_u64().unwrap();
    let (failed, bound) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[
            insert(json!({"kind":"parameter","name":"source","ty":"path"})),
            insert(json!({"kind":"parameter","name":"backup","ty":"path"})),
            insert(json!({"kind":"read","binding":next})),
            insert(json!({"kind":"read","binding":next+1})),
            insert(json!({"kind":"call","function":length,"args":[
                {"parameter":params[1],"value":next+3},{"parameter":params[0],"value":next+2}
            ]})),
            insert(json!({"kind":"block","statements":[]})),
            insert(json!({"kind":"function","name":"consumer","params":[next,next+1],
                "body":next+5,"result":next+4,"returns":"i32"}))
        ]}),
    );
    assert!(!failed, "{bound}");
    let (failed, updated) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":[update(&first_export,&refreshed)]}),
    );
    assert!(!failed, "{updated}");
    let after: serde_json::Value = serde_json::from_slice(&fs::read(&host).unwrap()).unwrap();
    let new_params = &after["nodes"][&key]["params"];
    assert_ne!(new_params, params);
    assert_eq!(
        after["nodes"][(next + 4).to_string()]["args"],
        json!([{"parameter":new_params[1],"value":next+3},{"parameter":new_params[0],"value":next+2}])
    );
    session.close();
}

#[test]
fn separate_module_imports_share_the_declared_parameter_role() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("source.spg.json");
    let mut author = Session::open(&source);
    author.ok(json!({"op":"begin","revision":0}));
    let role = author
        .insert(json!({"kind":"parameter_role","key":"files/input","name":"input","ty":"path"}));
    let mut exports = Vec::new();
    for module in ["left", "right", "combined"] {
        let param =
            author.insert(json!({"kind":"parameter","name":"path","ty":"path","role":role}));
        let body = empty_block(&mut author);
        let result = if module == "combined" {
            let calls: Vec<_> = exports
                .iter()
                .map(|function| {
                    let path = author.insert(json!({"kind":"read","binding":param}));
                    author.insert(json!({"kind":"call","function":function,"args":[path]}))
                })
                .collect();
            author.insert(json!({"kind":"binary","op":"add","left":calls[0],"right":calls[1]}))
        } else {
            author.insert(json!({"kind":"i32","value":1}))
        };
        let function = author.insert(json!({"kind":"function","name":module,"params":[param],
            "body":body,"result":result,"returns":"i32"}));
        author.insert(
            json!({"kind":"module","name":module,"functions":[function],"exports":[function]}),
        );
        exports.push(function);
    }
    author.ok(json!({"op":"commit"}));
    author.close();
    let original = fs::read(source).unwrap();
    let sha256 = super::sha256(&original);
    let host = temp.path().join("consumer.spg.json");
    let mut consumer = Session::open_as("mcp", &host);
    initialize(&mut consumer, "2025-11-25");
    for (revision, module) in ["left", "right", "combined"].into_iter().enumerate() {
        let (failed, imported) = tool(
            &mut consumer,
            "apply",
            json!({"revision":revision,"edits":[{
                "op":"import_module","snapshot":"source.spg.json","module":module,"sha256":sha256
            }]}),
        );
        assert!(!failed, "{imported}");
    }
    let before = fs::read(&host).unwrap();
    let graph: serde_json::Value = serde_json::from_slice(&before).unwrap();
    let nodes = graph["nodes"].as_object().unwrap();
    let roles: Vec<_> = nodes
        .iter()
        .filter(|(_, node)| node["kind"] == "parameter_role")
        .collect();
    assert_eq!(roles.len(), 1);
    let local = roles[0].0.parse::<u32>().unwrap();
    assert_eq!(
        nodes
            .values()
            .filter(|node| node["kind"] == "parameter" && node["role"] == local)
            .count(),
        3
    );
    let mut changed: serde_json::Value = serde_json::from_slice(&original).unwrap();
    let all = changed["nodes"].as_object_mut().unwrap();
    let result = all[&exports[2].to_string()]["result"].to_string();
    all.get_mut(&result).unwrap()["op"] = json!("subtract");
    let modified = serde_json::to_vec(&changed).unwrap();
    fs::write(temp.path().join("updated.spg.json"), &modified).unwrap();
    let (failed, updated) = tool(
        &mut consumer,
        "apply",
        json!({"revision":3,"edits":[{
            "op":"update_module","module":"combined",
            "from":{"snapshot":"source.spg.json","sha256":sha256},
            "to":{"snapshot":"updated.spg.json","sha256":super::sha256(&modified)}
        }]}),
    );
    assert!(!failed, "{updated}");

    let invalid = json!({"format":1,"revision":1,"next_id":7,"entry":null,"nodes":{
        "1":{"kind":"parameter_role","key":"files/input","name":"flag","ty":"bool"},
        "2":{"kind":"parameter","name":"flag","ty":"bool","role":1},
        "3":{"kind":"block","statements":[]},
        "4":{"kind":"i32","value":1},
        "5":{"kind":"function","name":"incompatible","params":[2],"body":3,"result":4,"returns":"i32"},
        "6":{"kind":"module","name":"incompatible","functions":[5],"exports":[5]}
    }});
    let bytes = serde_json::to_vec(&invalid).unwrap();
    fs::write(temp.path().join("incompatible.spg.json"), &bytes).unwrap();
    let approved = fs::read(&host).unwrap();
    let (failed, refused) = tool(
        &mut consumer,
        "apply",
        json!({"revision":4,"edits":[{
            "op":"import_module","module":"incompatible","snapshot":"incompatible.spg.json",
            "sha256":super::sha256(&bytes)
        }]}),
    );
    assert!(
        failed && diagnostic(&refused, "module_dependency_conflict"),
        "{refused}"
    );
    assert_eq!(fs::read(&host).unwrap(), approved);
    consumer.close();
}

#[test]
fn module_update_keeps_an_independently_declared_role_after_its_last_use() {
    let temp = tempfile::tempdir().unwrap();
    let graph = json!({"format":1,"revision":1,"next_id":12,"entry":null,"nodes":{
        "1":{"kind":"parameter_role","key":"test/input","name":"input","ty":"path"},
        "2":{"kind":"parameter","name":"file","ty":"path","role":1},
        "3":{"kind":"block","statements":[]},
        "4":{"kind":"i32","value":1},
        "5":{"kind":"function","name":"private","params":[2],"body":3,"result":4,"returns":"i32"},
        "6":{"kind":"module","name":"provider","functions":[5],"exports":[]},
        "7":{"kind":"parameter","name":"file","ty":"path","role":1},
        "8":{"kind":"block","statements":[]},
        "9":{"kind":"i32","value":1},
        "10":{"kind":"function","name":"public","params":[7],"body":8,"result":9,"returns":"i32"},
        "11":{"kind":"module","name":"reader","functions":[10],"exports":[10]}
    }});
    let save = |filename: &str, graph: &serde_json::Value| {
        let bytes = serde_json::to_vec(graph).unwrap();
        fs::write(temp.path().join(filename), &bytes).unwrap();
        json!({"snapshot":filename,"sha256":super::sha256(&bytes)})
    };
    let original = save("original.spg.json", &graph);
    let mut renamed = graph.clone();
    renamed["nodes"]["1"]["name"] = json!("source");
    let renamed = save("renamed.spg.json", &renamed);
    let mut revised = graph;
    revised["nodes"]["6"]["functions"] = json!([]);
    let revised = save("revised.spg.json", &revised);
    let path = temp.path().join("host.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let (failed, seed) = tool(
        &mut session,
        "apply",
        json!({"revision":0,"edits":[
            {"op":"insert","node":{"kind":"module","name":"local","functions":[],"exports":[]}},
            {"op":"insert","node":{"kind":"parameter_role","key":"test/input","name":"local input","ty":"path"}}
        ]}),
    );
    assert!(!failed, "{seed}");
    let role = &seed["inserted"][1]["id"];
    let import = |name, source: &serde_json::Value| {
        json!({"op":"import_module","module":name,
        "snapshot":source["snapshot"],"sha256":source["sha256"]})
    };
    let (failed, attached) = tool(
        &mut session,
        "apply",
        json!({"revision":1,"edits":[import("provider", &original)]}),
    );
    assert!(!failed, "{attached}");
    let (failed, updated) = tool(
        &mut session,
        "apply",
        json!({"revision":2,"edits":[{
            "op":"update_module","module":"provider","from":original,"to":revised
        }]}),
    );
    assert!(!failed, "{updated}");
    let (failed, attached) = tool(
        &mut session,
        "apply",
        json!({"revision":3,"edits":[import("reader", &renamed)]}),
    );
    assert!(!failed, "{attached}");
    let saved: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let nodes = saved["nodes"].as_object().unwrap();
    let roles: Vec<_> = nodes
        .iter()
        .filter(|(_, node)| node["kind"] == "parameter_role")
        .collect();
    assert_eq!(roles.len(), 1);
    assert_eq!(roles[0].0, &role.to_string());
    assert_eq!(roles[0].1["name"], "local input");
    assert!(nodes.values().all(|node| node["name"] != "private"));
    session.close();
}

#[test]
fn binding_path_holes_checks_the_whole_edit_and_intersected_scope() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("binding.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let mut readers = Vec::new();
    for (name, count) in [("one_path", 1), ("two_paths", 2), ("private", 1)] {
        let params: Vec<_> = (0..count)
            .map(|index| {
                session
                    .insert(json!({"kind":"parameter","name":format!("input{index}"),"ty":"path"}))
            })
            .collect();
        let source = session.insert(json!({"kind":"hole","ty":"path"}));
        let buffer = session.insert(json!({"kind":"byte_buffer","name":"data","source":source}));
        let body = session.insert(json!({"kind":"block","statements":[buffer]}));
        let result = session.insert(json!({"kind":"byte_len","buffer":buffer}));
        readers.push((
            session.insert(
                json!({"kind":"function","name":name,"params":params,"returns":"i32",
            "body":body,"result":result}),
            ),
            source,
        ));
    }
    let members: Vec<_> = readers.iter().map(|(id, _)| id).collect();
    let module = session.insert(json!({"kind":"module","name":"readers",
        "functions":members,"exports":&members[..2]}));
    let broad = session.insert(json!({"kind":"requirement","targets":[module,readers[2].0],
        "statement":"Allow named reads","allowed_file_effects":["read"]}));
    let narrow = session.insert(
        json!({"kind":"requirement","targets":[module],"statement":"Use the first argument",
        "allowed_file_effects":[{"effect":"read","argument":0}]}),
    );

    let refused = session.ask(json!({"op":"bind_file_paths","requirements":[broad]}));
    assert_eq!(refused["ok"], false, "{refused}");
    assert!(diagnostic(&refused, "policy_path_not_unique"), "{refused}");
    assert_eq!(refused["diagnostics"][0]["node"], readers[1].1);
    for (_, source) in &readers {
        let draft = session.ok(json!({"op":"inspect","view":"draft","node":source}));
        assert_eq!(draft["node"]["kind"], "hole");
    }
    let bound = session.ok(json!({"op":"bind_file_paths","requirements":[broad,narrow]}));
    assert_eq!(bound["bound_file_paths"], 2);
    session.ok(json!({"op":"commit"}));
    let saved: serde_json::Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    let excluded = readers[2].1.to_string();
    assert_eq!(saved["nodes"][excluded]["kind"], "hole");
    session.close();
}

#[test]
fn a_module_shares_dense_path_proofs_only_within_their_scope() {
    const BITS: usize = 6;
    const PATHS: usize = 1 << BITS;
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("roles.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    let module =
        session.insert(json!({"kind":"module","name":"reports","functions":[],"exports":[]}));
    let mut policies = Vec::new();
    for bit in 0..BITS {
        for equals in [false, true] {
            let allow: Vec<_> = (0..PATHS)
                .filter(|argument| (argument & (1 << bit) != 0) == equals)
                .map(|argument| json!({"effect":"read","argument":argument}))
                .collect();
            policies.push(session.insert(json!({"kind":"requirement","targets":[module],
                "statement":"Constrain a selection bit",
                "allowed_file_effects":{"when":{"argument":PATHS+bit,"equals":equals},"allow":allow}})));
        }
    }
    let mut exports = Vec::new();
    for index in 0..48 {
        let role = session.insert(
            json!({"kind":"parameter_role","key":format!("reports/context{index}"),
            "name":"context","ty":"bool"}),
        );
        let params: Vec<_> = (0..PATHS + BITS)
            .map(|argument| {
                let ty = if argument < PATHS { "path" } else { "bool" };
                let mut formal =
                    json!({"kind":"parameter","name":format!("argument{argument}"),"ty":ty});
                if argument == PATHS + BITS - 1 {
                    formal["role"] = role.clone();
                }
                session.insert(formal)
            })
            .collect();
        let path = session.insert(json!({"kind":"policy_path","requirements":policies}));
        let buffer = session.insert(json!({"kind":"byte_buffer","name":"data","source":path}));
        let result = session.insert(json!({"kind":"byte_len","buffer":buffer}));
        let body = session.insert(json!({"kind":"block","statements":[buffer]}));
        exports.push(session.insert(
            json!({"kind":"function","name":format!("reader{index}"),"params":params,
            "body":body,"result":result,"returns":"i32"}),
        ));
    }
    let set_exports = |list: &[serde_json::Value]| {
        json!({"op":"replace","id":module,"node":{
        "kind":"module","name":"reports","functions":exports,"exports":list}})
    };
    session.ok(set_exports(&exports));
    session.ok(json!({"op":"commit"}));

    let positional: serde_json::Value =
        serde_json::from_slice(&fs::read(&snapshot).unwrap()).unwrap();
    session.ok(json!({"op":"begin","revision":1}));
    let roles: Vec<_> = (0..PATHS + BITS)
        .map(|index| {
            let ty = if index < PATHS { "path" } else { "bool" };
            session.insert(
                json!({"kind":"parameter_role","name":format!("choice{index}"),
            "key":format!("reports/choice{index}"),"ty":ty}),
            )
        })
        .collect();
    for (index, id) in policies.iter().enumerate() {
        let bit = index / 2;
        let equals = index % 2 != 0;
        let allow: Vec<_> = (0..PATHS)
            .filter(|argument| (argument & (1 << bit) != 0) == equals)
            .map(|argument| json!({"effect":"read","role":roles[argument]}))
            .collect();
        let mut rule = positional["nodes"][id.to_string()].clone();
        rule["allowed_file_effects"] =
            json!({"when":{"role":roles[PATHS+bit],"equals":equals},"allow":allow});
        session.ok(json!({"op":"replace","id":id,"node":rule}));
    }
    for (offset, function) in exports.iter().enumerate() {
        let mut definition = positional["nodes"][function.to_string()].clone();
        let params = definition["params"].as_array_mut().unwrap();
        for (parameter, role) in params.iter().zip(&roles) {
            let mut formal = positional["nodes"][parameter.to_string()].clone();
            formal["role"] = role.clone();
            session.ok(json!({"op":"replace","id":parameter,"node":formal}));
        }
        params.rotate_left(offset);
        session.ok(json!({"op":"replace","id":function,"node":definition}));
    }
    session.ok(json!({"op":"commit"}));

    let approved = fs::read(&snapshot).unwrap();
    session.ok(json!({"op":"begin","revision":2}));
    session.ok(set_exports(&exports[..exports.len() - 1]));
    let result = session.ask(json!({"op":"commit"}));
    assert_eq!(result["ok"], false, "{result}");
    assert!(diagnostic(&result, "invalid_policy_path"), "{result}");
    assert_eq!(fs::read(snapshot).unwrap(), approved);
    session.close();
}

#[test]
fn a_larger_role_ordered_plan_keeps_an_existing_signature_ordered_selection() {
    let temp = tempfile::tempdir().unwrap();
    let snapshot = temp.path().join("order.spg.json");
    let mut session = Session::open(&snapshot);
    session.ok(json!({"op":"begin","revision":0}));
    // This partition has different decision tree sizes when the first
    // four guard ties are broken in opposite orders.
    let partition = [
        "0**0", "1000", "11**", "1010", "*001", "0101", "0*11", "1011",
    ];
    let cubes: Vec<_> = (0..16)
        .flat_map(|prefix| partition.map(|suffix| format!("{suffix}{prefix:04b}")))
        .collect();
    let paths: Vec<_> = (0..cubes.len())
        .map(|i| {
            session.insert(
                json!({"kind":"parameter_role","key":format!("orders/path{i}"),
            "name":format!("path{i}"),"ty":"path"}),
            )
        })
        .collect();
    let guards: std::collections::BTreeMap<_, _> = "DCBAEFGH"
        .chars()
        .map(|name| {
            let role = session.insert(
                json!({"kind":"parameter_role","key":format!("orders/{name}"),
            "name":name,"ty":"bool"}),
            );
            (name, role)
        })
        .collect();
    let mut params: Vec<_> = paths
        .iter()
        .enumerate()
        .map(|(i, role)| {
            session.insert(
                json!({"kind":"parameter","name":format!("path{i}"),"ty":"path","role":role}),
            )
        })
        .collect();
    params.extend("ABCDEFGH".chars().map(|name| {
        session.insert(json!({"kind":"parameter","name":name,"ty":"bool","role":guards[&name]}))
    }));
    let body = empty_block(&mut session);
    let result = session.insert(json!({"kind":"i32","value":0}));
    let function = session.insert(json!({"kind":"function","name":"read","params":params,
        "body":body,"result":result,"returns":"i32"}));
    let mut policies = Vec::new();
    for (index, name) in "ABCDEFGH".chars().enumerate() {
        for equals in [false, true] {
            let bit = b'0' + u8::from(equals);
            let allow: Vec<_> = paths
                .iter()
                .zip(&cubes)
                .filter(|(_, cube)| cube.as_bytes()[index] == b'*' || cube.as_bytes()[index] == bit)
                .map(|(role, _)| json!({"effect":"read","role":role}))
                .collect();
            policies.push(session.insert(json!({"kind":"requirement","targets":[function],
                "statement":"Choose the path for the mode",
                "allowed_file_effects":{"when":{"role":guards[&name],"equals":equals},"allow":allow}})));
        }
    }
    let operations: Vec<_> = (0..430)
        .map(|n| {
            let source = session.insert(json!({"kind":"policy_path","requirements":policies}));
            session.insert(json!({"kind":"byte_buffer","name":format!("data{n}"),"source":source}))
        })
        .collect();
    session.ok(json!({"op":"replace","id":body,"node":{"kind":"block","statements":operations}}));
    session.ok(json!({"op":"set_entry","entry":function}));
    session.ok(json!({"op":"commit"}));
    session.close();
}

#[test]
fn opening_format_one_from_a_published_preview_preserves_the_snapshot() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("preview.spg.json");
    let snapshot = include_bytes!("fixtures/preview-format-1.spg.json");
    fs::write(&path, snapshot).unwrap();
    let mut session = Session::open(&path);
    let expected: serde_json::Value = serde_json::from_slice(snapshot).unwrap();
    assert_eq!(session.ok(json!({"op":"inspect"})), expected);
    session.close();
    assert_eq!(fs::read(path).unwrap(), snapshot);
}

#[test]
fn transaction_recovers_and_preserves_ids_across_reload() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open(&path);
    assert!(diagnostic(&session.raw(b"{\xff}"), "malformed_request"));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit","unexpected":1})),
        "malformed_request"
    ));
    let stale = session.ask(json!({"op":"begin","revision":u32::MAX}));
    assert!(diagnostic(&stale, "stale_revision"));
    assert_eq!(
        stale["diagnostics"][0]["revision"],
        json!({"requested":u32::MAX, "current":0})
    );
    session.ok(json!({"op":"begin","revision":0}));
    assert!(diagnostic(
        &session.ask(json!({"op":"set_entry"})),
        "malformed_request"
    ));
    let result = session.insert(json!({"kind":"bool","value":true}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body, result.clone());

    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "type_mismatch"));
    assert_eq!(rejected["diagnostics"][0]["node"], result);
    assert_eq!(
        rejected["diagnostics"][0]["mismatch"],
        json!({"expected":"i32","actual":"bool"})
    );
    assert!(!path.exists());
    assert_eq!(session.ok(json!({"op":"inspect"}))["nodes"], json!({}));
    assert!(diagnostic(
        &session.ask(json!({"op":"replace","id":result,"node":{"kind":"block","statements":[]}})),
        "wrong_replacement_kind"
    ));
    session.ok(json!({"op":"replace","id":result,"node":{"kind":"hole","ty":"i32"}}));

    let analysis = session.ok(json!({"op":"check","view":"draft"}));
    assert_eq!(
        analysis["holes"],
        json!([{"node":result,"ty":"i32","bindings":[],"functions":[main]}])
    );
    assert_eq!(session.ok(json!({"op":"commit"}))["revision"], 1);
    let snapshot = fs::read(&path).unwrap();
    session.close();

    let mut session = Session::open(&path);
    let inspected = session.ok(json!({"op":"inspect","node":result}));
    assert_eq!(inspected["node"], json!({"kind":"hole","ty":"i32"}));
    let rejected = session.ask(json!({"op":"compile","output":temp.path().join("out")}));
    assert!(diagnostic(&rejected, "unfilled_hole"));

    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"remove","id":result}));
    assert_eq!(session.ok(json!({"op":"diff"}))["removed"], json!([result]));
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "missing_child"
    ));
    assert_eq!(fs::read(&path).unwrap(), snapshot);
    session.ok(json!({"op":"rollback"}));
    assert_eq!(session.ok(json!({"op":"inspect","node":result})), inspected);
    session.close();
}

#[test]
fn lock_prevents_concurrent_sessions_and_save_failure_retains_the_draft() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    let mut session = Session::open(&path);
    session.ok(json!({"op":"begin","revision":0}));
    let mut competitor = Session::open(&path);
    assert!(diagnostic(&competitor.response(), "project_busy"));
    assert!(!competitor.child.wait().unwrap().success());

    let result = session.insert(json!({"kind":"i32","value":19}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body, result);
    fs::create_dir(&path).unwrap();
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "save_failed"
    ));
    assert_eq!(session.ok(json!({"op":"inspect"}))["revision"], 0);
    assert_eq!(
        session.ok(json!({"op":"inspect","view":"draft"}))["revision"],
        0
    );
    assert_eq!(
        session.ok(json!({"op":"diff"}))["entry"],
        json!({"before":null,"after":main})
    );
    fs::remove_dir(&path).unwrap();

    assert_eq!(session.ok(json!({"op":"commit"}))["revision"], 1);
    session.close();
    let mut reader = Session::open(&path);
    assert_eq!(reader.ok(json!({"op":"inspect"}))["entry"], main);
    reader.close();
}

#[test]
fn scope_and_containment_are_checked_independently() {
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let zero = session.insert(json!({"kind":"i32","value":0}));
    let local = session.insert(json!({"kind":"let","name":"inner","ty":"i32","value":zero}));
    let nested = session.insert(json!({"kind":"block","statements":[local]}));
    let false_expr = session.insert(json!({"kind":"bool","value":false}));
    let branch = session.insert(json!({
        "kind":"if","condition":false_expr,"then_block":nested,"else_block":nested
    }));
    let body = session.insert(json!({"kind":"block","statements":[branch]}));
    let result = session.insert(json!({"kind":"read","binding":local}));
    entry(&mut session, body, result.clone());
    assert!(diagnostic(
        &session.ask(json!({"op":"commit"})),
        "shared_or_cyclic_child"
    ));

    let otherwise = empty_block(&mut session);
    session.ok(json!({"op":"replace","id":branch,"node":{
        "kind":"if","condition":false_expr,"then_block":nested,"else_block":otherwise
    }}));
    let rejected = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&rejected, "binding_out_of_scope"));
    assert_eq!(rejected["diagnostics"][0]["node"], result);
    session.close();
}

#[test]
fn containment_error_reports_the_broken_edge_before_detached_descendants() {
    let temp = tempfile::tempdir().unwrap();
    let mut session = Session::open(&temp.path().join("sample.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let original_result = session.insert(json!({"kind":"i32","value":0}));
    let body = empty_block(&mut session);
    let main = entry(&mut session, body.clone(), original_result.clone());
    session.ok(json!({"op":"commit"}));
    session.ok(json!({"op":"begin","revision":1}));
    session.ok(json!({"op":"replace","id":main,"node":{
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":body
    }}));
    let result = session.ask(json!({"op":"commit"}));
    let diagnostics = result["diagnostics"].as_array().unwrap();
    assert_eq!(diagnostics.len(), 1);
    assert_eq!(diagnostics[0]["code"], "wrong_child_kind");
    assert_eq!(diagnostics[0]["node"], main);

    let new_result = session.insert(json!({"kind":"i32","value":1}));
    session.ok(json!({"op":"replace","id":main,"node":{
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":new_result
    }}));
    let result = session.ask(json!({"op":"commit"}));
    let diagnostics = result["diagnostics"].as_array().unwrap();
    assert_eq!(diagnostics.len(), 1);
    assert_eq!(diagnostics[0]["code"], "detached_node");
    assert_eq!(diagnostics[0]["node"], original_result);
    assert_eq!(session.ok(json!({"op":"inspect"}))["revision"], 1);
    session.close();
}

#[test]
fn load_rejects_duplicate_ids_and_inconsistent_metadata() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("sample.spg.json");
    fs::write(
        &path,
        br#"{"format":1,"revision":1,"next_id":2,"entry":null,"nodes":{
        "1":{"kind":"i32","value":0},"1":{"kind":"i32","value":1}
    }}"#,
    )
    .unwrap();
    let mut invalid = Session::open(&path);
    assert!(diagnostic(&invalid.response(), "load_failed"));
    assert!(!invalid.child.wait().unwrap().success());

    fs::write(
        &path,
        br#"{"format":99,"revision":1,"next_id":0,"entry":null,"nodes":{}}"#,
    )
    .unwrap();
    let mut invalid = Session::open(&path);
    let response = invalid.response();
    assert!(diagnostic(&response, "unsupported_format"));
    assert!(diagnostic(&response, "invalid_id_sequence"));
    assert!(!invalid.child.wait().unwrap().success());
}

#[test]
fn module_visibility_is_persisted_and_enforced_at_the_call_site() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("modules.spg.json");
    let mut session = Session::open_as("mcp", &path);
    initialize(&mut session, "2025-11-25");
    let mut edits = vec![
        insert(json!({"kind":"i32","value":42})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"helper","params":[],"body":2,"returns":"i32","result":1}),
        ),
        insert(json!({"kind":"call","function":3,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"api","params":[],"body":5,"returns":"i32","result":4}),
        ),
        insert(json!({"kind":"call","function":3,"args":[]})),
        insert(json!({"kind":"block","statements":[]})),
        insert(
            json!({"kind":"function","name":"entry","params":[],"body":8,"returns":"i32","result":7}),
        ),
        insert(json!({"kind":"module","name":"library","functions":[3,6],"exports":[6]})),
        insert(json!({"kind":"module","name":"client","functions":[9],"exports":[]})),
        json!({"op":"set_entry","entry":9}),
    ];
    let (failed, denied) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(failed && diagnostic(&denied, "private_callee"));
    assert_eq!(denied["diagnostics"][0]["node"], 7);
    assert!(!path.exists());

    edits[6] = insert(json!({"kind":"call","function":6,"args":[]}));
    let (failed, accepted) = tool(&mut session, "apply", json!({"revision":0,"edits":edits}));
    assert!(!failed, "{accepted}");
    assert_eq!(accepted["revision"], 1);

    for (id, node, expected) in [
        (
            10,
            json!({"kind":"module","name":"library","functions":[3,6],"exports":[6,9]}),
            "invalid_module_export",
        ),
        (
            10,
            json!({"kind":"module","name":"library","functions":[3,6],"exports":[6,6]}),
            "duplicate_module_export",
        ),
        (
            11,
            json!({"kind":"module","name":"client","functions":[9,3],"exports":[]}),
            "shared_or_cyclic_child",
        ),
        (
            11,
            json!({"kind":"module","name":"client","functions":[9,10],"exports":[]}),
            "wrong_child_kind",
        ),
    ] {
        let (failed, rejected) = tool(
            &mut session,
            "apply",
            json!({"revision":1,"edits":[
                {"op":"replace","id":id,"node":node}
            ]}),
        );
        assert!(failed && diagnostic(&rejected, expected), "{rejected}");
    }

    let (_, overview) = tool(&mut session, "overview", json!({}));
    assert_eq!(
        overview["roots"],
        json!([
            {"id":10,"kind":"module","name":"library","function_count":2,"export_count":1},
            {"id":11,"kind":"module","name":"client","function_count":1,"export_count":0}
        ])
    );
    let (_, members) = tool(&mut session, "overview", json!({"module":10}));
    assert_eq!(members["roots"][0]["id"], 3);
    assert_eq!(members["roots"][0]["exported"], false);
    assert_eq!(members["roots"][1]["id"], 6);
    assert_eq!(members["roots"][1]["exported"], true);
    let (_, selected) = tool(
        &mut session,
        "overview",
        json!({"names":["api","entry"],"module":11}),
    );
    assert_eq!(selected["roots"].as_array().unwrap().len(), 1);
    assert_eq!(selected["roots"][0]["id"], 9);
    let (_, named) = tool(&mut session, "overview", json!({"names":["api"]}));
    assert_eq!(named["roots"][0]["module"], 10);
    assert!(tool(&mut session, "overview", json!({"module":9})).0);

    #[cfg(any(
        all(
            target_os = "macos",
            any(target_arch = "aarch64", target_arch = "x86_64")
        ),
        all(
            target_os = "linux",
            any(target_arch = "aarch64", target_arch = "x86_64"),
            target_env = "gnu"
        )
    ))]
    {
        let _native = native_process_guard();
        let (failed, built) = tool(&mut session, "build", json!({"output":"program"}));
        assert!(!failed, "{built}");
        assert_eq!(
            Command::new(temp.path().join("program"))
                .status()
                .unwrap()
                .code(),
            Some(42)
        );
    }
    session.close();

    let mut raw = Session::open(&path);
    let reopened = raw.ok(json!({"op":"inspect"}));
    assert_eq!(reopened["revision"], 1);
    assert_eq!(reopened["nodes"]["10"]["exports"], json!([6]));
    raw.ok(json!({"op":"begin","revision":1}));
    raw.ok(json!({"op":"replace","id":7,"node":{"kind":"hole","ty":"i32"}}));
    let checked = raw.ok(json!({"op":"check","view":"draft"}));
    assert_eq!(checked["holes"][0]["functions"], json!([6, 9]));
    raw.ok(json!({"op":"rollback"}));
    raw.close();
}

#[test]
fn nested_borrowed_records_keep_one_origin_across_both_branches() {
    let directory = tempfile::tempdir().unwrap();
    let mut session = Session::open(&directory.path().join("borrowed.spg.json"));
    session.ok(json!({"op":"begin","revision":0}));
    let leaf = session.insert(json!({"kind":"record_field","name":"bytes","ty":"byte_view"}));
    let view = session.insert(json!({"kind":"record_type","name":"view","fields":[leaf]}));
    let argument = session.insert(json!({"kind":"parameter","name":"source","ty":"byte_view"}));
    let bytes = session.insert(json!({"kind":"read","binding":argument}));
    let borrowed = session.insert(json!({
        "kind":"record_value","record":view,"fields":[{"field":leaf,"value":bytes}]
    }));
    let body = session.insert(json!({"kind":"block","statements":[]}));
    let prepare = session.insert(json!({
        "kind":"function","name":"prepare","params":[argument],"returns":{"borrowed_record":view},
        "body":body,"result":borrowed,"borrows_from":argument
    }));
    let inner = session.insert(json!({
        "kind":"record_field","name":"inner","ty":{"borrowed_record":view}
    }));
    let record = session.insert(json!({"kind":"record_type","name":"nested","fields":[inner]}));
    let left = session.insert(json!({"kind":"parameter","name":"left","ty":"byte_view"}));
    let right = session.insert(json!({"kind":"parameter","name":"right","ty":"byte_view"}));
    let select = session.insert(json!({"kind":"parameter","name":"select","ty":"bool"}));
    let test = session.insert(json!({"kind":"read","binding":select}));
    let a = session.insert(json!({"kind":"read","binding":left}));
    let b = session.insert(json!({"kind":"read","binding":right}));
    let on_true = session.insert(json!({"kind":"call","function":prepare,"args":[a]}));
    let on_false = session.insert(json!({"kind":"call","function":prepare,"args":[b]}));
    let branch = session.insert(json!({
        "kind":"if_value","condition":test,"when_true":on_true,"when_false":on_false,
        "returns":{"borrowed_record":view}
    }));
    let nested = session.insert(json!({
        "kind":"record_value","record":record,"fields":[{"field":inner,"value":branch}]
    }));
    let body = session.insert(json!({"kind":"block","statements":[]}));
    session.insert(json!({
        "kind":"function","name":"select_view","params":[left,right,select],
        "returns":{"borrowed_record":record},"body":body,"result":nested,"borrows_from":left
    }));
    let invalid = session.ask(json!({"op":"commit"}));
    assert!(diagnostic(&invalid, "borrowed_return_origin"), "{invalid}");
    session.ok(json!({
        "op":"replace","id":b,"node":{"kind":"read","binding":left}
    }));
    session.ok(json!({"op":"commit"}));
    session.close();
}

#[test]
fn independently_imported_record_roles_share_the_local_record_identity() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("source.spg.json");
    let mut author = Session::open(&source);
    author.ok(json!({"op":"begin","revision":0}));
    author.insert(json!({"kind":"record_type","name":"private_padding","fields":[]}));
    let field = author.insert(json!({"kind":"record_field","name":"total","ty":"i64"}));
    let record = author.insert(json!({"kind":"record_type","name":"amount","fields":[field]}));
    let ty = json!({"record":record});
    author.insert(
        json!({"kind":"module","name":"schema","functions":[],"exports":[],"records":[record]}),
    );
    let role = author
        .insert(json!({"kind":"parameter_role","key":"previous.amount","name":"previous","ty":ty}));
    for name in ["clearing", "reporting"] {
        let input = author.insert(json!({"kind":"parameter","name":"input","ty":ty,"role":role}));
        let body = empty_block(&mut author);
        let result = author.insert(json!({"kind":"read","binding":input}));
        let function = author.insert(json!({"kind":"function","name":name,"params":[input],
            "body":body,"result":result,"returns":ty}));
        author.insert(
            json!({"kind":"module","name":name,"functions":[function],"exports":[function]}),
        );
    }
    author.ok(json!({"op":"commit"}));
    author.close();

    let bytes = fs::read(source).unwrap();
    let sha256 = super::sha256(&bytes);
    let host = dir.path().join("consumer.spg.json");
    let mut consumer = Session::open_as("mcp", &host);
    initialize(&mut consumer, "2025-11-25");
    for (revision, module) in ["clearing", "reporting"].into_iter().enumerate() {
        let (failed, imported) = tool(
            &mut consumer,
            "apply",
            json!({"revision":revision,"edits":[{
                "op":"import_module","snapshot":"source.spg.json","module":module,"sha256":sha256
            }]}),
        );
        assert!(!failed, "{imported}");
    }
    let graph: serde_json::Value = serde_json::from_slice(&fs::read(host).unwrap()).unwrap();
    let nodes = graph["nodes"].as_object().unwrap();
    let roles: Vec<_> = nodes
        .values()
        .filter(|node| node["kind"] == "parameter_role")
        .collect();
    assert_eq!(roles.len(), 1);
    let local = &roles[0]["ty"]["record"];
    assert_ne!(local, &record);
    assert_eq!(
        nodes[&local.as_u64().unwrap().to_string()]["name"],
        "amount"
    );
    consumer.close();
}

#[test]
fn module_update_retires_an_unused_role_with_its_removed_record() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("source.spg.json");
    let mut author = Session::open(&source);
    author.ok(json!({"op":"begin","revision":0}));
    let field = author.insert(json!({"kind":"record_field","name":"amount","ty":"i64"}));
    let record = author.insert(json!({"kind":"record_type","name":"hidden","fields":[field]}));
    let ty = json!({"record":record});
    let role = author
        .insert(json!({"kind":"parameter_role","name":"hidden","key":"service.hidden","ty":ty}));
    let param = author.insert(json!({"kind":"parameter","name":"original","ty":ty,"role":role}));
    let body = empty_block(&mut author);
    let result = author.insert(json!({"kind":"read","binding":param}));
    let helper = author.insert(json!({"kind":"function","name":"helper","params":[param],
        "body":body,"result":result,"returns":ty}));
    let public_body = empty_block(&mut author);
    let zero = author.insert(json!({"kind":"i32","value":0}));
    let public = author.insert(json!({"kind":"function","name":"entry","params":[],
        "body":public_body,"result":zero,"returns":"i32"}));
    let module = author.insert(json!({"kind":"module","name":"service",
        "functions":[helper,public],"exports":[public],"opaque_records":[record]}));
    author.ok(json!({"op":"commit"}));
    let before = fs::read(&source).unwrap();
    fs::write(dir.path().join("old.spg.json"), &before).unwrap();
    author.ok(json!({"op":"begin","revision":1}));
    for id in [helper, body, result, param, role] {
        author.ok(json!({"op":"remove","id":id}));
    }
    author.ok(
        json!({"op":"replace","id":module,"node":{"kind":"module","name":"service",
        "functions":[public],"exports":[public],"opaque_records":[record]}}),
    );
    author.ok(json!({"op":"commit"}));
    let middle = fs::read(&source).unwrap();
    fs::write(dir.path().join("intermediate.spg.json"), &middle).unwrap();
    author.ok(json!({"op":"begin","revision":2}));
    for id in [field, record] {
        author.ok(json!({"op":"remove","id":id}));
    }
    author.ok(
        json!({"op":"replace","id":module,"node":{"kind":"module","name":"service",
        "functions":[public],"exports":[public]}}),
    );
    author.ok(json!({"op":"commit"}));
    author.close();
    let after = fs::read(&source).unwrap();

    let local = dir.path().join("consumer.spg.json");
    let mut consumer = Session::open_as("mcp", &local);
    initialize(&mut consumer, "2025-11-25");
    let (failed, imported) = tool(
        &mut consumer,
        "apply",
        json!({"revision":0,"edits":[{
            "op":"import_module","snapshot":"old.spg.json","module":"service","sha256":super::sha256(&before)
        }]}),
    );
    assert!(!failed, "{imported}");
    for (revision, (old, old_bytes), (new, new_bytes)) in [
        (
            1,
            ("old.spg.json", &before),
            ("intermediate.spg.json", &middle),
        ),
        (
            2,
            ("intermediate.spg.json", &middle),
            ("source.spg.json", &after),
        ),
    ] {
        let (failed, updated) = tool(
            &mut consumer,
            "apply",
            json!({"revision":revision,"edits":[{
                "op":"update_module","module":"service",
                "from":{"snapshot":old,"sha256":super::sha256(old_bytes)},
                "to":{"snapshot":new,"sha256":super::sha256(new_bytes)}
            }]}),
        );
        assert!(!failed, "{updated}");
        if revision == 1 {
            let graph: serde_json::Value =
                serde_json::from_slice(&fs::read(&local).unwrap()).unwrap();
            assert!(
                graph["nodes"]
                    .as_object()
                    .unwrap()
                    .values()
                    .any(|node| node["key"] == "service.hidden")
            );
        }
    }
    let confirmed = fs::read(&local).unwrap();
    let snapshot: serde_json::Value = serde_json::from_slice(&confirmed).unwrap();
    assert_eq!(snapshot["nodes"].as_object().unwrap().len(), 4);
    let (failed, dangling) = tool(
        &mut consumer,
        "apply",
        json!({"revision":3,"edits":[
            insert(json!({"kind":"parameter_role","name":"missing","key":"service.missing","ty":{"record":9999}}))
        ]}),
    );
    assert!(
        failed && diagnostic(&dangling, "invalid_parameter_role"),
        "{dangling}"
    );
    assert_eq!(fs::read(&local).unwrap(), confirmed);
    consumer.close();
}
