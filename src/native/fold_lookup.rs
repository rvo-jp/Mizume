//! Synthesize a lookup only when one byte step is proven to preserve all results.
use super::{equivalence, returns};
use crate::{
    check::{Buildable, signature_matches},
    kernel::{Outcome, insert_node},
    model::{Graph, Id, Input, Literal, Node, Operator, ReturnValue, Type},
};
use serde::Serialize;
use std::collections::BTreeMap;

const OCTETS: i32 = 256;
// LLVM emits an additional entry for the default in an I32Table.
const TABLE_BYTES: u32 = (OCTETS as u32 + 1) * size_of::<i32>() as u32;

pub(crate) struct Plan {
    pub(crate) graph: Graph,
    pub(crate) calls: BTreeMap<Id, Id>,
    pub(crate) receipt: Receipt,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    budget_bytes: u32,
    table_bytes: u32,
    proved_updates: usize,
    specialized_calls: usize,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    skipped: BTreeMap<&'static str, usize>,
}

impl Plan {
    pub(super) fn derive(program: &Buildable<'_>, budget_bytes: u32) -> Self {
        let source = program.graph();
        let mut plan = Self {
            graph: Graph {
                next_id: source.next_id,
                ..Graph::default()
            },
            calls: BTreeMap::new(),
            receipt: Receipt {
                budget_bytes,
                table_bytes: 0,
                proved_updates: 0,
                specialized_calls: 0,
                skipped: BTreeMap::new(),
            },
        };
        if budget_bytes < TABLE_BYTES {
            return plan;
        }
        let mut examined = BTreeMap::new();
        for (_, node) in program.nodes() {
            let Node::FoldFile { byte, update, .. } = *node else {
                continue;
            };
            let mut pending = vec![update];
            while let Some(id) = pending.pop() {
                let node = &source.nodes[&id];
                node.children(|child, _| pending.push(child));
                let Node::Call { function, args } = node else {
                    continue;
                };
                if !matches!(args.as_slice(), [_, arg]
                    if matches!(source.nodes[arg], Node::Read { binding } if binding == byte))
                    || !signature_matches(source, *function, Type::I32, [Type::I32; 2].into_iter())
                {
                    continue;
                }
                let candidate = examined
                    .entry(*function)
                    .or_insert_with(|| plan.candidate(source, *function));
                if let Some(candidate) = candidate {
                    plan.calls.insert(id, *candidate);
                }
            }
        }
        plan.receipt.specialized_calls = plan.calls.len();
        plan
    }

    fn candidate(&mut self, source: &Graph, function: Id) -> Option<Id> {
        if TABLE_BYTES > self.receipt.budget_bytes - self.receipt.table_bytes {
            self.skip("table_budget_exhausted");
            return None;
        }
        let Some(values) = sample(source, function) else {
            self.skip("unobserved_original_step");
            return None;
        };
        let mut candidate = Graph {
            next_id: self.graph.next_id,
            ..Graph::default()
        };
        let Ok(generated) = build(&mut candidate, values) else {
            self.skip("generated_ids_exhausted");
            return None;
        };
        if let Err(reason) =
            equivalence::prove_byte_update((source, function), (&candidate, generated))
        {
            self.skip(reason);
            return None;
        }
        self.graph.nodes.append(&mut candidate.nodes);
        self.graph.next_id = candidate.next_id;
        self.receipt.table_bytes += TABLE_BYTES;
        self.receipt.proved_updates += 1;
        Some(generated)
    }

    fn skip(&mut self, reason: &'static str) {
        *self.receipt.skipped.entry(reason).or_default() += 1;
    }
}

fn sample(graph: &Graph, function: Id) -> Option<Vec<i32>> {
    let states: Vec<_> = (0..OCTETS)
        .map(|state| [Input::I32(state), Input::I32(0)])
        .collect();
    let target = [function];
    let placeholder = ReturnValue::Scalar(Literal::Integer(0));
    let examples: Vec<_> = states
        .iter()
        .map(|state| (function, target.as_slice(), state.as_slice(), &placeholder))
        .collect();
    let observed = returns::probe_group(graph, &examples).ok()?;
    if observed.len() != states.len() {
        return None;
    }
    observed
        .into_iter()
        .map(|case| match case.result.actual? {
            ReturnValue::Scalar(Literal::Integer(value)) => Some(value),
            _ => None,
        })
        .collect()
}

fn build(graph: &mut Graph, values: Vec<i32>) -> Outcome<Id> {
    let mut insert = |node| insert_node(graph, node);
    let state = insert(Node::Parameter {
        name: "state".into(),
        ty: Type::I32,
    })?;
    let byte = insert(Node::Parameter {
        name: "byte".into(),
        ty: Type::I32,
    })?;
    let state_for_index = insert(Node::Read { binding: state })?;
    let byte_for_index = insert(Node::Read { binding: byte })?;
    let mix = insert(Node::Binary {
        op: Operator::BitXor,
        left: state_for_index,
        right: byte_for_index,
    })?;
    let scale = insert(Literal::Integer(1 << 24).node())?;
    let shifted = insert(Node::Binary {
        op: Operator::Multiply,
        left: mix,
        right: scale,
    })?;
    let shift = insert(Literal::Integer(24).node())?;
    let index = insert(Node::Binary {
        op: Operator::LogicalShiftRight,
        left: shifted,
        right: shift,
    })?;
    let selected = insert(Node::I32Table {
        index,
        values,
        default: 0,
    })?;
    let state_for_upper = insert(Node::Read { binding: state })?;
    let shift = insert(Literal::Integer(8).node())?;
    let upper = insert(Node::Binary {
        op: Operator::LogicalShiftRight,
        left: state_for_upper,
        right: shift,
    })?;
    let result = insert(Node::Binary {
        op: Operator::BitXor,
        left: upper,
        right: selected,
    })?;
    let body = insert(Node::Block {
        statements: Vec::new(),
    })?;
    insert(Node::Function {
        name: "fold_lookup".into(),
        params: vec![state, byte],
        returns: Type::I32,
        body,
        result,
    })
}
