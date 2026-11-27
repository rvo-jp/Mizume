use crate::{
    effects::{EffectIndex, PendingFileEffects, check_requirement},
    kernel::Outcome,
    model::{FilePermission, Graph, Id, Node},
};
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

pub(super) enum Verdict<'a> {
    Checked(Id),
    Pending(&'a PendingFileEffects),
    Absent,
}

pub(super) struct Proofs {
    by_target: BTreeMap<Id, Vec<Id>>,
    checks: BTreeMap<Id, Option<PendingFileEffects>>,
    pub needs_paths: bool,
}

impl Proofs {
    pub(super) fn collect(graph: &Graph, requested: &[FilePermission]) -> Self {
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
                allowed_file_effects: Some(allowed),
                ..
            } = node
            else {
                continue;
            };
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
        let requirements = [function, module]
            .into_iter()
            .flat_map(|target| self.by_target.get(&target).into_iter().flatten());
        let mut pending = None;
        for &id in requirements {
            let check = match self.checks.entry(id) {
                Entry::Occupied(proof) => proof.into_mut(),
                Entry::Vacant(proof) => {
                    let Node::Requirement {
                        targets,
                        allowed_file_effects: Some(allowed),
                        ..
                    } = &graph.nodes[&id]
                    else {
                        unreachable!("the index only includes retained file policies");
                    };
                    let mut diagnostics = Vec::new();
                    let result =
                        check_requirement(graph, index, id, targets, allowed, &mut diagnostics);
                    if !diagnostics.is_empty() {
                        return Err(diagnostics);
                    }
                    proof.insert(result)
                }
            };
            if check.is_none() {
                return Ok(Verdict::Checked(id));
            }
            pending.get_or_insert(id);
        }
        Ok(match pending {
            Some(id) => Verdict::Pending(
                self.checks[&id]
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
            | FilePermission::Argument { effect: kind, .. } => kind,
        };
        requested.contains(&FilePermission::Any(effect)) || requested.contains(permission)
    })
}
