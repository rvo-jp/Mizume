use crate::{
    check::validate,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(crate) struct ImportedModule {
    module: Id,
    exports: BTreeMap<String, Id>,
    nodes: usize,
}

pub(crate) fn copy(source: &Graph, name: &str, draft: &mut Graph) -> Outcome<ImportedModule> {
    validate(source)?;
    let (
        &module,
        Node::Module {
            functions, exports, ..
        },
    ) = source
        .nodes
        .iter()
        .find(|(_, node)| matches!(node, Node::Module { name: actual, .. } if actual == name))
        .ok_or_else(|| {
            failure(
                "missing_module",
                None,
                "the snapshot has no module of that name",
            )
        })?
    else {
        unreachable!("selected a module");
    };

    if draft
        .nodes
        .values()
        .any(|node| matches!(node, Node::Module { name: actual, .. } if actual == name))
    {
        return Err(failure(
            "module_already_present",
            None,
            "the project already has a module of that name",
        ));
    }
    let owned: BTreeSet<_> = functions.iter().copied().collect();
    let mut closure = BTreeSet::new();
    let mut pending = vec![module];
    while let Some(id) = pending.pop() {
        if !closure.insert(id) {
            continue;
        }
        let node = &source.nodes[&id];
        let supported = match node {
            Node::Function { .. } => owned.contains(&id),
            Node::NativeArchive { .. }
            | Node::CImport { .. }
            | Node::CExport { .. }
            | Node::CResource { .. }
            | Node::Hole { .. } => false,
            _ => true,
        };
        if !supported {
            return Err(failure(
                "module_dependency_unavailable",
                id,
                "use a complete module whose functions and foreign dependencies are self-contained",
            ));
        }
        node.dependencies(|target| pending.push(target));
    }

    let limit = u32::try_from(closure.len())
        .ok()
        .and_then(|count| draft.next_id.checked_add(count))
        .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
    let ids: BTreeMap<_, _> = closure
        .iter()
        .copied()
        .zip((draft.next_id..limit).map(Id))
        .collect();
    for (original, id) in &ids {
        let mut node = source.nodes[original].clone();
        node.map_ids(|reference| ids[&reference]);
        draft.nodes.insert(*id, node);
    }
    draft.next_id = limit;
    let exports = exports
        .iter()
        .map(|original| {
            let Node::Function { name, .. } = &source.nodes[original] else {
                unreachable!("validated module export");
            };
            (name.clone(), ids[original])
        })
        .collect();
    Ok(ImportedModule {
        module: ids[&module],
        exports,
        nodes: ids.len(),
    })
}
