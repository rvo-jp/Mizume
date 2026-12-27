//! Derive ordered segment joins from a total update in a file fold.
use super::{
    affine_fold::schedule::{self, CopySchedule},
    equivalence, fold_lookup,
};
use crate::{
    check::{Buildable, signature_matches},
    model::{FoldInput, Graph, Id, Node, Type},
};
use serde::Serialize;
use std::collections::BTreeMap;

pub(crate) const MAX_LANES: u8 = 4;
pub(crate) const MIN_LANE_BYTES: u32 = 256 * 1024;
// Bound the number of starting modes evaluated in each segment.
const MAX_MODE_BITS: usize = 2;

#[derive(Clone, Copy)]
pub(crate) enum Join {
    Additive,
    LinearXor([u32; 32]),
    ModularAffine,
}

pub(crate) struct Reducer {
    pub(crate) field: Option<Id>,
    pub(crate) call: Id,
    pub(crate) function: Id,
    pub(crate) join: Join,
}

pub(crate) struct Fold {
    pub(crate) ty: Type,
    pub(crate) update: Update,
}

pub(crate) enum Update {
    Independent(Vec<Reducer>),
    Coupled {
        function: Id,
        fields: usize,
    },
    Finite {
        function: Id,
        fields: usize,
        mode: Vec<usize>,
        reset_bit: Option<usize>,
    },
    Copy(Box<CopySchedule>),
}

#[derive(Clone, Copy)]
struct RecordProof {
    valid: bool,
    reset_bit: Option<usize>,
}

pub(crate) struct Plan {
    pub(crate) folds: BTreeMap<Id, Fold>,
    pub(crate) receipt: Receipt,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    pub(crate) max_lanes: u8,
    additive_folds: usize,
    linear_folds: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    affine_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    record_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    coupled_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    finite_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    reset_mode_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    copy_folds: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    local_scans: Option<usize>,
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
                record_folds: None,
                coupled_folds: None,
                finite_folds: None,
                reset_mode_folds: None,
                copy_folds: None,
                local_scans: None,
                skipped: BTreeMap::new(),
            },
        };
        let mut examined = BTreeMap::new();
        let mut record_proofs = BTreeMap::new();
        for (&fold, node) in program.nodes() {
            let Node::FoldFile {
                initial,
                state,
                update,
                max_buffer_bytes,
                until,
                ref output,
                ..
            } = *node
            else {
                continue;
            };
            let input = FoldInput::selected(node).expect("checked fold input");
            let byte = match input {
                FoldInput::Byte(byte) => byte,
                other => {
                    let reason = if matches!(other, FoldInput::Block(_)) {
                        "block_requires_order"
                    } else {
                        "line_requires_order"
                    };
                    *plan.receipt.skipped.entry(reason).or_insert(0) += 1;
                    continue;
                }
            };
            let cap = program
                .fold_buffer_cap()
                .map_or(max_buffer_bytes, |host| host.min(max_buffer_bytes));
            let required_lanes = u32::from(max_lanes.min(2));
            let candidate = if output.is_some() {
                Err("output_requires_order")
            } else if until.is_some() {
                Err("early_stop_requires_order")
            } else if cap < MIN_LANE_BYTES * required_lanes {
                Err("input_buffer_too_small")
            } else if max_lanes == 1 {
                copy_fold(source, initial, state, byte, update)
                    .filter(|fold| matches!(&fold.update, Update::Copy(layout) if layout.local.is_some()))
                    .ok_or("no_local_scan")
            } else {
                fold_steps(
                    source,
                    state,
                    byte,
                    update,
                    |call, function| {
                        *examined.entry(function).or_insert_with(|| {
                            let table = lookups.and_then(|plan| {
                                plan.calls.get(&call).map(|found| found.values(&plan.graph))
                            });
                            join(source, function, table)
                        })
                    },
                    |function, record, mode| {
                        *record_proofs.entry(function).or_insert_with(|| {
                            let valid = equivalence::prove_record_byte_update(
                                source, function, record, mode,
                            )?;
                            let reset_bit = if valid && mode.len() == MAX_MODE_BITS {
                                mode.iter().position(|&field| {
                                    equivalence::proves_mode_reset(
                                        source, function, record, mode, field,
                                    )
                                })
                            } else {
                                None
                            };
                            Ok(RecordProof { valid, reset_bit })
                        })
                    },
                )
                .or_else(|reason| copy_fold(source, initial, state, byte, update).ok_or(reason))
            };
            match candidate {
                Ok(schedule) => {
                    match &schedule.update {
                        Update::Copy(layout) => {
                            *plan.receipt.copy_folds.get_or_insert(0) += 1;
                            if layout.local.is_some() {
                                *plan.receipt.local_scans.get_or_insert(0) += 1;
                            }
                        }
                        Update::Coupled { .. } => *plan.receipt.coupled_folds.get_or_insert(0) += 1,
                        Update::Finite { reset_bit, .. } => {
                            *plan.receipt.finite_folds.get_or_insert(0) += 1;
                            if reset_bit.is_some() {
                                *plan.receipt.reset_mode_folds.get_or_insert(0) += 1;
                            }
                        }
                        Update::Independent(_) if matches!(schedule.ty, Type::Record(_)) => {
                            *plan.receipt.record_folds.get_or_insert(0) += 1;
                        }
                        Update::Independent(reducers) => match reducers[0].join {
                            Join::Additive => plan.receipt.additive_folds += 1,
                            Join::LinearXor(_) => plan.receipt.linear_folds += 1,
                            Join::ModularAffine => *plan.receipt.affine_folds.get_or_insert(0) += 1,
                        },
                    }
                    plan.folds.insert(fold, schedule);
                }
                Err(reason) => *plan.receipt.skipped.entry(reason).or_default() += 1,
            }
        }
        plan
    }
}

fn copy_fold(graph: &Graph, initial: Id, state: Id, byte: Id, update: Id) -> Option<Fold> {
    let Node::Parameter {
        ty: ty @ Type::Record(record),
        ..
    } = graph.nodes[&state]
    else {
        return None;
    };
    let function = step(graph, update, state, byte, None, ty)?;
    let layout = schedule::plan(graph, function, initial, record)?;
    Some(Fold {
        ty,
        update: Update::Copy(Box::new(layout)),
    })
}

fn fold_steps(
    graph: &Graph,
    state: Id,
    byte: Id,
    update: Id,
    mut prove: impl FnMut(Id, Id) -> Result<Join, &'static str>,
    mut prove_record: impl FnMut(Id, Id, &[Id]) -> Result<RecordProof, &'static str>,
) -> Result<Fold, &'static str> {
    const UNSUPPORTED: &str = "unsupported_update_shape";
    let Node::Parameter { ty, .. } = graph.nodes[&state] else {
        return Err(UNSUPPORTED);
    };
    let entries = match (ty, &graph.nodes[&update]) {
        (Type::I32, _) => vec![(None, update)],
        (Type::Record(record), Node::Call { .. }) => {
            let fields = graph.record_fields(record).expect("validated fold state");
            if fields.is_empty() {
                return Err(UNSUPPORTED);
            }
            let mut mode = Vec::new();
            for (index, field) in fields.iter().enumerate() {
                match graph.nodes[field] {
                    Node::RecordField { ty: Type::I32, .. } => {}
                    Node::RecordField { ty: Type::Bool, .. } if mode.len() < MAX_MODE_BITS => {
                        mode.push(index);
                    }
                    _ => return Err(UNSUPPORTED),
                }
            }
            let function = step(graph, update, state, byte, None, ty).ok_or(UNSUPPORTED)?;
            let mode_fields: Vec<_> = mode.iter().map(|&index| fields[index]).collect();
            let proof = prove_record(function, record, &mode_fields)?;
            if !proof.valid {
                return Err(if mode.is_empty() {
                    "nonlinear_transition"
                } else {
                    "counter_dependent_transition"
                });
            }
            let fields = fields.len();
            let update = if mode.is_empty() {
                Update::Coupled { function, fields }
            } else {
                Update::Finite {
                    function,
                    fields,
                    mode,
                    reset_bit: proof.reset_bit,
                }
            };
            return Ok(Fold { ty, update });
        }
        (Type::Record(expected), Node::RecordValue { record, fields })
            if expected == *record
                && !fields.is_empty()
                && graph
                    .record_fields(*record)
                    .is_some_and(|declared| fields.len() == declared.len()) =>
        {
            fields
                .iter()
                .map(|field| (Some(field.field), field.value))
                .collect()
        }
        _ => return Err(UNSUPPORTED),
    };
    // Each output must depend only on its own previous field and this byte.
    let steps = entries
        .into_iter()
        .map(|(field, call)| {
            step(graph, call, state, byte, field, Type::I32)
                .map(|function| (field, call, function))
                .ok_or(UNSUPPORTED)
        })
        .collect::<Result<Vec<_>, _>>()?;
    let reducers = steps
        .into_iter()
        .map(|(field, call, function)| {
            Ok(Reducer {
                field,
                call,
                function,
                join: prove(call, function)?,
            })
        })
        .collect::<Result<_, _>>()?;
    Ok(Fold {
        ty,
        update: Update::Independent(reducers),
    })
}

fn step(graph: &Graph, update: Id, state: Id, byte: Id, field: Option<Id>, ty: Type) -> Option<Id> {
    let Node::Call { function, ref args } = graph.nodes[&update] else {
        return None;
    };
    let invocation = graph.invocation(function, args)?;
    let [left, right] = invocation.arguments.as_ref() else {
        return None;
    };
    let source = match field {
        None => *left,
        Some(field) => match graph.nodes[left] {
            Node::RecordGet {
                value,
                field: actual,
            } if actual == field => value,
            _ => return None,
        },
    };
    (matches!(graph.nodes[&source], Node::Read { binding } if binding == state)
        && matches!(graph.nodes[right], Node::Read { binding } if binding == byte)
        && signature_matches(graph, function, ty, [ty, Type::I32].into_iter()))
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
    if table.len() != 256 {
        return None;
    }
    let columns = equivalence::affine_table_columns(table)?;
    Some(std::array::from_fn(|bit| {
        ((1u32 << bit) >> 8) ^ columns.get(bit).copied().unwrap_or(0)
    }))
}
