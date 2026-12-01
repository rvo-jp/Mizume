//! Prepare a reviewed graph edit for the release-diff v0.7.0 upgrade trial.
use super::Component;
use crate::{
    model::{Graph, Id, Node},
    module_import::{self, PinScope},
};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

fn read<T: DeserializeOwned>(path: &Path) -> T {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn bind(ids: &mut BTreeMap<Id, Id>, source: Id, target: Id) {
    assert!(ids.insert(source, target).is_none_or(|old| old == target));
}

fn local_component_ids(
    component: &Component,
    project: &Graph,
    module_dir: &Path,
) -> BTreeMap<Id, Id> {
    let count = u32::try_from(component.nodes.len()).unwrap();
    let begin = project.next_id.checked_sub(count).unwrap();
    let mut ids: BTreeMap<_, _> = component
        .nodes
        .keys()
        .copied()
        .zip((begin..).map(Id))
        .collect();
    for dependency in &component.dependencies {
        assert_eq!(dependency.source.scope == PinScope::Module, true);
        let source = read(&module_dir.join(&dependency.source.snapshot));
        assert_eq!(
            module_import::fingerprint(&source, &dependency.module).unwrap(),
            dependency.source.sha256
        );
        let mut checked = project.clone();
        let linked = module_import::link(&source, &dependency.module, &mut checked).unwrap();
        assert_eq!(&checked, project);
        for (&original, binding) in &dependency.bindings {
            bind(
                &mut ids,
                original,
                binding.resolve(project, &linked).unwrap(),
            );
        }
    }
    // Confirm the contiguous allocation with exact structural equality of every node.
    for (&local, original) in &component.nodes {
        let mut relocated = original.clone();
        relocated.map_ids(|reference| ids[&reference]);
        assert_eq!(
            project.nodes[&ids[&local]], relocated,
            "component ID {local}"
        );
    }
    assert_eq!(project.entry, component.entry.map(|id| ids[&id]));
    ids
}

#[test]
#[ignore = "needs the frozen release and research SPGs from the upgrade rehearsal"]
fn emit_release_upgrade() {
    let work = PathBuf::from(std::env::var_os("MIZUME_RELEASE_UPGRADE_SNAPSHOTS").unwrap());
    let approved: Graph = read(&work.join("approved.spg.json"));
    let existing: Graph = read(&work.join("module-updated.spg.json"));
    let candidate: Graph = read(&work.join("forward.spg.json"));
    let before: Component = read(&work.join("approved.component.json"));
    let after: Component = read(&work.join("forward.component.json"));
    let before_ids = local_component_ids(&before, &approved, &work.join("old-modules"));
    let after_ids = local_component_ids(&after, &candidate, &work.join("new-modules"));
    let mut projected = BTreeMap::new();
    for dependency in &after.dependencies {
        let source: Graph = read(&work.join("new-modules").join(&dependency.source.snapshot));
        let old = module_import::rehearsed_copies(&source, &dependency.module, &existing);
        let new = module_import::rehearsed_copies(&source, &dependency.module, &candidate);
        for (source, target) in new {
            bind(&mut projected, target, old[&source]);
        }
    }
    let mut next = existing.next_id;
    for (&local, node) in &after.nodes {
        // The initial application is the common ancestor. The input-alias
        // requirement was added later and its local ID moved in the research branch.
        let old_local = match local {
            Id(2545) => Some(Id(2460)),
            Id(id) if id <= 2411 => Some(local),
            _ => None,
        };
        let original = old_local
            .and_then(|key| before.nodes.get(&key).map(|node| (key, node)))
            .filter(|(_, previous)| previous.role() == node.role())
            .map(|(id, _)| before_ids[&id]);
        let target = original.unwrap_or_else(|| {
            let id = Id(next);
            next += 1;
            id
        });
        bind(&mut projected, after_ids[&local], target);
    }
    assert_eq!(projected.len(), candidate.nodes.len());
    assert_eq!(
        projected.values().copied().collect::<BTreeSet<_>>().len(),
        projected.len()
    );

    let mut desired = BTreeMap::new();
    for (&id, node) in &candidate.nodes {
        let mut relocated = node.clone();
        relocated.map_ids(|old| projected[&old]);
        assert!(desired.insert(projected[&id], relocated).is_none());
    }
    let entry = candidate.entry.map(|id| projected[&id]);
    assert_eq!(approved.entry, entry);
    for (id, node) in &approved.nodes {
        if matches!(node, Node::Requirement { retained: true, .. }) {
            assert_eq!(desired.get(id), Some(node), "original requirement {id}");
        }
    }
    let mut edits = vec![read::<Value>(&work.join("module-edit.json"))];
    for (&id, node) in &desired {
        match existing.nodes.get(&id) {
            Some(previous) if previous == node => {}
            Some(previous) => {
                assert_eq!(previous.role(), node.role());
                edits.push(json!({"op":"replace","id":id,"node":node}));
            }
            None => {
                assert!(id.0 >= existing.next_id && id.0 < next);
                edits.push(json!({"op":"insert","node":node}));
            }
        }
    }
    for id in existing.nodes.keys() {
        if !desired.contains_key(id) {
            edits.push(json!({"op":"remove","id":id}));
        }
    }
    println!("{} planned edits; original entry {:?}", edits.len(), entry);
    fs::write(work.join("plan.json"), serde_json::to_vec(&edits).unwrap()).unwrap();
    fs::write(
        work.join("expected-nodes.json"),
        serde_json::to_vec(&desired).unwrap(),
    )
    .unwrap();
}
