use crate::{
    check::{CheckMode, analyze, validate},
    kernel::{Outcome, failure, insert_node},
    model::{Delegation, Graph, Id, Input, Literal, Node, ReturnValue},
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(crate) struct SynthesizedDelegations {
    requirement: Id,
    implemented_wrappers: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    inherited_examples: Option<usize>,
}

pub(crate) fn implement(
    graph: &mut Graph,
    requirement: Id,
    inherit_examples: bool,
) -> Outcome<SynthesizedDelegations> {
    let Some(Node::Requirement {
        delegation: Some(spec),
        targets,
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
    let mut inherited_examples = None;
    if !stubs.is_empty() || inherit_examples {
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
        if inherit_examples {
            let Delegation::Field { function, field } = *spec else {
                return Err(failure(
                    "unsupported_example_inheritance",
                    requirement,
                    "select a delegation that projects a field of a return record",
                ));
            };
            inherited_examples = Some(inherit_field_examples(
                graph, &mut trial, function, field, targets,
            )?);
        }
        validate(&trial)?;
        *graph = trial;
    }
    Ok(SynthesizedDelegations {
        requirement,
        implemented_wrappers: stubs.len(),
        inherited_examples,
    })
}

fn inherit_field_examples(
    base: &Graph,
    trial: &mut Graph,
    source: Id,
    field: Id,
    targets: &[Id],
) -> Outcome<usize> {
    let mut known = BTreeMap::<(Id, &[Input]), Vec<Literal>>::new();
    for node in base.nodes.values() {
        let Node::Requirement {
            retained: true,
            targets: example_targets,
            inputs,
            expected_result: Some(ReturnValue::Scalar(expected)),
            substitute: None,
            ..
        } = node
        else {
            continue;
        };
        if let [wrapper] = example_targets.as_slice()
            && targets.contains(wrapper)
        {
            known.entry((*wrapper, inputs)).or_default().push(*expected);
        }
    }
    let mut inherited = 0;
    for (&id, node) in &base.nodes {
        let Node::Requirement {
            retained: true,
            targets: example_targets,
            inputs,
            expected_result: Some(ReturnValue::Record { fields, .. }),
            substitute: None,
            ..
        } = node
        else {
            continue;
        };
        if example_targets.as_slice() != [source] {
            continue;
        }
        let Some(&expected) = fields.get(&field) else {
            continue;
        };
        for &wrapper in targets {
            let seen = known.entry((wrapper, inputs)).or_default();
            if seen.contains(&expected) {
                continue;
            }
            seen.push(expected);
            insert_node(
                trial,
                super::inherited_example(
                    wrapper,
                    format!("Check field {field} from retained example {id}"),
                    inputs.clone(),
                    expected.into(),
                ),
            )?;
            inherited += 1;
        }
    }
    Ok(inherited)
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
