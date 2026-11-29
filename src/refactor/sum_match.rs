//! Construct the cases whose alternatives and binding types are already determined.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, MAX_SUM_VARIANTS, Node, SumArm, Type},
};
use serde::Serialize;

#[derive(Serialize)]
pub(crate) struct ScaffoldedMatch {
    node: Id,
    sum: Id,
    arms: Vec<SumArm>,
}

pub(crate) fn scaffold(graph: &mut Graph, hole: Id, binding: Id) -> Outcome<ScaffoldedMatch> {
    let Some(Node::Hole { ty: returns }) = graph.nodes.get(&hole) else {
        return Err(failure(
            "expected_hole",
            hole,
            "select the expression hole to fill",
        ));
    };
    let Some(
        Node::Parameter {
            ty: Type::Sum(sum), ..
        }
        | Node::Let {
            ty: Type::Sum(sum), ..
        },
    ) = graph.nodes.get(&binding)
    else {
        return Err(failure(
            "expected_sum_binding",
            binding,
            "select an in-scope sum binding",
        ));
    };
    let returns = *returns;
    let sum = *sum;
    let variants = graph
        .sum_variants(sum)
        .filter(|variants| (1..=MAX_SUM_VARIANTS).contains(&variants.len()))
        .ok_or_else(|| failure("invalid_sum_type", sum, "select a declared sum"))?;

    let mut candidate = graph.clone();
    let value = insert_node(&mut candidate, Node::Read { binding })?;
    let mut arms = Vec::with_capacity(variants.len());
    for &variant in variants {
        let Some(payload) = graph.sum_payload(sum, variant) else {
            return Err(failure(
                "invalid_sum_variant",
                variant,
                "the variant must belong to the sum",
            ));
        };
        let binding = payload
            .map(|ty| {
                insert_node(
                    &mut candidate,
                    Node::Parameter {
                        name: "payload".to_owned(),
                        ty,
                    },
                )
            })
            .transpose()?;
        let result = insert_node(&mut candidate, Node::Hole { ty: returns })?;
        arms.push(SumArm {
            variant,
            binding,
            result,
        });
    }
    candidate.nodes.insert(
        hole,
        Node::MatchSum {
            sum,
            value,
            returns,
            arms: arms.clone(),
        },
    );
    validate(&candidate)?;
    *graph = candidate;
    Ok(ScaffoldedMatch {
        node: hole,
        sum,
        arms,
    })
}
