use super::{Graph, Id, Node, Substitution};
use crate::digest::{Sha256Io, encode_sha256};
use serde::{Serializer, ser::SerializeSeq};
use std::collections::{BTreeMap, BTreeSet};

/// Hash the selected function and the declarations it actually references.
/// The order of first reference is stable when the entire region is relocated.
pub(super) fn function_fingerprint(graph: &Graph, function: Id) -> Option<String> {
    let mut ids = BTreeMap::from([(function, Id(1))]);
    let mut order = vec![function];
    let mut position = 0;
    while let Some(&id) = order.get(position) {
        position += 1;
        let node = graph.nodes.get(&id)?;
        if matches!(node, Node::Hole { .. }) {
            return None;
        }
        node.dependencies(|reference| {
            ids.entry(reference).or_insert_with(|| {
                order.push(reference);
                Id(u32::try_from(order.len()).expect("graph IDs fit u32"))
            });
        });
    }

    let mut digest = Sha256Io::new(std::io::sink());
    let mut serializer = serde_json::Serializer::new(&mut digest);
    let mut sequence = serializer.serialize_seq(Some(order.len() + 1)).ok()?;
    sequence.serialize_element("mizume.predicate.v1").ok()?;
    for id in order {
        let mut node = graph.nodes[&id].clone();
        node.map_ids(|reference| ids[&reference]);
        if let Node::ParameterRole { name, .. } = &mut node {
            // A shared role is copied by its key and type, retaining the local label.
            name.clear();
        }
        sequence.serialize_element(&node).ok()?;
    }
    sequence.end().ok()?;
    Some(encode_sha256(digest.finish()))
}

/// Compare a function's transitive code and type dependencies. Keep the
/// original function in the slice at a substituted call because linking
/// still uses the original signature.
pub(crate) fn same_function_slice(
    previous: &Graph,
    current: &Graph,
    function: Id,
    substitute: Option<Substitution>,
) -> bool {
    same_function_dependencies(previous, current, function, substitute, |_| false)
}

pub(crate) fn same_function_dependencies(
    previous: &Graph,
    current: &Graph,
    function: Id,
    substitute: Option<Substitution>,
    mut equivalent_dependency: impl FnMut(Id) -> bool,
) -> bool {
    let mut pending = vec![function];
    let mut seen = BTreeSet::new();
    while let Some(id) = pending.pop() {
        if !seen.insert(id) || (id != function && equivalent_dependency(id)) {
            continue;
        }
        let Some(node) = previous.nodes.get(&id) else {
            return false;
        };
        if current.nodes.get(&id) != Some(node) {
            return false;
        }
        if let Some(alias) = substitute.filter(|alias| id == alias.function) {
            pending.push(alias.replacement);
        }
        node.implementation_dependencies(|dependency| pending.push(dependency));
    }
    true
}

#[cfg(test)]
mod tests {
    use super::{Graph, Id, same_function_slice};
    use crate::model::Node;
    use serde_json::json;

    #[test]
    fn a_path_definition_depends_on_its_policy_and_excludes_scope_bodies() {
        let original: Graph = serde_json::from_value(json!({
            "format":1,"revision":1,"next_id":16,"entry":7,"nodes":{
                "1":{"kind":"parameter","name":"input","ty":"path"},
                "2":{"kind":"parameter","name":"alternate","ty":"path"},
                "3":{"kind":"policy_path","definition":9},
                "4":{"kind":"byte_buffer","name":"bytes","source":3},
                "5":{"kind":"block","statements":[4]},
                "6":{"kind":"byte_len","buffer":4},
                "7":{"kind":"function","name":"main","params":[1,2],"body":5,"result":6,"returns":"i32"},
                "8":{"kind":"requirement","targets":[14],"statement":"Read only the primary path",
                     "allowed_file_effects":[{"effect":"read","argument":0}]},
                "9":{"kind":"policy_path_definition","requirements":[8]},
                "10":{"kind":"parameter","name":"input","ty":"path"},
                "11":{"kind":"block","statements":[]},
                "12":{"kind":"i32","value":0},
                "13":{"kind":"function","name":"unused","params":[10,15],"body":11,"result":12,"returns":"i32"},
                "14":{"kind":"module","name":"report","functions":[7,13],"exports":[7,13]},
                "15":{"kind":"parameter","name":"alternate","ty":"path"}
            }
        })).unwrap();
        crate::check::validate(&original).unwrap();
        let mut revised = original.clone();
        revised.nodes.insert(Id(12), Node::I32 { value: 1 });
        assert!(same_function_slice(&original, &revised, Id(7), None));
        revised.nodes.insert(
            Id(8),
            serde_json::from_value(json!({
                "kind":"requirement","targets":[14],"statement":"Read only the primary path",
                "allowed_file_effects":[{"effect":"read","argument":1}]
            }))
            .unwrap(),
        );
        assert!(!same_function_slice(&original, &revised, Id(7), None));
    }
}
