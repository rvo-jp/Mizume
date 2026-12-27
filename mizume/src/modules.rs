//! Bring pinned declarations into a draft without exposing how their IDs are relocated.
mod component;
mod relocate;

pub(crate) use component::{Assembly, ModuleSource, assemble};
pub(crate) use relocate::{ImportedModule, ModuleSnapshot, PinScope, UpdatedModule, fingerprint};

use crate::{
    digest::is_sha256,
    kernel::{Outcome, failure},
    model::Graph,
    store::{Store, load_pinned_snapshot, load_snapshot},
};

pub(crate) fn import(
    store: &Store,
    draft: &mut Graph,
    pin: &ModuleSnapshot,
    name: &str,
) -> Outcome<ImportedModule> {
    let source = read_snapshot(store, pin, name)?;
    relocate::copy(&source, name, draft)
}

pub(crate) fn update(
    store: &Store,
    draft: &mut Graph,
    name: &str,
    from: &ModuleSource,
    to: &ModuleSource,
) -> Outcome<UpdatedModule> {
    match (from, to) {
        (ModuleSource::Snapshot(from), ModuleSource::Snapshot(to)) => {
            let from = read_snapshot(store, from, name)?;
            let to = read_snapshot(store, to, name)?;
            relocate::update(&from, &to, name, draft)
        }
        (ModuleSource::Component(from), ModuleSource::Component(to)) => {
            let from = component::read_for_update(store, from)?;
            let to = component::read_for_update(store, to)?;
            relocate::update_component(&from, &to, name, draft)
        }
        _ => Err(failure(
            "module_update_source_mismatch",
            None,
            "use two snapshots with shared IDs or two versions of the same component",
        )),
    }
}

fn read_snapshot(store: &Store, pin: &ModuleSnapshot, name: &str) -> Outcome<Graph> {
    let path = store
        .neighbor_file(&pin.snapshot, ".spg.json")
        .map_err(|error| failure("invalid_module_snapshot", None, error.to_string()))?;
    if !is_sha256(&pin.sha256) || store.path() == path {
        return Err(failure(
            "invalid_module_snapshot",
            None,
            "use a separate snapshot and a lowercase SHA-256",
        ));
    }
    let mismatch = || {
        failure(
            "module_snapshot_changed",
            None,
            "the selected content does not match the specified SHA-256",
        )
    };
    match pin.scope {
        PinScope::Snapshot => load_pinned_snapshot(&path, &pin.sha256)
            .map_err(|error| failure("load_failed", None, error.to_string()))?
            .ok_or_else(mismatch),
        PinScope::Module => {
            let graph = load_snapshot(&path)
                .map_err(|error| failure("load_failed", None, error.to_string()))?;
            if fingerprint(&graph, name)? == pin.sha256 {
                Ok(graph)
            } else {
                Err(mismatch())
            }
        }
    }
}
