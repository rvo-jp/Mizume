use crate::{
    check::{CheckMode, analyze, validate},
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Literal, Node},
};
use serde::Serialize;

#[derive(Serialize)]
pub(crate) struct SynthesizedDelegations {
    requirement: Id,
    implemented_wrappers: usize,
}

pub(crate) fn implement(graph: &mut Graph, requirement: Id) -> Outcome<SynthesizedDelegations> {
    let Some(Node::Requirement {
        delegation: Some(spec),
        ..
    }) = graph.nodes.get(&requirement)
    else {
        return Err(failure(
            "expected_delegation",
            requirement,
            "select a requirement with a forwarding contract",
        ));
    };
    let analysis = analyze(graph, CheckMode::Validate);
    if !analysis.diagnostics.is_empty() {
        return Err(analysis.diagnostics);
    }
    let stubs: Vec<_> = analysis
        .pending_delegations
        .into_iter()
        .filter(|pending| pending.requirement == requirement)
        .collect();
    if !stubs.is_empty() {
        let default = match spec.default {
            Literal::Integer(value) => Node::I32 { value },
            Literal::Boolean(value) => Node::Bool { value },
        };
        let mut trial = graph.clone();
        for stub in &stubs {
            let Node::Function { params, .. } = &graph.nodes[&stub.wrapper] else {
                unreachable!("only a validated function may have a pending wrapper");
            };
            let mut args = forwarding_reads(&mut trial, params)?;
            args.push(insert_node(&mut trial, default.clone())?);
            trial.nodes.insert(
                stub.hole,
                Node::Call {
                    function: spec.function,
                    args,
                },
            );
        }
        validate(&trial)?;
        *graph = trial;
    }
    Ok(SynthesizedDelegations {
        requirement,
        implemented_wrappers: stubs.len(),
    })
}

pub(super) fn forwarding_reads(graph: &mut Graph, params: &[Id]) -> Outcome<Vec<Id>> {
    params
        .iter()
        .map(|&binding| insert_node(graph, Node::Read { binding }))
        .collect()
}
