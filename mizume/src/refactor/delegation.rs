use crate::{
    check::{CheckedGraph, delegation_wrapper, forwarding, validate},
    kernel::{Outcome, failure, insert_node},
    model::{Delegation, FileReportOutput, Graph, Id, Node, ReturnValue},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(crate) struct SynthesizedDelegations {
    requirement: Id,
    implemented_wrappers: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    inherited_examples: Option<usize>,
}

pub(crate) fn implement(
    graph: &mut Graph,
    committed: &Graph,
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
    let refreshed = reopen_stale_file_projections(committed, graph, requirement, targets, spec);
    let source = refreshed.as_ref().unwrap_or(graph);
    let checked = CheckedGraph::new(source)?;
    let stubs: Vec<_> = checked
        .analysis()
        .pending_delegations
        .iter()
        .filter(|pending| pending.requirement == requirement)
        .collect();
    let mut inherited_examples = None;
    let implemented_wrappers = stubs.len();
    if implemented_wrappers != 0 || inherit_examples {
        let mut trial = source.clone();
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
            if let Delegation::FileProjection {
                function,
                max_buffer_bytes,
                output: Some(output),
            } = spec
            {
                super::file_fold::install_report_output(
                    &mut trial,
                    stub.wrapper,
                    *function,
                    *max_buffer_bytes,
                    output,
                )?;
                continue;
            }
            let Node::Function { params, .. } = &source.nodes[&stub.wrapper] else {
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
                source, &mut trial, function, field, targets,
            )?);
        }
        validate(&trial)?;
        *graph = trial;
    }
    Ok(SynthesizedDelegations {
        requirement,
        implemented_wrappers,
        inherited_examples,
    })
}

// Regenerate only a committed wrapper that the caller has left untouched.
fn reopen_stale_file_projections(
    committed: &Graph,
    draft: &Graph,
    requirement: Id,
    targets: &[Id],
    spec: &Delegation,
) -> Option<Graph> {
    let wrappers: Vec<_> = approved_file_wrappers(
        committed,
        draft,
        requirement,
        targets,
        spec,
        same_file_report_except_columns,
    )
    .into_iter()
    .filter(|&wrapper| !forwarding::satisfies(draft, wrapper, spec))
    .collect();
    if wrappers.is_empty() {
        return None;
    }
    let mut trial = draft.clone();
    for wrapper in wrappers {
        super::clear_function_body(&mut trial, wrapper);
    }
    Some(trial)
}

// An explicit construction edit may revise the columns of the same report.
fn same_file_report_except_columns(prior: &Delegation, next: &Delegation) -> bool {
    match (prior, next) {
        (
            Delegation::FileProjection {
                function: source,
                max_buffer_bytes: buffer,
                output: Some(FileReportOutput { accept, fields: _ }),
            },
            Delegation::FileProjection {
                function: next_source,
                max_buffer_bytes: next_buffer,
                output:
                    Some(FileReportOutput {
                        accept: next_accept,
                        fields: _,
                    }),
            },
        ) => source == next_source && buffer == next_buffer && accept == next_accept,
        _ => prior == next,
    }
}

/// Only unchanged, previously checked file wrappers may follow an authored edit.
fn approved_file_wrappers(
    committed: &Graph,
    draft: &Graph,
    requirement: Id,
    targets: &[Id],
    spec: &Delegation,
    compatible: fn(&Delegation, &Delegation) -> bool,
) -> BTreeSet<Id> {
    if !matches!(spec, Delegation::FileProjection { .. })
        || !matches!(
            draft.nodes.get(&requirement),
            Some(Node::Requirement { retained: true, .. })
        )
    {
        return BTreeSet::new();
    }
    let Some(Node::Requirement {
        targets: prior_targets,
        delegation: Some(prior),
        retained: true,
        ..
    }) = committed.nodes.get(&requirement)
    else {
        return BTreeSet::new();
    };
    if prior_targets != targets || !compatible(prior, spec) {
        return BTreeSet::new();
    }
    targets
        .iter()
        .filter_map(|&target| {
            let wrapper = delegation_wrapper(committed, target);
            (delegation_wrapper(draft, target) == wrapper).then_some(wrapper)
        })
        .filter(|&wrapper| {
            forwarding::satisfies(committed, wrapper, prior)
                && unchanged_owned_nodes(committed, draft, wrapper)
        })
        .collect()
}

pub(super) fn file_update_dependents(
    committed: &Graph,
    draft: &Graph,
    source_call: Id,
    impacted: &BTreeSet<Id>,
) -> BTreeMap<Id, Id> {
    let mut dependents = BTreeMap::new();
    for &requirement in impacted {
        let node = &draft.nodes[&requirement];
        let Node::Requirement {
            targets,
            retained: true,
            delegation: Some(spec),
            ..
        } = node
        else {
            continue;
        };
        for wrapper in
            approved_file_wrappers(committed, draft, requirement, targets, spec, PartialEq::eq)
        {
            if let Some(calls) = forwarding::file_projection_calls(draft, wrapper, spec)
                && calls.view_update == source_call
            {
                dependents.insert(wrapper, calls.file_update);
            }
        }
    }
    dependents
}

fn unchanged_owned_nodes(committed: &Graph, draft: &Graph, root: Id) -> bool {
    let mut owned = vec![root];
    // Following only validated containment deliberately ignores changed shared definitions.
    while let Some(id) = owned.pop() {
        let node = &committed.nodes[&id];
        if draft.nodes.get(&id) != Some(node) {
            return false;
        }
        node.children(|child, _| owned.push(child));
    }
    true
}

fn inherit_field_examples(
    base: &Graph,
    trial: &mut Graph,
    source: Id,
    field: Id,
    targets: &[Id],
) -> Outcome<usize> {
    super::copy_retained_examples(base, trial, targets, |example| {
        if example.target != source {
            return Ok(None);
        }
        let ReturnValue::Record { fields, .. } = example.expected else {
            return Ok(None);
        };
        Ok(fields.get(&field).map(|expected| {
            (
                format!("Check field {field} from retained example {}", example.id),
                example.inputs.to_vec(),
                expected.clone(),
            )
        }))
    })
}

pub(super) fn forwarding_result(
    graph: &mut Graph,
    params: &[Id],
    spec: &Delegation,
) -> Outcome<Node> {
    if let Delegation::BytePipeline { function, views } = spec {
        return byte_pipeline_result(graph, params, *function, views);
    }
    let args = forwarding_reads(graph, params)?;
    forward_arguments(graph, args, spec)
}

pub(super) fn forward_arguments(
    graph: &mut Graph,
    mut args: Vec<Id>,
    spec: &Delegation,
) -> Outcome<Node> {
    Ok(match *spec {
        Delegation::Default { function, .. } | Delegation::Bound { function, .. } => {
            let (index, value) = spec
                .fixed_argument(args.len())
                .expect("validated pending forwarding argument");
            args.insert(index, insert_node(graph, value.node())?);
            Node::call(function, args)
        }
        Delegation::Projection { function, project } => {
            let result = insert_node(graph, Node::call(function, args))?;
            Node::call(project, vec![result])
        }
        Delegation::Field { function, field } => {
            let value = insert_node(graph, Node::call(function, args))?;
            Node::RecordGet { value, field }
        }
        Delegation::Packed { function, ref pack } => {
            super::parameter_pack::pack_arguments(graph, pack, &mut args)?;
            Node::call(function, args)
        }
        Delegation::BytePipeline { .. } => {
            unreachable!("byte pipelines use only selected arguments")
        }
        Delegation::FileProjection {
            function,
            max_buffer_bytes,
            output: None,
        } => {
            let [path] = args.as_slice() else {
                return Err(failure(
                    "invalid_file_report",
                    function,
                    "a file report takes one path",
                ));
            };
            super::file_fold::stream_report(graph, *path, function, max_buffer_bytes)?
        }
        Delegation::FileProjection {
            function,
            output: Some(_),
            ..
        } => {
            return Err(failure(
                "file_report_needs_entry",
                function,
                "keep this file report's named entry",
            ));
        }
        Delegation::Dispatch { .. } => unreachable!("dispatch installs a complete function body"),
    })
}

fn byte_pipeline_result(
    graph: &mut Graph,
    params: &[Id],
    function: Id,
    views: &[usize],
) -> Outcome<Node> {
    let mut result = Node::Read { binding: params[0] };
    for &view in views {
        let seed = insert_node(graph, result)?;
        let bytes = insert_node(
            graph,
            Node::Read {
                binding: params[view + 1],
            },
        )?;
        result = Node::call(function, vec![seed, bytes]);
    }
    Ok(result)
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
            preserve_result_from: None,
            postcondition: None,
            delegation: Some(spec),
            allowed_file_effects: None,
            file_read_limits: None,
            publish_output_on_success: None,
            forbid_calls: None,
            parameter_flow: None,
            expected_result: None,
            substitute: None,
            exit_code: None,
            inputs: Vec::new(),
            files: None,
            streams: None,
            argv: None,
            arguments: None,
        },
    )
}
