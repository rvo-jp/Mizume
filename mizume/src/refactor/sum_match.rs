//! Construct the cases whose alternatives and binding types are already determined.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, MAX_SUM_VARIANTS, Node, SumArm, Type},
};
use serde::{Deserialize, Serialize};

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
        arms.push(empty_arm(&mut candidate, variant, payload, returns)?);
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

fn empty_arm(
    graph: &mut Graph,
    variant: Id,
    payload: Option<Type>,
    returns: Type,
) -> Outcome<SumArm> {
    let binding = payload
        .map(|ty| {
            insert_node(
                graph,
                Node::Parameter {
                    name: "payload".to_owned(),
                    ty,
                },
            )
        })
        .transpose()?;
    let result = insert_node(graph, Node::Hole { ty: returns })?;
    Ok(SumArm {
        variant,
        alternatives: Vec::new(),
        binding,
        result,
    })
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ExtendSum {
    sum: Id,
    name: String,
    payload: Option<Type>,
    reuse: Option<Id>,
}

#[derive(Serialize)]
pub(crate) struct ExtendedSum {
    sum: Id,
    variant: Id,
    updated_matches: usize,
    created_holes: usize,
}

impl ExtendSum {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<ExtendedSum> {
        let Self {
            sum,
            name,
            payload,
            reuse,
        } = self;
        let Some(Node::SumType {
            name: sum_name,
            variants,
        }) = graph.nodes.get(&sum)
        else {
            return Err(failure("invalid_sum_type", sum, "select the sum to extend"));
        };
        if variants.len() >= MAX_SUM_VARIANTS {
            return Err(failure(
                "invalid_sum_type",
                sum,
                "the sum already has the maximum number of variants",
            ));
        }
        if let Some(reuse) = reuse
            && graph.sum_payload(sum, reuse) != Some(payload)
        {
            return Err(failure(
                "incompatible_sum_variant",
                reuse,
                "reuse a variant of this sum with the same payload type",
            ));
        }

        let mut candidate = graph.clone();
        let variant = insert_node(&mut candidate, Node::SumVariant { name, payload })?;
        let mut variants = variants.clone();
        variants.push(variant);
        candidate.nodes.insert(
            sum,
            Node::SumType {
                name: sum_name.clone(),
                variants,
            },
        );

        let mut updated_matches = 0;
        for edge in graph.incoming().to(sum) {
            let id = edge.source;
            let Node::MatchSum {
                sum: matched,
                value,
                returns,
                arms,
            } = &graph.nodes[&id]
            else {
                continue;
            };
            if *matched != sum {
                continue;
            }
            let mut arms = arms.clone();
            if let Some(previous) = reuse {
                let arm = arms
                    .iter_mut()
                    .find(|arm| arm.variants().any(|id| id == previous))
                    .ok_or_else(|| {
                        failure(
                            "nonexhaustive_sum_match",
                            id,
                            "include the existing variant to reuse",
                        )
                    })?;
                arm.alternatives.push(variant);
            } else {
                arms.push(empty_arm(&mut candidate, variant, payload, *returns)?);
            }
            candidate.nodes.insert(
                id,
                Node::MatchSum {
                    sum,
                    value: *value,
                    returns: *returns,
                    arms,
                },
            );
            updated_matches += 1;
        }
        validate(&candidate)?;
        *graph = candidate;
        Ok(ExtendedSum {
            sum,
            variant,
            updated_matches,
            created_holes: if reuse.is_some() { 0 } else { updated_matches },
        })
    }
}
