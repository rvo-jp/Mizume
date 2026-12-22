use super::{Graph, Id, Node, Substitution};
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
        // A policy declaration contributes its contents to the choice.
        // Its scope is already validated, and its target bodies do not
        // belong to this function's dependency slice.
        if !matches!(node, Node::Requirement { .. }) {
            node.dependencies(|dependency| pending.push(dependency));
        }
    }
    true
}
