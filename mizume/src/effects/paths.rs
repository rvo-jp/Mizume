use super::{EffectWitness, policy_path::PolicyPaths};
use crate::model::{FileEffect, Graph, Id, Node, Type};
use serde::Serialize;
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet, VecDeque, btree_map::Entry},
};

pub(super) type Origins = BTreeSet<Option<Id>>;

fn origins(
    values: &BTreeMap<Id, Origins>,
    expression: Id,
) -> impl Iterator<Item = Option<Id>> + '_ {
    let known = values.get(&expression);
    known
        .into_iter()
        .flatten()
        .copied()
        .chain(known.is_none_or(BTreeSet::is_empty).then_some(None))
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Operation {
    pub kind: FileEffect,
    pub path: Id,
    pub witness: EffectWitness,
    pub entry_only: bool,
}

pub(super) struct DirectPath {
    pub witness: EffectWitness,
    pub effects: Vec<FileEffect>,
}

/// One path expression can carry multiple effects, for example when a
/// publication checks the metadata of its named destination before writing.
pub(super) fn direct_paths(
    operations: &[Operation],
    include: impl Fn(&Operation) -> bool,
) -> BTreeMap<Id, DirectPath> {
    let mut paths = BTreeMap::new();
    for operation in operations
        .iter()
        .filter(|operation| !operation.entry_only && include(operation))
    {
        let path = paths.entry(operation.path).or_insert_with(|| DirectPath {
            witness: operation.witness,
            effects: Vec::new(),
        });
        if !path.effects.contains(&operation.kind) {
            path.effects.push(operation.kind);
        }
    }
    paths
}

enum Rule<'a> {
    Copy {
        from: Id,
        to: Id,
    },
    Return {
        from: Id,
        to: Id,
        args: Cow<'a, [Id]>,
    },
}

impl Rule<'_> {
    fn connect(&self, at: usize, users: &mut BTreeMap<Id, Vec<usize>>) {
        match self {
            Self::Copy { from, .. } => users.entry(*from).or_default().push(at),
            Self::Return { from, args, .. } => {
                for source in std::iter::once(from).chain(args.iter()) {
                    users.entry(*source).or_default().push(at);
                }
            }
        }
    }

    fn propagate(
        &self,
        values: &BTreeMap<Id, Origins>,
        param_index: &BTreeMap<Id, usize>,
    ) -> (Id, Origins) {
        match self {
            Self::Copy { from, to } => (*to, values.get(from).cloned().unwrap_or_default()),
            Self::Return { from, to, args } => {
                let mut origins = Origins::new();
                for &origin in values.get(from).into_iter().flatten() {
                    if let Some(argument) = argument_at_origin(param_index, origin, args) {
                        origins.extend(values.get(&argument).into_iter().flatten().copied());
                    } else {
                        origins.insert(None);
                    }
                }
                (*to, origins)
            }
        }
    }
}

fn argument_at_origin(
    positions: &BTreeMap<Id, usize>,
    origin: Option<Id>,
    args: &[Id],
) -> Option<Id> {
    args.get(*positions.get(&origin?)?).copied()
}

fn path_binding(node: &Node) -> bool {
    matches!(
        node,
        Node::Parameter { ty: Type::Path, .. } | Node::Let { ty: Type::Path, .. }
    )
}

fn solve(
    graph: &Graph,
    param_index: &BTreeMap<Id, usize>,
    policy_paths: &PolicyPaths,
) -> BTreeMap<Id, Origins> {
    let mut values = BTreeMap::<Id, Origins>::new();
    let mut rules = Vec::new();
    for (&id, node) in &graph.nodes {
        match node {
            Node::Parameter { ty: Type::Path, .. } => {
                values.insert(id, BTreeSet::from([Some(id)]));
            }
            Node::Hole { ty: Type::Path } => {
                values.insert(id, BTreeSet::from([None]));
            }
            Node::PolicyPath(_) => {
                if let Some((decision, params)) = policy_paths.decision(graph, id) {
                    let mut origins = Origins::new();
                    let _ = decision.visit_bindings(params, &mut |_| None, &mut |parameter| {
                        origins.insert(Some(parameter));
                        Some(())
                    });
                    values.insert(id, origins);
                }
            }
            Node::Let {
                ty: Type::Path,
                value,
                ..
            } => {
                rules.push(Rule::Copy {
                    from: *value,
                    to: id,
                });
            }
            Node::Set { binding, value } if path_binding(&graph.nodes[binding]) => {
                rules.push(Rule::Copy {
                    from: *value,
                    to: *binding,
                });
            }
            Node::Read { binding } if path_binding(&graph.nodes[binding]) => {
                rules.push(Rule::Copy {
                    from: *binding,
                    to: id,
                });
            }
            Node::IfValue {
                when_true,
                when_false,
                returns: Type::Path,
                ..
            } => {
                for from in [*when_true, *when_false] {
                    rules.push(Rule::Copy { from, to: id });
                }
            }
            Node::Call { function, args } => {
                if let Node::Function {
                    params,
                    result,
                    returns: Type::Path,
                    ..
                } = &graph.nodes[function]
                {
                    rules.push(Rule::Return {
                        from: *result,
                        to: id,
                        args: args.invocation(params).expect("validated call").arguments,
                    });
                }
            }
            _ => {}
        }
    }

    let mut users = BTreeMap::new();
    for (at, rule) in rules.iter().enumerate() {
        rule.connect(at, &mut users);
    }
    let mut scheduled = vec![true; rules.len()];
    let mut queue = VecDeque::from_iter(0..rules.len());
    while let Some(at) = queue.pop_front() {
        scheduled[at] = false;
        let (target, incoming) = rules[at].propagate(&values, param_index);
        let current = values.entry(target).or_default();
        let old = current.len();
        current.extend(incoming);
        if current.len() != old {
            for &user in users.get(&target).into_iter().flatten() {
                if !scheduled[user] {
                    scheduled[user] = true;
                    queue.push_back(user);
                }
            }
        }
    }
    values
}

#[derive(Serialize)]
pub(crate) struct FileUse {
    pub parameter: Option<Id>,
    pub witness: EffectWitness,
}

#[derive(Serialize)]
pub(crate) struct UsePage {
    pub count: usize,
    pub origins: Vec<FileUse>,
}

impl UsePage {
    pub(super) fn bounded(count: usize, uses: impl Iterator<Item = FileUse>) -> Self {
        Self {
            count,
            origins: uses.take(8).collect(),
        }
    }
}

#[derive(Debug)]
pub(crate) struct PathIndex {
    param_index: BTreeMap<Id, usize>,
    values: BTreeMap<Id, Origins>,
    uses: BTreeMap<(Id, FileEffect, Option<Id>), EffectWitness>,
}

impl PathIndex {
    pub(super) fn build(
        graph: &Graph,
        callers: &BTreeMap<Id, Vec<(Id, Id)>>,
        operations: impl Iterator<Item = Operation>,
        policy_paths: &PolicyPaths,
    ) -> Self {
        let param_index: BTreeMap<_, _> = graph
            .nodes
            .values()
            .filter_map(|node| match node {
                Node::Function { params, .. } => Some(params.iter().enumerate()),
                _ => None,
            })
            .flatten()
            .filter(|(_, parameter)| path_binding(&graph.nodes[parameter]))
            .map(|(index, &param)| (param, index))
            .collect();
        let values = solve(graph, &param_index, policy_paths);

        let mut uses = BTreeMap::new();
        let mut entry_uses = BTreeMap::new();
        for operation in operations {
            let witness = operation.witness;
            let uses = if operation.entry_only {
                &mut entry_uses
            } else {
                &mut uses
            };
            for parameter in origins(&values, operation.path) {
                uses.entry((witness.function, operation.kind, parameter))
                    .and_modify(|prior: &mut EffectWitness| {
                        if witness.operation < prior.operation {
                            *prior = witness;
                        }
                    })
                    .or_insert(witness);
            }
        }
        let mut pending = VecDeque::from_iter(uses.keys().copied());
        while let Some((callee, effect, parameter)) = pending.pop_front() {
            let witness = uses[&(callee, effect, parameter)];
            for &(caller, call) in callers.get(&callee).into_iter().flatten() {
                let args = graph.call_arguments(call).expect("validated call");
                // Unknown origins remain unknown in callers. Known origins
                // refer to the callee parameter's corresponding argument.
                let argument = argument_at_origin(&param_index, parameter, &args);
                let actual = argument.map(|argument| origins(&values, argument));
                for origin in actual
                    .into_iter()
                    .flatten()
                    .chain(argument.is_none().then_some(None))
                {
                    let key = (caller, effect, origin);
                    if let Entry::Vacant(entry) = uses.entry(key) {
                        entry.insert(EffectWitness {
                            first_call: Some(call),
                            ..witness
                        });
                        pending.push_back(key);
                    }
                }
            }
        }
        for (key, witness) in entry_uses {
            uses.entry(key).or_insert(witness);
        }
        Self {
            param_index,
            uses,
            values,
        }
    }

    pub(super) fn argument_at_origin(&self, origin: Option<Id>, args: &[Id]) -> Option<Id> {
        argument_at_origin(&self.param_index, origin, args)
    }

    pub(super) fn origins(&self, expression: Id) -> impl Iterator<Item = Option<Id>> + '_ {
        origins(&self.values, expression)
    }

    pub(super) fn has_use(&self, function: Id, effect: FileEffect, parameter: Option<Id>) -> bool {
        self.uses.contains_key(&(function, effect, parameter))
    }

    pub(crate) fn uses(
        &self,
        target: Id,
        effect: FileEffect,
    ) -> impl Iterator<Item = FileUse> + '_ {
        self.uses
            .range((target, effect, None)..=(target, effect, Some(Id(u32::MAX))))
            .map(|(&(_, _, parameter), &witness)| FileUse { parameter, witness })
    }

    pub(crate) fn page(&self, target: Id, effect: FileEffect) -> UsePage {
        UsePage::bounded(self.uses(target, effect).count(), self.uses(target, effect))
    }
}
