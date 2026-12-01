use super::{MAX_APPROVED_EXAMPLES, snapshot_repair};
use crate::{
    check::validate,
    diagnostic::{Diagnostic, DistinguishingExample, DistinguishingInputs, Execution},
    kernel::{Outcome, failure, insert_node},
    model::{Graph, Id, Input, Node, ReturnValue},
    native::returns,
};
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct Resolution {
    pub(super) examples: Vec<Node>,
    pub(super) policies: BTreeSet<Id>,
}

pub(super) fn resolve(
    current: &Graph,
    reference: &Graph,
    diagnostics: crate::kernel::Failure,
    explicit: Option<&str>,
    policies: &BTreeMap<Id, (Id, &str)>,
) -> Outcome<Resolution> {
    if explicit.is_none() && policies.is_empty() {
        return Err(diagnostics);
    }
    let mut groups = BTreeMap::<Option<Id>, Vec<Diagnostic>>::new();
    for item in diagnostics {
        groups.entry(item.repair_group).or_default().push(item);
    }
    if groups.len() > MAX_APPROVED_EXAMPLES {
        return Err(groups.into_values().flatten().collect());
    }

    let mut result = Resolution {
        examples: Vec::new(),
        policies: BTreeSet::new(),
    };
    let mut unresolved = Vec::new();
    for group in groups.into_values() {
        let observed = group
            .iter()
            .find_map(|item| item.distinguishing_example.as_deref());
        let policy = explicit.map(|statement| (None, statement)).or_else(|| {
            let observation = observed.filter(|item| item.substitute.is_none())?;
            policies
                .get(&observation.function)
                .map(|&(id, statement)| (Some(id), statement))
        });
        if let Some((policy, statement)) = policy {
            match decide(current, reference, &group, statement) {
                Ok(example) => {
                    result.examples.push(example);
                    result.policies.extend(policy);
                }
                Err(details) => {
                    unresolved.extend(group);
                    unresolved.extend(details);
                }
            }
        } else {
            unresolved.extend(group);
        }
    }
    if unresolved.is_empty() {
        Ok(result)
    } else {
        Err(unresolved)
    }
}

pub(super) fn stored_policies(graph: &Graph) -> BTreeMap<Id, (Id, &str)> {
    let mut policies = BTreeMap::new();
    for (&id, node) in &graph.nodes {
        if let Node::Requirement {
            retained: true,
            preserve_reference: true,
            targets,
            statement,
            ..
        } = node
        {
            for &target in targets {
                policies.insert(target, (id, statement.as_str()));
            }
        }
    }
    policies
}

fn decide(
    current: &Graph,
    reference: &Graph,
    candidates: &[Diagnostic],
    statement: &str,
) -> Outcome<Node> {
    let [first, second] = candidates else {
        return Err(unavailable(
            None,
            "the reference policy needs two observed alternatives per choice",
        ));
    };
    let (Some(first), Some(second)) = (
        first.distinguishing_example.as_deref(),
        second.distinguishing_example.as_deref(),
    ) else {
        return Err(unavailable(first.node, "no distinguishing input was found"));
    };
    let function = first.function;
    if first.observed == second.observed
        || first.input_source != second.input_source
        || function != second.function
        || first.substitute != second.substitute
    {
        return Err(unavailable(
            function,
            "the candidate results are not from the same input and function",
        ));
    }
    let Some((inputs, past)) = inputs(current, reference, first) else {
        return Err(unavailable(
            function,
            "the distinguishing input is unavailable in the chosen snapshots",
        ));
    };
    let observed = match past {
        // The reference was already verified before this routine was called.
        Some(expected) => expected,
        None => observe(reference, first, &inputs, statement)?,
    };
    if observed != first.observed && observed != second.observed {
        return Err(unavailable(
            function,
            "neither candidate preserves the observed result of the reference",
        ));
    }
    Ok(Node::return_example(
        statement.into(),
        vec![function],
        inputs,
        observed,
        first.substitute,
        true,
    ))
}

fn observe(
    reference: &Graph,
    example: &DistinguishingExample,
    inputs: &[Input],
    statement: &str,
) -> Outcome<ReturnValue> {
    let function = example.function;
    let targets = [function];
    let validation = Node::return_example(
        statement.into(),
        targets.to_vec(),
        inputs.to_vec(),
        example.observed.clone(),
        example.substitute,
        true,
    );
    let mut proof = reference.clone();
    if insert_node(&mut proof, validation)
        .and_then(|_| validate(&proof))
        .is_err()
    {
        return Err(unavailable(
            function,
            "the historical function cannot accept the distinguishing example",
        ));
    }
    let case = (function, targets.as_slice(), inputs, &example.observed);
    let check = match returns::run_group(reference, example.substitute, &[case], None) {
        Ok(mut checks) => checks.pop(),
        Err(mut details) => {
            let mut reason = unavailable(function, "the historical function could not be observed");
            reason.append(&mut details);
            return Err(reason);
        }
    };
    let mut reason = Diagnostic::new(
        "reference_repair_unavailable",
        function,
        "the historical function did not return a comparable result",
    );
    if let Some(check) = check {
        let result = check.result;
        if matches!(result.execution, Execution::Exited { code: 0 })
            && let Some(actual) = result.actual
        {
            return Ok(actual);
        }
        reason.function_result = Some(result);
    }
    Err(vec![reason])
}

fn inputs(
    current: &Graph,
    reference: &Graph,
    example: &DistinguishingExample,
) -> Option<(Vec<Input>, Option<ReturnValue>)> {
    match &example.input_source {
        DistinguishingInputs::Inline { inputs } => Some((inputs.clone(), None)),
        DistinguishingInputs::Reference {
            reference_requirement,
            reference_expected,
            ..
        } => {
            let Node::Requirement {
                inputs,
                targets,
                expected_result: Some(expected),
                substitute,
                ..
            } = reference.nodes.get(reference_requirement)?
            else {
                return None;
            };
            (targets.as_slice() == [example.function]
                && *expected == *reference_expected
                && *substitute == example.substitute)
                .then(|| (inputs.clone(), Some(expected.clone())))
        }
        DistinguishingInputs::Derived {
            revision,
            from_requirement,
            changes,
        } => {
            let Node::Requirement {
                inputs,
                targets,
                substitute,
                retained: true,
                ..
            } = current.nodes.get(from_requirement)?
            else {
                return None;
            };
            if *revision != current.revision
                || targets.as_slice() != [example.function]
                || *substitute != example.substitute
            {
                return None;
            }
            let mut inputs = inputs.clone();
            snapshot_repair::replace_example_arguments(&mut inputs, changes.as_slice())?;
            Some((inputs, None))
        }
    }
}

fn unavailable(node: impl Into<Option<Id>>, message: &str) -> crate::kernel::Failure {
    failure("reference_repair_unavailable", node, message)
}
