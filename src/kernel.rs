use crate::{
    call_policy::CallPolicy,
    check::{CheckMode, analyze},
    diagnostic::Diagnostic,
    model::{Graph, Id, Node, Type},
    store::{Store, load_snapshot},
};
use serde::Serialize;
use std::{collections::btree_map::Entry, path::Path};

pub type Failure = Vec<Diagnostic>;
pub type Outcome<T> = Result<T, Failure>;

pub fn failure(
    code: &'static str,
    node: impl Into<Option<Id>>,
    message: impl Into<String>,
) -> Failure {
    vec![Diagnostic::new(code, node, message)]
}

pub struct Kernel {
    store: Store,
    committed: Graph,
    draft: Option<Graph>,
}

impl Kernel {
    pub fn open(path: &Path) -> Outcome<Self> {
        let store = Store::open(path).map_err(|error| {
            let code = if error.kind() == std::io::ErrorKind::WouldBlock {
                "project_busy"
            } else {
                "open_failed"
            };
            failure(code, None, error.to_string())
        })?;
        let committed = store
            .load()
            .map_err(|error| failure("load_failed", None, error.to_string()))?;
        let diagnostics = analyze(&committed, CheckMode::Validate).diagnostics;
        if !diagnostics.is_empty() {
            return Err(diagnostics);
        }
        Ok(Self {
            store,
            committed,
            draft: None,
        })
    }

    pub fn committed(&self) -> &Graph {
        &self.committed
    }

    pub fn directory(&self) -> &Path {
        self.store.directory()
    }

    pub fn draft(&self) -> Outcome<&Graph> {
        self.draft.as_ref().ok_or_else(no_transaction)
    }

    fn draft_mut(&mut self) -> Outcome<&mut Graph> {
        self.draft.as_mut().ok_or_else(no_transaction)
    }

    pub fn begin(&mut self, revision: u32) -> Outcome<()> {
        if self.draft.is_some() {
            return Err(failure(
                "transaction_active",
                None,
                "finish the active transaction first",
            ));
        }
        if revision != self.committed.revision {
            return Err(failure(
                "stale_revision",
                None,
                format!("current revision is {}", self.committed.revision),
            ));
        }
        self.draft = Some(self.committed.clone());
        Ok(())
    }

    pub fn rollback(&mut self) -> Outcome<()> {
        self.draft.take().ok_or_else(no_transaction)?;
        Ok(())
    }

    pub fn insert(&mut self, node: Node) -> Outcome<Id> {
        let draft = self.draft_mut()?;
        let id = Id(draft.next_id);
        draft.next_id = draft
            .next_id
            .checked_add(1)
            .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
        draft.nodes.insert(id, node);
        Ok(id)
    }

    pub fn replace(&mut self, id: Id, node: Node) -> Outcome<()> {
        let old = self
            .draft_mut()?
            .nodes
            .get_mut(&id)
            .ok_or_else(|| missing_node(id))?;
        if old.role() != node.role() {
            return Err(failure(
                "wrong_replacement_kind",
                id,
                "replacement must have the same node role",
            ));
        }
        if matches!(old, Node::Requirement { retained: true, .. }) && *old != node {
            return Err(retained_requirement(id));
        }
        *old = node;
        Ok(())
    }

    pub fn remove(&mut self, id: Id) -> Outcome<()> {
        match self.draft_mut()?.nodes.entry(id) {
            Entry::Occupied(entry)
                if matches!(entry.get(), Node::Requirement { retained: true, .. }) =>
            {
                Err(retained_requirement(id))
            }
            Entry::Occupied(entry) => {
                entry.remove();
                Ok(())
            }
            Entry::Vacant(_) => Err(missing_node(id)),
        }
    }

    pub fn set_requirement_retained(&mut self, id: Id, value: bool) -> Outcome<()> {
        match self.draft_mut()?.nodes.get_mut(&id) {
            Some(Node::Requirement { retained, .. }) => {
                *retained = value;
                Ok(())
            }
            Some(_) => Err(failure(
                "expected_requirement",
                id,
                "select a requirement node",
            )),
            None => Err(missing_node(id)),
        }
    }

    pub fn set_entry(&mut self, entry: Option<Id>) -> Outcome<()> {
        self.draft_mut()?.entry = entry;
        Ok(())
    }

    /// Lift one pure constant into a parameter, preserving every existing call.
    pub fn extract_parameter(
        &mut self,
        function: Id,
        literal: Id,
        name: String,
    ) -> Outcome<(Id, usize)> {
        let graph = self.draft_mut()?;
        let diagnostics = analyze(graph, CheckMode::Validate).diagnostics;
        if !diagnostics.is_empty() {
            return Err(diagnostics);
        }
        let Some(Node::Function { .. }) = graph.nodes.get(&function) else {
            return Err(failure("expected_function", function, "select a function"));
        };
        if graph.entry == Some(function)
            || graph
                .function_memberships()
                .get(&function)
                .is_some_and(|m| m.exported)
        {
            return Err(failure(
                "external_signature",
                function,
                "choose how to migrate the entry or exported API before changing its signature",
            ));
        }
        let (value, ty) = match graph.nodes.get(&literal) {
            Some(n @ Node::I32 { .. }) => (n.clone(), Type::I32),
            Some(n @ Node::Bool { .. }) => (n.clone(), Type::Bool),
            _ => {
                return Err(failure(
                    "expected_literal",
                    literal,
                    "select an i32 or bool literal",
                ));
            }
        };
        if name.trim().is_empty() {
            return Err(failure("empty_name", function, "provide a parameter name"));
        }
        let mut subtree = vec![function];
        loop {
            match subtree.pop() {
                Some(id) if id == literal => break,
                Some(id) => graph.nodes[&id].children(|child, _| subtree.push(child)),
                None => {
                    return Err(failure(
                        "literal_outside_function",
                        literal,
                        "select a literal inside the specified function",
                    ));
                }
            }
        }
        let calls: Vec<_> = graph
            .nodes
            .iter()
            .filter_map(|(&id, node)| {
                matches!(node, Node::Call { function: target, .. } if *target == function)
                    .then_some(id)
            })
            .collect();
        // Reserve every ID before the first write, including for the interactive draft API.
        let next = u32::try_from(calls.len())
            .ok()
            .and_then(|n| graph.next_id.checked_add(n))
            .and_then(|n| n.checked_add(1))
            .ok_or_else(|| failure("id_exhausted", None, "no more node IDs are available"))?;
        let parameter = Id(graph.next_id);
        graph.nodes.insert(parameter, Node::Parameter { name, ty });
        let Some(Node::Function { params, .. }) = graph.nodes.get_mut(&function) else {
            unreachable!()
        };
        params.push(parameter);
        graph
            .nodes
            .insert(literal, Node::Read { binding: parameter });
        for (&call, id) in calls.iter().zip(parameter.0 + 1..next) {
            graph.nodes.insert(Id(id), value.clone());
            let Some(Node::Call { args, .. }) = graph.nodes.get_mut(&call) else {
                unreachable!()
            };
            args.push(Id(id));
        }
        graph.next_id = next;
        Ok((parameter, calls.len()))
    }

    pub fn diff(&self, base: Option<&Path>) -> Outcome<Diff> {
        match base {
            Some(path) => {
                let base = load_snapshot(path)
                    .map_err(|error| failure("load_failed", None, error.to_string()))?;
                let diagnostics = analyze(&base, CheckMode::Validate).diagnostics;
                if !diagnostics.is_empty() {
                    return Err(diagnostics);
                }
                Ok(Diff::between(&base, &self.committed))
            }
            None => Ok(Diff::between(&self.committed, self.draft()?)),
        }
    }

    pub fn commit(&mut self, policy: Option<&CallPolicy>) -> Outcome<Commit> {
        let draft = self.draft()?;
        let diagnostics = analyze(draft, CheckMode::Validate).diagnostics;
        if !diagnostics.is_empty() {
            return Err(diagnostics);
        }
        let checked_calls = policy
            .map(|p| p.check(&self.committed, draft))
            .transpose()?;
        let revision = self.committed.revision.checked_add(1).ok_or_else(|| {
            failure(
                "revision_exhausted",
                None,
                "no more revisions are available",
            )
        })?;
        let mut candidate = self.draft.take().expect("active transaction was validated");
        candidate.revision = revision;
        if let Err(error) = self.store.save(&candidate) {
            candidate.revision = self.committed.revision;
            self.draft = Some(candidate);
            return Err(failure("save_failed", None, error.to_string()));
        }
        self.committed = candidate;
        Ok(Commit {
            revision,
            checked_calls,
        })
    }
}

#[derive(Serialize)]
pub struct Commit {
    pub revision: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub checked_calls: Option<usize>,
}

fn no_transaction() -> Failure {
    failure("no_transaction", None, "begin a transaction first")
}

fn retained_requirement(id: Id) -> Failure {
    failure(
        "retained_requirement",
        id,
        "use set_requirement_retained with retained:false before revising this requirement",
    )
}

fn missing_node(id: Id) -> Failure {
    failure("missing_node", id, "node does not exist")
}

#[derive(Default, Serialize)]
pub struct Diff {
    added: Vec<Id>,
    removed: Vec<Id>,
    updated: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    entry: Option<EntryChange>,
}

impl Diff {
    fn between(before: &Graph, after: &Graph) -> Self {
        let mut diff = Self::default();
        for (&id, node) in &after.nodes {
            match before.nodes.get(&id) {
                None => diff.added.push(id),
                Some(previous) if previous != node => diff.updated.push(id),
                Some(_) => {}
            }
        }
        diff.removed.extend(
            before
                .nodes
                .keys()
                .copied()
                .filter(|id| !after.nodes.contains_key(id)),
        );
        if before.entry != after.entry {
            diff.entry = Some(EntryChange {
                before: before.entry,
                after: after.entry,
            });
        }
        diff
    }
}

#[derive(Serialize)]
struct EntryChange {
    before: Option<Id>,
    after: Option<Id>,
}
