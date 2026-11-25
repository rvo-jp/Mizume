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
            if let Delegation::Dispatch {
                flag,
                when_false,
                when_true,
            } = *spec
            {
                super::dispatch::install(&mut trial, stub.wrapper, flag, [when_false, when_true])?;
                continue;
            }
            let Node::Function { params, .. } = &graph.nodes[&stub.wrapper] else {
                unreachable!("only a validated function may have a pending wrapper");
            };
            let projection = forwarding_result(&mut trial, params, spec)?;
            trial.nodes.insert(stub.hole, projection);
        }
        validate(&trial)?;
        *graph = trial;
    }
    Ok(SynthesizedDelegations {
        requirement,
        implemented_wrappers: stubs.len(),
    })
}

pub(super) fn forwarding_result(
    graph: &mut Graph,
    params: &[Id],
    spec: &Delegation,
) -> Outcome<Node> {
    let mut args = forwarding_reads(graph, params)?;
    Ok(match *spec {
        Delegation::Default { function, .. } | Delegation::Bound { function, .. } => {
            let (index, value) = spec
                .fixed_argument(args.len())
                .expect("validated pending forwarding argument");
            args.insert(index, insert_node(graph, value.node())?);
            Node::Call { function, args }
        }
        Delegation::Projection { function, project } => {
            let result = insert_node(graph, Node::Call { function, args })?;
            Node::Call {
                function: project,
                args: vec![result],
            }
        }
        Delegation::Field { function, field } => {
            let value = insert_node(graph, Node::Call { function, args })?;
            Node::RecordGet { value, field }
        }
        Delegation::Dispatch { .. } => unreachable!("dispatch installs a complete function body"),
    })
}

pub(super) fn forwarding_reads(graph: &mut Graph, params: &[Id]) -> Outcome<Vec<Id>> {
    params
        .iter()
        .map(|&binding| insert_node(graph, Node::Read { binding }))
        .collect()
}

pub(super) fn retain(
    graph: &mut Graph,
    wrapper: Id,
    statement: String,
    spec: Delegation,
) -> Outcome<Id> {
    insert_node(
        graph,
        Node::Requirement {
            statement,
            targets: vec![wrapper],
            retained: true,
            preserve_reference: false,
            delegation: Some(spec),
            allowed_file_effects: None,
            file_read_limits: None,
            expected_result: None,
            substitute: None,
            exit_code: None,
            inputs: Vec::new(),
            files: None,
        },
    )
}
