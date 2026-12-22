//! Recognition and host-approved lowering of the reflected IEEE byte recurrence.
use crate::{
    check::{Buildable, executable_nodes},
    digest::is_sha256,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node, Operator, Type},
};
use serde::Serialize;
use std::{collections::BTreeSet, env};

const APPROVAL: &str = "MIZUME_APPROVED_CRC32_ARCHIVE";
pub(super) const SYMBOL: &str = "crc32_z";
const POLYNOMIAL: u32 = 0xedb8_8320;

#[derive(Clone, Copy, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Builtin {
    Aarch64Ieee,
    Aarch64Dispatch,
    #[serde(rename = "slicing_by_8")]
    SlicingBy8,
}

#[derive(Eq, PartialEq, Serialize)]
pub(crate) struct BuiltinPlan {
    pub(crate) implementation: Builtin,
    pub(crate) folds: BTreeSet<Id>,
}

#[derive(Eq, PartialEq, Serialize)]
pub(crate) struct Plan {
    pub(super) archive_sha256: String,
    pub(crate) folds: BTreeSet<Id>,
}

pub(crate) fn may_select(graph: &Graph) -> bool {
    let Some(entry) = graph.entry.filter(|_| env::var_os(APPROVAL).is_some()) else {
        return false;
    };
    executable_nodes(graph, entry)
        .into_iter()
        .filter_map(|id| graph.nodes.get(&id))
        .any(|node| matches_fold(graph, node))
}

pub(super) fn canonical_folds(program: &Buildable<'_>) -> BTreeSet<Id> {
    let graph = program.graph();
    program
        .nodes()
        .filter_map(|(&id, node)| matches_fold(graph, node).then_some(id))
        .collect()
}

impl Plan {
    pub(super) fn select(program: &Buildable<'_>) -> Outcome<Option<Self>> {
        let Some(approval) = env::var_os(APPROVAL) else {
            return Ok(None);
        };
        let graph = program.graph();
        let folds = canonical_folds(program);
        let Some(&fold) = folds.first() else {
            return Ok(None);
        };
        let archive_sha256 = approval
            .into_string()
            .ok()
            .filter(|digest| is_sha256(digest))
            .ok_or_else(|| {
                failure(
                    "invalid_crc32_archive",
                    fold,
                    format!("{APPROVAL} must be a lowercase SHA-256 digest"),
                )
            })?;
        if let Some(&id) = program.imports().iter().find(|&&id| {
            graph.nodes[&id]
                .native_symbols()
                .any(|symbol| symbol == SYMBOL)
        }) {
            return Err(failure(
                "native_runtime_symbol_conflict",
                id,
                format!("the approved CRC lowering already declares {SYMBOL}"),
            ));
        }
        Ok(Some(Self {
            archive_sha256,
            folds,
        }))
    }
}

fn matches_fold(graph: &Graph, node: &Node) -> bool {
    let Node::FoldView {
        state,
        byte,
        update,
        ..
    } = *node
    else {
        return false;
    };
    let Some(Node::Call { function, args }) = graph.nodes.get(&update) else {
        return false;
    };
    let Some(invocation) = graph.invocation(*function, args) else {
        return false;
    };
    let [state_arg, byte_arg] = invocation.arguments[..] else {
        return false;
    };
    if !reads(graph, state_arg, state) || !reads(graph, byte_arg, byte) {
        return false;
    }
    let Some(Node::Function {
        params,
        body,
        returns: Type::I32,
        result,
        ..
    }) = graph.nodes.get(function)
    else {
        return false;
    };
    let [seed, octet] = params[..] else {
        return false;
    };
    matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty())
        && matches_update(graph, *result, seed, octet)
}

fn matches_update(graph: &Graph, result: Id, seed: Id, octet: Id) -> bool {
    let Some((shifted, lookup)) = binary(graph, result, Operator::BitXor) else {
        return false;
    };
    let Some((seed_value, shift)) = binary(graph, shifted, Operator::LogicalShiftRight) else {
        return false;
    };
    let Some(Node::I32Table {
        index,
        values,
        default: 0,
    }) = graph.nodes.get(&lookup)
    else {
        return false;
    };
    let Some((value, high)) = binary(graph, *index, Operator::Subtract) else {
        return false;
    };
    let Some((high_byte, factor)) = binary(graph, high, Operator::Multiply) else {
        return false;
    };
    let Some((value_again, shift_again)) = binary(graph, high_byte, Operator::LogicalShiftRight)
    else {
        return false;
    };
    // x - ((x >> 8) * 256), with wrapping i32 arithmetic, is the low byte.
    reads(graph, seed_value, seed)
        && integer(graph, shift, 8)
        && xor_reads(graph, value, seed, octet)
        && xor_reads(graph, value_again, seed, octet)
        && integer(graph, shift_again, 8)
        && integer(graph, factor, 256)
        && values.len() == 256
        && values
            .iter()
            .enumerate()
            .all(|(octet, &entry)| entry as u32 == initial_table_entry(octet))
}

fn initial_table_entry(octet: usize) -> u32 {
    (0..8).fold(octet as u32, |crc, _| {
        (crc >> 1) ^ ((crc & 1).wrapping_neg() & POLYNOMIAL)
    })
}

pub(crate) fn byte_tables() -> [[u32; 256]; 8] {
    let mut tables = [[0; 256]; 8];
    tables[0] = std::array::from_fn(initial_table_entry);
    for depth in 1..tables.len() {
        let prior = tables[depth - 1];
        for (index, state) in prior.into_iter().enumerate() {
            tables[depth][index] = (state >> 8) ^ tables[0][(state & 255) as usize];
        }
    }
    tables
}

fn binary(graph: &Graph, id: Id, operator: Operator) -> Option<(Id, Id)> {
    match graph.nodes.get(&id) {
        Some(Node::Binary { op, left, right }) if *op == operator => Some((*left, *right)),
        _ => None,
    }
}

fn reads(graph: &Graph, id: Id, expected: Id) -> bool {
    matches!(graph.nodes.get(&id), Some(Node::Read { binding }) if *binding == expected)
}

fn integer(graph: &Graph, id: Id, expected: i32) -> bool {
    matches!(graph.nodes.get(&id), Some(Node::I32 { value }) if *value == expected)
}

fn xor_reads(graph: &Graph, id: Id, seed: Id, octet: Id) -> bool {
    binary(graph, id, Operator::BitXor)
        .is_some_and(|(left, right)| reads(graph, left, seed) && reads(graph, right, octet))
}
