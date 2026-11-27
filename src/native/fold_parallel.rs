//! Derive ordered segment joins from a total update in a file fold.
use super::{equivalence, fold_lookup};
use crate::{
    check::{Buildable, signature_matches},
    model::{Graph, Id, Node, Type},
};
use serde::Serialize;
use std::collections::BTreeMap;

pub(crate) const MAX_LANES: u8 = 4;
pub(crate) const MIN_LANE_BYTES: u32 = 256 * 1024;

#[derive(Clone, Copy)]
pub(crate) enum Join {
    Additive,
    LinearXor([u32; 32]),
    ModularAffine,
}

pub(crate) struct Plan {
    pub(crate) folds: BTreeMap<Id, Join>,
    pub(crate) receipt: Receipt,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    pub(crate) max_lanes: u8,
    additive_folds: usize,
    linear_folds: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    affine_folds: Option<usize>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    skipped: BTreeMap<&'static str, usize>,
}

impl Plan {
    pub(super) fn derive(
        program: &Buildable<'_>,
        max_lanes: u8,
        lookups: Option<&fold_lookup::Plan>,
    ) -> Self {
        let source = program.graph();
        let mut plan = Self {
            folds: BTreeMap::new(),
            receipt: Receipt {
                max_lanes,
                additive_folds: 0,
                linear_folds: 0,
                affine_folds: None,
                skipped: BTreeMap::new(),
            },
        };
        if max_lanes < 2 {
            return plan;
        }
        let mut examined = BTreeMap::new();
        for (&fold, node) in program.nodes() {
            let Node::FoldFile {
                state,
                byte,
                update,
                max_buffer_bytes,
                ..
            } = *node
            else {
                continue;
            };
            let cap = program
                .fold_buffer_cap()
                .map_or(max_buffer_bytes, |host| host.min(max_buffer_bytes));
            let candidate = match step(source, update, state, byte) {
                _ if cap < MIN_LANE_BYTES * 2 => Err("input_buffer_too_small"),
                None => Err("unsupported_update_shape"),
                Some(function) => *examined.entry(function).or_insert_with(|| {
                    let table = lookups.and_then(|plan| {
                        plan.calls
                            .get(&update)
                            .map(|found| found.values(&plan.graph))
                    });
                    join(source, function, table)
                }),
            };
            match candidate {
                Ok(join) => {
                    match join {
                        Join::Additive => plan.receipt.additive_folds += 1,
                        Join::LinearXor(_) => plan.receipt.linear_folds += 1,
                        Join::ModularAffine => *plan.receipt.affine_folds.get_or_insert(0) += 1,
                    }
                    plan.folds.insert(fold, join);
                }
                Err(reason) => *plan.receipt.skipped.entry(reason).or_default() += 1,
            }
        }
        plan
    }
}

fn step(graph: &Graph, update: Id, state: Id, byte: Id) -> Option<Id> {
    let Node::Call { function, ref args } = graph.nodes[&update] else {
        return None;
    };
    let [left, right] = args.as_slice() else {
        return None;
    };
    (matches!(graph.nodes[left], Node::Read { binding } if binding == state)
        && matches!(graph.nodes[right], Node::Read { binding } if binding == byte)
        && signature_matches(graph, function, Type::I32, [Type::I32; 2].into_iter()))
    .then_some(function)
}

fn join(graph: &Graph, function: Id, known_table: Option<&[i32]>) -> Result<Join, &'static str> {
    if let Some(linear) = known_table.and_then(linear_columns) {
        return Ok(Join::LinearXor(linear));
    }
    match equivalence::prove_modular_byte_update(graph, function, false) {
        Ok(true) => return Ok(Join::Additive),
        Err(reason @ ("solver_unavailable" | "solver_path_not_absolute")) => return Err(reason),
        _ => {}
    }
    let table_reason = match known_table {
        Some(_) => "nonlinear_transition",
        None => match fold_lookup::proved_table(graph, function, Graph::default().next_id) {
            Ok((candidate, step)) => match linear_columns(step.values(&candidate)) {
                Some(columns) => return Ok(Join::LinearXor(columns)),
                None => "nonlinear_transition",
            },
            Err(reason) => reason,
        },
    };
    match equivalence::prove_modular_byte_update(graph, function, true) {
        Ok(true) => Ok(Join::ModularAffine),
        Ok(false) => Err(table_reason),
        Err(reason) => Err(reason),
    }
}

/// With a proved lookup update, affinity of its full domain implies
/// a linear state transformation followed by a byte-dependent XOR.
fn linear_columns(table: &[i32]) -> Option<[u32; 32]> {
    let baseline = table[0];
    for left in 0..table.len() {
        for right in 0..table.len() {
            if table[left ^ right] != table[left] ^ table[right] ^ baseline {
                return None;
            }
        }
    }
    Some(std::array::from_fn(|bit| {
        let vector = 1u32 << bit;
        (vector >> 8) ^ (table[(vector & 255) as usize] ^ baseline) as u32
    }))
}
