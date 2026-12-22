use super::{Graph, Id, Substitution};
use std::collections::BTreeSet;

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
