//! Carry an existing scalar parameter through calls to a selected operation.
use crate::{
    check::{
        parameter_flow::{CallIndex, parameters},
        validate,
    },
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Literal, Node, ParameterFlow, ParameterSource},
};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Propagation {
    sources: Vec<ParameterSource>,
    target: Id,
    target_parameter: Id,
    name: String,
    previous: Literal,
    retain_parameter_flow: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct Propagated {
    target: Id,
    target_parameter: Id,
    sources: usize,
    added_parameters: usize,
    forwarded_calls: usize,
    fallback_calls: usize,
    target_calls: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
}

impl Propagation {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<Propagated> {
        validate(graph)?;
        let ty = self.previous.ty();
        let name = self.name.trim();
        if name.is_empty() {
            return Err(failure(
                "invalid_parameter_propagation",
                self.target,
                "provide a name for the forwarded parameter",
            ));
        }
        let flow = ParameterFlow {
            sources: self.sources,
            target_parameter: self.target_parameter,
            previous: self.previous,
        };
        let sources = flow.sources.len();
        let index = CallIndex::new(graph);
        let scope = index.scope(graph, self.target, &flow)?;
        let mut context = scope.sources;
        let intermediate: Vec<_> = scope
            .affected
            .iter()
            .copied()
            .filter(|function| !context.contains_key(function))
            .collect();

        for &function in &intermediate {
            if index.is_public(function) {
                return Err(failure(
                    "parameter_crosses_public_boundary",
                    function,
                    "choose the context at this public boundary before changing its signature",
                ));
            }
            if parameters(graph, function)?.iter().any(|parameter| {
                matches!(&graph.nodes[parameter], Node::Parameter { name: current, .. } if current == name)
            }) {
                return Err(failure(
                    "duplicate_parameter_name",
                    function,
                    "choose a distinct name for the forwarded parameter",
                ));
            }
        }

        let mut target_arguments = Vec::new();
        for (call, caller) in index.incoming(self.target) {
            if !scope.affected.contains(&caller) {
                continue;
            }
            let Node::Call { args, .. } = &graph.nodes[&call] else {
                unreachable!("indexed calls are direct calls");
            };
            let argument = args[scope.target_slot];
            if Literal::from_node(&graph.nodes[&argument]) != Some(self.previous) {
                return Err(failure(
                    "parameter_previous_value_mismatch",
                    argument,
                    format!(
                        "call {call} needs the declared previous literal at the target argument"
                    ),
                ));
            }
            target_arguments.push((argument, caller));
        }

        let mut candidate = graph.clone();
        for &function in &intermediate {
            let parameter = insert_node(
                &mut candidate,
                Node::Parameter {
                    name: name.into(),
                    ty,
                },
            )?;
            let Node::Function { params, .. } = candidate.nodes.get_mut(&function).unwrap() else {
                unreachable!("intermediate functions were validated");
            };
            params.push(parameter);
            context.insert(function, parameter);
        }

        let mut forwarded = 0;
        let mut fallbacks = 0;
        for &function in &intermediate {
            for (call, caller) in index.incoming(function) {
                let value = if let Some(&binding) = context.get(&caller) {
                    forwarded += 1;
                    Node::Read { binding }
                } else {
                    fallbacks += 1;
                    self.previous.node()
                };
                let argument = insert_node(&mut candidate, value)?;
                let Node::Call { args, .. } = candidate.nodes.get_mut(&call).unwrap() else {
                    unreachable!("indexed calls are direct calls");
                };
                args.push(argument);
            }
        }
        for &(argument, caller) in &target_arguments {
            candidate.nodes.insert(
                argument,
                Node::Read {
                    binding: context[&caller],
                },
            );
        }

        let requirement = self
            .retain_parameter_flow
            .map(|statement| {
                insert_node(
                    &mut candidate,
                    Node::Requirement {
                        retained: true,
                        preserve_reference: false,
                        preserve_result_from: None,
                        postcondition: None,
                        delegation: None,
                        allowed_file_effects: None,
                        file_read_limits: None,
                        forbid_calls: None,
                        parameter_flow: Some(flow),
                        statement,
                        targets: vec![self.target],
                        expected_result: None,
                        substitute: None,
                        exit_code: None,
                        inputs: Vec::new(),
                        files: None,
                    },
                )
            })
            .transpose()?;
        validate(&candidate)?;
        *graph = candidate;
        Ok(Propagated {
            target: self.target,
            target_parameter: self.target_parameter,
            sources,
            added_parameters: intermediate.len(),
            forwarded_calls: forwarded,
            fallback_calls: fallbacks,
            target_calls: target_arguments.len(),
            requirement,
        })
    }
}
