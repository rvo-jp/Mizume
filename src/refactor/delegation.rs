use crate::{
    check::{CheckMode, analyze, validate},
    kernel::{Outcome, failure, insert_node},
    model::{Delegation, Graph, Id, Node},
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
        let mut trial = graph.clone();
        for stub in &stubs {
            let Node::Function { params, .. } = &graph.nodes[&stub.wrapper] else {
                unreachable!("only a validated function may have a pending wrapper");
            };
            let mut args = forwarding_reads(&mut trial, params)?;
            let call = match *spec {
                Delegation::Default { function, default } => {
                    args.push(insert_node(&mut trial, default.node())?);
                    Node::Call { function, args }
                }
                Delegation::Projection { function, project } => {
                    let result = insert_node(&mut trial, Node::Call { function, args })?;
                    Node::Call {
                        function: project,
                        args: vec![result],
                    }
                }
            };
            trial.nodes.insert(stub.hole, call);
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
