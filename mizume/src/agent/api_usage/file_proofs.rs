use crate::{
    effects::{EffectIndex, PendingFileEffects, check_requirement},
    kernel::Outcome,
    model::{BooleanCondition, FileEffectPolicy, FilePermission, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

const MAX_POLICY_PERMISSIONS: usize = 8;

#[derive(Clone, Copy)]
pub(super) struct Scope {
    pub requirement: Id,
    target: Id,
}

#[derive(Serialize)]
pub(super) struct PolicyEvidence {
    target: Id,
    allowed_file_effects: Vec<FilePermission>,
    permission_count: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    when: Option<BooleanCondition>,
}

impl Scope {
    pub(super) fn evidence(self, graph: &Graph) -> PolicyEvidence {
        let Node::Requirement {
            allowed_file_effects: Some(policy),
            ..
        } = &graph.nodes[&self.requirement]
        else {
            unreachable!("proof evidence refers to a retained file policy");
        };
        let allowed = policy.permissions();
        PolicyEvidence {
            target: self.target,
            allowed_file_effects: allowed
                .iter()
                .take(MAX_POLICY_PERMISSIONS)
                .copied()
                .collect(),
            permission_count: allowed.len(),
            when: match policy {
                FileEffectPolicy::Always(_) => None,
                FileEffectPolicy::Conditional(rule) => Some(rule.when),
            },
        }
    }
}

pub(super) enum Verdict<'a> {
    Checked(Scope),
    Pending(Scope, &'a PendingFileEffects),
    Absent,
}

pub(super) struct Proofs {
    by_target: BTreeMap<Id, Vec<Id>>,
    checks: BTreeMap<Id, Option<PendingFileEffects>>,
    pub needs_paths: bool,
}

impl Proofs {
    pub(super) fn collect(
        graph: &Graph,
        requested: &[FilePermission],
        known: &[BooleanCondition],
    ) -> Self {
        let mut proofs = Self {
            by_target: BTreeMap::new(),
            checks: BTreeMap::new(),
            needs_paths: false,
        };
        let requested: BTreeSet<_> = requested.iter().copied().collect();
        for (&id, node) in &graph.nodes {
            let Node::Requirement {
                targets,
                retained: true,
                allowed_file_effects: Some(policy),
                ..
            } = node
            else {
                continue;
            };
            if matches!(policy, FileEffectPolicy::Conditional(rule) if !known.contains(&rule.when))
            {
                continue;
            }
            let allowed = policy.permissions();
            if !within_bound(allowed, &requested) {
                continue;
            }
            proofs.needs_paths |= allowed
                .iter()
                .any(|permission| !matches!(permission, FilePermission::Any(_)));
            for &target in targets {
                proofs.by_target.entry(target).or_default().push(id);
            }
        }
        proofs
    }

    pub(super) fn find(
        &mut self,
        graph: &Graph,
        index: &EffectIndex,
        function: Id,
        module: Id,
    ) -> Outcome<Verdict<'_>> {
        let requirements = [function, module].into_iter().flat_map(|target| {
            self.by_target
                .get(&target)
                .into_iter()
                .flatten()
                .map(move |&requirement| Scope {
                    target,
                    requirement,
                })
        });
        let mut pending = None;
        for scope in requirements {
            let id = scope.requirement;
            let check = match self.checks.entry(id) {
                Entry::Occupied(proof) => proof.into_mut(),
                Entry::Vacant(proof) => {
                    let Node::Requirement {
                        targets,
                        allowed_file_effects: Some(policy),
                        ..
                    } = &graph.nodes[&id]
                    else {
                        unreachable!("the index only includes retained file policies");
                    };
                    let mut diagnostics = Vec::new();
                    let result =
                        check_requirement(graph, index, id, targets, policy, &mut diagnostics);
                    if !diagnostics.is_empty() {
                        return Err(diagnostics);
                    }
                    proof.insert(result)
                }
            };
            if check.is_none() {
                return Ok(Verdict::Checked(scope));
            }
            pending.get_or_insert(scope);
        }
        Ok(match pending {
            Some(scope) => Verdict::Pending(
                scope,
                self.checks[&scope.requirement]
                    .as_ref()
                    .expect("a pending policy was checked"),
            ),
            None => Verdict::Absent,
        })
    }
}

fn within_bound(allowed: &BTreeSet<FilePermission>, requested: &BTreeSet<FilePermission>) -> bool {
    // Compare the declarations themselves. A parameter's stable identity can
    // survive moving to a different argument position in a later revision.
    allowed.iter().all(|permission| {
        let effect = match *permission {
            FilePermission::Any(kind)
            | FilePermission::Parameter { effect: kind, .. }
            | FilePermission::Argument { effect: kind, .. }
            | FilePermission::Role { effect: kind, .. } => kind,
        };
        requested.contains(&FilePermission::Any(effect)) || requested.contains(permission)
    })
}
