//! Compare public C declarations and report parameter reorders within a tracked graph.
use super::AlignedBase;
use crate::{
    effects::{Effect, EffectIndex},
    model::c_abi::exports,
    model::{CAbiType, CArgument, CSignatureRef, Graph, Id, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

/// Public entry points share the native startup environment of one dylib.
pub(super) fn shared_library_examples(
    base: &Graph,
    candidate: &Graph,
    affected: &BTreeSet<Id>,
) -> Vec<Id> {
    let snapshots = [base, candidate];
    let updated = snapshots
        .iter()
        .any(|graph| exports(graph).any(|(id, _, _, _)| affected.contains(&id)));
    if !updated {
        return Vec::new();
    }
    let links_native = snapshots.iter().any(|graph| {
        if !graph.has_native_imports() {
            return false;
        }
        let effects = EffectIndex::of(graph, false);
        exports(graph)
            .any(|(_, _, function, _)| effects.witness(function, Effect::ExternalCall).is_some())
    });
    if !links_native {
        return Vec::new();
    }
    let mut shared = Vec::new();
    for (&id, node) in &base.nodes {
        let Node::Requirement {
            retained: true,
            expected_result: Some(_),
            targets,
            ..
        } = node
        else {
            continue;
        };
        let [target] = targets.as_slice() else {
            continue;
        };
        if !affected.contains(&id) && matches!(base.nodes[target], Node::CExport { .. }) {
            shared.push(id);
        }
    }
    shared
}

#[derive(Default, Serialize)]
pub(super) struct Summary {
    original: usize,
    preserved: usize,
    pub(super) removed_symbols: usize,
    pub(super) changed_signatures: usize,
    added_symbols: usize,
    #[serde(skip_serializing_if = "is_zero")]
    changed_parameter_bindings: usize,
}

#[derive(Serialize)]
pub(super) struct Row<'a> {
    id: Id,
    symbol: &'a str,
    #[serde(flatten)]
    difference: Difference,
}

impl Row<'_> {
    pub(super) fn declaration_changed(&self) -> bool {
        !matches!(self.difference, Difference::ChangedParameterBindings { .. })
    }
}

#[derive(Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Difference {
    RemovedSymbol,
    ChangedParameterBindings {
        current_id: Id,
        changed_arguments: usize,
        arguments: Vec<ArgumentBinding>,
    },
    ChangedSignature {
        current_id: Id,
        old_parameter_count: usize,
        current_parameter_count: usize,
        changed_parameter_types: usize,
        #[serde(skip_serializing_if = "is_false")]
        changed_layout: bool,
        #[serde(skip_serializing_if = "Vec::is_empty")]
        parameters: Vec<ParameterDifference>,
        #[serde(skip_serializing_if = "Option::is_none")]
        returns: Option<TypeDifference>,
    },
}

#[derive(Serialize)]
struct ArgumentBinding {
    argument: usize,
    part: &'static str,
    base_parameter: Id,
    current_parameter: Id,
}

#[derive(Serialize)]
struct ParameterDifference {
    argument: usize,
    #[serde(flatten)]
    change: TypeDifference,
    #[serde(skip_serializing_if = "Option::is_none")]
    length_passing: Option<LengthPassingDifference>,
}

#[derive(Serialize)]
struct LengthPassingDifference {
    before: LengthPassing,
    after: LengthPassing,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum LengthPassing {
    Value,
    Pointer,
}

impl From<bool> for LengthPassing {
    fn from(counted: bool) -> Self {
        if counted { Self::Pointer } else { Self::Value }
    }
}

#[derive(Serialize)]
struct TypeDifference {
    before: CAbiType,
    after: CAbiType,
}

fn is_false(value: &bool) -> bool {
    !value
}

fn is_zero(value: &usize) -> bool {
    *value == 0
}

/// Compare the same allocated function after the baseline has been aligned.
/// Callers pass a signature whose physical argument layout is unchanged.
fn moved_arguments(
    base: &AlignedBase,
    candidate: &Graph,
    function: Id,
    signature: CSignatureRef<'_>,
) -> (usize, Vec<ArgumentBinding>) {
    let (Some(Node::Function { params: before, .. }), Some(Node::Function { params: after, .. })) = (
        base.graph.nodes.get(&function),
        candidate.nodes.get(&function),
    ) else {
        return (0, Vec::new());
    };
    if before == after
        || before.iter().collect::<BTreeSet<_>>() != after.iter().collect::<BTreeSet<_>>()
    {
        return (0, Vec::new());
    }
    let mut changed = 0;
    let mut arguments = Vec::new();
    for (argument, part) in signature.public_arguments().iter().enumerate() {
        let (index, part) = match *part {
            CArgument::Value { parameter } => (parameter, "value"),
            CArgument::Address { parameter } => (parameter, "address"),
            CArgument::Length { parameter, .. } => (parameter, "length"),
            CArgument::Resource => continue,
        };
        if before[index] != after[index] {
            changed += 1;
            if arguments.len() < 4 {
                arguments.push(ArgumentBinding {
                    argument,
                    part,
                    base_parameter: base.source_id(before[index]),
                    current_parameter: after[index],
                });
            }
        }
    }
    (changed, arguments)
}

pub(super) fn compare<'a>(
    baseline: &'a AlignedBase,
    candidate: &Graph,
) -> (Summary, BTreeMap<Id, Row<'a>>) {
    let base = &baseline.graph;
    let tracked = baseline.historical().tracked_ids.is_some() && candidate.tracked_ids.is_some();
    let mut current: BTreeMap<_, _> = exports(candidate)
        .map(|(id, symbol, function, sig)| (symbol, (id, function, sig)))
        .collect();
    let mut summary = Summary::default();
    let mut rows = BTreeMap::new();
    for (id, symbol, function, before) in exports(base) {
        summary.original += 1;
        let difference = if let Some((current_id, target, after)) = current.remove(symbol) {
            let mut parameters = Vec::new();
            let mut changed_parameter_types = 0;
            for (argument, ((before, before_counted), (after, after_counted))) in before
                .abi_parameters()
                .zip(after.abi_parameters())
                .enumerate()
            {
                if before != after || before_counted != after_counted {
                    changed_parameter_types += 1;
                    if parameters.len() < 4 {
                        parameters.push(ParameterDifference {
                            argument,
                            change: TypeDifference { before, after },
                            length_passing: (before_counted != after_counted).then(|| {
                                LengthPassingDifference {
                                    before: before_counted.into(),
                                    after: after_counted.into(),
                                }
                            }),
                        });
                    }
                }
            }
            let old_parameter_count = before.params().len();
            let current_parameter_count = after.params().len();
            let (old_result, result) = (before.returns(), after.returns());
            let changed_layout = !before.same_public_layout(after);
            if !changed_layout
                && old_parameter_count == current_parameter_count
                && changed_parameter_types == 0
                && old_result == result
            {
                summary.preserved += 1;
                if !tracked || function != target {
                    continue;
                }
                let (changed_arguments, arguments) =
                    moved_arguments(baseline, candidate, function, before);
                if changed_arguments == 0 {
                    continue;
                }
                summary.changed_parameter_bindings += 1;
                Difference::ChangedParameterBindings {
                    current_id,
                    changed_arguments,
                    arguments,
                }
            } else {
                summary.changed_signatures += 1;
                Difference::ChangedSignature {
                    current_id,
                    old_parameter_count,
                    current_parameter_count,
                    changed_parameter_types,
                    changed_layout,
                    parameters,
                    returns: (old_result != result).then_some(TypeDifference {
                        before: old_result,
                        after: result,
                    }),
                }
            }
        } else {
            summary.removed_symbols += 1;
            Difference::RemovedSymbol
        };
        rows.insert(
            id,
            Row {
                id,
                symbol,
                difference,
            },
        );
    }
    summary.added_symbols = current.len();
    (summary, rows)
}
