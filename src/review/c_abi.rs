//! Compare the public C declarations by link name, independent of graph IDs.
use crate::{
    effects::EffectIndex,
    library::exports,
    model::{CAbiType, Graph, Id, Node},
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
        let effects = EffectIndex::build(graph, false);
        exports(graph).any(|(_, _, function, _)| effects.report(function).external_call.is_some())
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
}

#[derive(Serialize)]
pub(super) struct Row<'a> {
    id: Id,
    symbol: &'a str,
    #[serde(flatten)]
    difference: Difference,
}

#[derive(Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Difference {
    RemovedSymbol,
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

pub(super) fn compare<'a>(base: &'a Graph, candidate: &Graph) -> (Summary, BTreeMap<Id, Row<'a>>) {
    let mut current: BTreeMap<_, _> = exports(candidate)
        .map(|(id, symbol, _, sig)| (symbol, (id, sig)))
        .collect();
    let mut summary = Summary::default();
    let mut rows = BTreeMap::new();
    for (id, symbol, _, before) in exports(base) {
        summary.original += 1;
        let difference = if let Some((current_id, after)) = current.remove(symbol) {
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
                continue;
            }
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
