use crate::{
    diagnostic::{Diagnostic, PolicyEvidence},
    kernel::{Outcome, failure},
    model::{Graph, Id, Node, Type},
};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};

pub(crate) const MAX_EXCEPTIONS: usize = 32;
const MAX_EXAMPLES: usize = 8;

#[derive(Clone, Copy, Deserialize)]
#[serde(untagged)]
enum Literal {
    Integer(i32),
    Boolean(bool),
}

impl Literal {
    fn ty(self) -> Type {
        match self {
            Self::Integer(_) => Type::I32,
            Self::Boolean(_) => Type::Bool,
        }
    }

    fn matches(self, node: &Node) -> Option<bool> {
        match (self, node) {
            (Self::Integer(want), Node::I32 { value }) => Some(want == *value),
            (Self::Boolean(want), Node::Bool { value }) => Some(want == *value),
            _ => None,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CallerException {
    caller: Id,
    value: Literal,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CallPolicy {
    function: Id,
    argument: usize,
    value: Literal,
    #[serde(default)]
    exceptions: Vec<CallerException>,
}

// Both revisions have passed structural validation. Traverse containment only,
// keeping the enclosing function even for calls nested in another call's arguments.
fn call_sites(graph: &Graph, target: Id) -> BTreeMap<Id, Id> {
    let mut sites = BTreeMap::new();
    let mut pending = Vec::new();
    for (&caller, node) in &graph.nodes {
        if let Node::Function { body, result, .. } = node {
            pending.extend([*body, *result]);
            while let Some(id) = pending.pop() {
                let node = &graph.nodes[&id];
                if matches!(node, Node::Call { function, .. } if *function == target) {
                    sites.insert(id, caller);
                }
                node.children(|child, _| pending.push(child));
            }
        }
    }
    sites
}

impl CallPolicy {
    pub(crate) fn check(&self, base: &Graph, candidate: &Graph) -> Outcome<usize> {
        let Some(Node::Function { params, .. }) = candidate.nodes.get(&self.function) else {
            return Err(failure(
                "expected_function",
                self.function,
                "select a function",
            ));
        };
        let Some(param) = params.get(self.argument) else {
            return Err(failure(
                "missing_argument",
                self.function,
                "select an argument by its zero-based position",
            ));
        };
        let Node::Parameter { ty, .. } = candidate.nodes[param] else {
            unreachable!()
        };
        if self.value.ty() != ty || self.exceptions.iter().any(|e| e.value.ty() != ty) {
            return Err(failure(
                "policy_type_mismatch",
                *param,
                "use a literal matching the parameter type",
            ));
        }
        if self.exceptions.len() > MAX_EXCEPTIONS {
            return Err(failure(
                "too_many_exceptions",
                self.function,
                format!("provide up to {MAX_EXCEPTIONS} caller exceptions"),
            ));
        }

        let previous = call_sites(base, self.function);
        if previous.is_empty() {
            return Err(failure(
                "no_prior_calls",
                self.function,
                "the base revision must contain calls to this function",
            ));
        }
        let current = call_sites(candidate, self.function);
        if previous != current {
            let changed = previous
                .iter()
                .find(|(id, caller)| current.get(id) != Some(caller))
                .map(|(id, _)| *id)
                .or_else(|| {
                    current
                        .keys()
                        .find(|id| !previous.contains_key(id))
                        .copied()
                });
            return Err(failure(
                "call_sites_changed",
                changed,
                "the set of call IDs and their enclosing functions must be preserved",
            ));
        }

        let callers: BTreeSet<_> = current.values().copied().collect();
        let mut overrides = BTreeMap::new();
        for entry in &self.exceptions {
            if !callers.contains(&entry.caller) {
                return Err(failure(
                    "missing_caller",
                    entry.caller,
                    "the exception must name an existing caller",
                ));
            }
            if overrides.insert(entry.caller, entry.value).is_some() {
                return Err(failure(
                    "duplicate_caller",
                    entry.caller,
                    "specify one value per caller",
                ));
            }
        }
        let mut failed = 0;
        let mut examples = Vec::new();
        for (&call, caller) in &current {
            let Node::Call { args, .. } = &candidate.nodes[&call] else {
                unreachable!()
            };
            let argument = args[self.argument];
            let value = overrides.get(caller).unwrap_or(&self.value);
            let reason = match value.matches(&candidate.nodes[&argument]) {
                Some(true) => continue,
                Some(false) => "call_literal_mismatch",
                None => "call_literal_unknown",
            };
            failed += 1;
            if examples.len() < MAX_EXAMPLES {
                let mut example = Diagnostic::new(
                    reason,
                    argument,
                    "the argument must be the requested literal",
                );
                example.call_policy = Some(PolicyEvidence::Site {
                    call,
                    caller: *caller,
                });
                examples.push(example);
            }
        }
        if failed > 0 {
            let mut diagnostics = failure(
                "call_policy_failed",
                self.function,
                format!(
                    "{failed} of {} call sites failed the literal policy",
                    current.len()
                ),
            );
            diagnostics[0].call_policy = Some(PolicyEvidence::Counts {
                checked_calls: current.len(),
                failed_calls: failed,
            });
            diagnostics.extend(examples);
            return Err(diagnostics);
        }
        Ok(current.len())
    }
}
