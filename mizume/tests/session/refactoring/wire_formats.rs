use super::{Session, Value, diagnostic, empty_block, entry, fs, json};
use std::{path::Path, process::Command};

#[test]
fn branch_merge_combines_independently_published_binary_versions() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().join("base.spg.json");
    let local = dir.path().join("local.spg.json");
    let incoming = dir.path().join("incoming.spg.json");
    let alternate = dir.path().join("alternate.spg.json");
    let mut seed = Session::open(&base);
    seed.ok(json!({"op":"begin","revision":0}));
    let field = seed.insert(json!({"kind":"record_field","name":"amount","ty":"i32"}));
    let record = seed.insert(json!({"kind":"record_type","name":"record","fields":[field]}));
    let physical = |version, endian| {
        json!({"kind":"binary_record_layout","name":format!("v{version}"),
        "record":record,"width":8,"stamp":[77,90,76,version],
        "fields":[{"field":field,"offset":4,"endian":endian}]})
    };
    let old = seed.insert(physical(1, "little"));
    let family_node =
        |members| json!({"kind":"binary_layout_family","name":"on_disk","members":members});
    let family = seed.insert(family_node(json!([{"layout":old}])));
    let module_node = |formats| {
        json!({"kind":"module","name":"schema","functions":[],"exports":[],
        "records":[record],"formats":formats})
    };
    let module = seed.insert(module_node(json!([family])));
    let body = empty_block(&mut seed);
    let result = seed.insert(json!({"kind":"i32","value":0}));
    let main = entry(&mut seed, body, result);
    seed.insert(
        json!({"kind":"requirement","targets":[main],"statement":"Schema is available",
        "retained":true,"exit_code":0}),
    );
    seed.ok(json!({"op":"commit"}));
    seed.close();
    let binary = env!("CARGO_BIN_EXE_mizume");
    let tracked = Command::new(binary)
        .arg("track-ids")
        .arg(&base)
        .output()
        .unwrap();
    assert!(tracked.status.success(), "{tracked:?}");
    let tracked: Value = serde_json::from_slice(&tracked.stdout).unwrap();
    let revision = tracked["revision"].as_u64().unwrap();

    let add = |path: &Path, version, public: bool| {
        fs::copy(&base, path).unwrap();
        let mut edit = Session::open(path);
        edit.ok(json!({"op":"begin","revision":revision}));
        let introduced_field = public.then(|| {
            let field_id =
                edit.insert(json!({"kind":"record_field","name":"unit","ty":"i32","default":12}));
            edit.ok(
                json!({"op":"replace","id":record,"node":{"kind":"record_type","name":"record",
                "fields":[field,field_id]}}),
            );
            field_id
        });
        let added = edit.insert(physical(version, "big"));
        let revised = family_node(json!([{"layout":old},{"layout":added,"writable":true}]));
        edit.ok(json!({"op":"replace","id":family,"node":revised}));
        if public {
            edit.ok(json!({"op":"replace","id":module,"node":module_node(json!([family,added]))}));
        }
        edit.ok(json!({"op":"commit"}));
        edit.close();
        (added, introduced_field)
    };
    let local_layout = add(&local, 2, false).0;
    assert_eq!(add(&incoming, 3, true).1, Some(local_layout.clone()));
    let merge = |right: &Path| {
        let result = Command::new(binary)
            .arg("merge-driver")
            .args([base.as_path(), local.as_path(), right])
            .output()
            .unwrap();
        let receipt: Value = serde_json::from_slice(&result.stdout).unwrap();
        (result.status.success(), receipt)
    };
    let before = fs::read(&local).unwrap();
    fs::copy(&base, &alternate).unwrap();
    let mut edit = Session::open(&alternate);
    edit.ok(json!({"op":"begin","revision":revision}));
    edit.ok(json!({"op":"replace","id":old,"node":physical(1,"big")}));
    edit.ok(json!({"op":"commit"}));
    edit.close();
    let (success, refused) = merge(&alternate);
    assert!(
        !success && diagnostic(&refused, "merge_binary_format_changed"),
        "{refused}"
    );
    assert_eq!(fs::read(&local).unwrap(), before);
    add(&alternate, 2, false);
    let (success, refused) = merge(&alternate);
    assert!(
        !success && diagnostic(&refused, "invalid_binary_record_layout"),
        "{refused}"
    );
    assert_eq!(fs::read(&local).unwrap(), before);

    let (success, receipt) = merge(&incoming);
    assert!(success, "{receipt}");
    assert_eq!(receipt["renumbered_nodes"], 1);
    let merged: Value = serde_json::from_slice(&fs::read(&local).unwrap()).unwrap();
    let nodes = &merged["nodes"];
    let versions = nodes[family.to_string()]["members"]
        .as_array()
        .unwrap()
        .iter()
        .map(|entry| {
            nodes[entry["layout"].to_string()]["stamp"][3]
                .as_u64()
                .unwrap()
        })
        .collect::<std::collections::BTreeSet<_>>();
    assert_eq!(versions, [1, 2, 3].into());
    let exports = &nodes[module.to_string()]["formats"];
    assert_eq!(exports[0], family);
    assert_eq!(nodes[exports[1].to_string()]["stamp"][3], 3);
    assert_eq!(nodes[local_layout.to_string()]["stamp"][3], 2);
    let relocated = &nodes[record.to_string()]["fields"][1];
    assert_ne!(relocated, &local_layout);
    assert_eq!(nodes[relocated.to_string()]["default"], 12);
}
