//! Construct a result whose unique value is given by a retained equation.
use crate::{
    check::validate,
    kernel::{Outcome, failure, insert_node},
    model::{
        ApprovedPostcondition, FieldValue, Graph, Id, Node, Operator, PredicateArgument,
        PredicateObservation, predicate_arguments,
    },
    native::equivalence::supports_scalar_comparison,
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub(crate) struct Completion {
    requirement: Id,
    calculation: Id,
    #[serde(flatten)]
    scope: CompletedScope,
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum CompletedScope {
    Function {
        function: Id,
    },
    Module {
        module: Id,
        completed_functions: usize,
    },
}

pub(crate) fn complete(graph: &mut Graph, requirement: Id) -> Outcome<Completion> {
    validate(graph)?;
    let approval = graph
        .nodes
        .get(&requirement)
        .ok_or_else(|| unsupported(requirement))?;
    let Node::Requirement {
        retained: true,
        targets,
        postcondition: Some(condition),
        ..
    } = approval
    else {
        return Err(unsupported(requirement));
    };
    let (
        ApprovedPostcondition::Pinned {
            pinned_predicate,
            observes,
        },
        [scope],
    ) = (condition.as_ref(), targets.as_slice())
    else {
        return Err(unsupported(requirement));
    };
    let scope = *scope;
    let predicate = pinned_predicate.function;
    let Node::Function {
        params,
        body,
        result,
        ..
    } = &graph.nodes[&predicate]
    else {
        return Err(unsupported(requirement));
    };
    let Node::Binary {
        op: Operator::Equal | Operator::SizeEqual,
        left,
        right,
    } = &graph.nodes[result]
    else {
        return Err(unsupported(requirement));
    };
    if !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty())
        || !supports_scalar_comparison(graph, predicate)
    {
        return Err(unsupported(requirement));
    }
    let equation = Equation {
        requirement,
        params,
        operands: [*left, *right],
        observes,
    };
    let mut unfinished = approval
        .requirement_targets(graph)
        .expect("requirement node")
        .iter()
        .copied()
        .filter(|function| {
            matches!(&graph.nodes[function], Node::Function { result, .. }
            if matches!(&graph.nodes[result], Node::Hole { .. }))
        });
    let first = unfinished.next().ok_or_else(|| {
        failure(
            "pinned_result_target_not_empty",
            scope,
            "select a scope with a public function containing a result Hole",
        )
    })?;
    let mut trial = graph.clone();
    let (calculation, field) = equation.install(graph, &mut trial, first)?;
    let mut completed_functions = 1;
    for function in unfinished {
        equation.install(graph, &mut trial, function)?;
        completed_functions += 1;
    }
    let scope = if matches!(&graph.nodes[&scope], Node::Module { .. }) {
        CompletedScope::Module {
            module: scope,
            completed_functions,
        }
    } else {
        CompletedScope::Function { function: first }
    };
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement,
        calculation,
        scope,
        field,
    })
}

fn unsupported(requirement: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_not_determined",
        requirement,
        "select a pinned result equality to a pure calculation called with observed inputs",
    )
}

struct Equation<'a> {
    requirement: Id,
    params: &'a [Id],
    operands: [Id; 2],
    observes: &'a [PredicateObservation],
}

impl Equation<'_> {
    fn install(&self, graph: &Graph, trial: &mut Graph, function: Id) -> Outcome<(Id, Option<Id>)> {
        let unsupported = || unsupported(self.requirement);
        let Node::Function {
            params,
            result: hole,
            returns,
            ..
        } = &graph.nodes[&function]
        else {
            unreachable!("a checked obligation selects public functions");
        };
        let bindings =
            predicate_arguments(graph, function, self.observes).ok_or_else(unsupported)?;
        let read = |id| -> Option<PredicateArgument> {
            let Node::Read { binding } = graph.nodes.get(&id)? else {
                return None;
            };
            bindings
                .get(self.params.iter().position(|id| id == binding)?)
                .copied()
        };
        let output = |id| read(id).filter(|binding| binding.parameter.is_none());
        let [left, right] = self.operands;
        let (observed, expression) = match (output(left), output(right)) {
            (Some(result), None) => (result, right),
            (None, Some(result)) => (result, left),
            _ => return Err(unsupported()),
        };
        let Node::Call {
            function: calculation,
            args,
        } = &graph.nodes[&expression]
        else {
            return Err(unsupported());
        };
        let mut call = graph.nodes[&expression].clone();
        let mut mapped = BTreeMap::new();
        for argument in args.values() {
            let binding = read(argument).ok_or_else(unsupported)?;
            let parameter = params[binding.parameter.ok_or_else(unsupported)?];
            let read = insert_node(trial, Node::Read { binding: parameter })?;
            let value = match binding.field {
                Some(field) => insert_node(trial, Node::RecordGet { value: read, field })?,
                None => read,
            };
            mapped.insert(argument, value);
        }
        call.map_ids(|id| mapped.get(&id).copied().unwrap_or(id));
        let result = if let Some(field) = observed.field {
            let record = returns.record_id().expect("checked record projection");
            let from = frame_input(graph, function, field)?;
            let base = insert_node(trial, Node::Read { binding: from })?;
            let value = insert_node(trial, call)?;
            Node::RecordUpdate {
                record,
                base,
                fields: vec![FieldValue { field, value }],
            }
        } else {
            call
        };
        trial.nodes.insert(*hole, result);
        Ok((*calculation, observed.field))
    }
}

fn frame_input(graph: &Graph, function: Id, field: Id) -> Outcome<Id> {
    let mut bases = graph.incoming().to(function).iter().filter_map(|edge| {
        let Node::Requirement {
            targets,
            retained: true,
            postcondition: Some(condition),
            ..
        } = &graph.nodes[&edge.source]
        else {
            return None;
        };
        let ApprovedPostcondition::KeepsFields { keeps_fields } = condition.as_ref() else {
            return None;
        };
        (targets.as_slice() == [function] && keeps_fields.except.as_slice() == [field])
            .then_some(keeps_fields.from)
    });
    if let Some(first) = bases.next()
        && bases.all(|base| base == first)
    {
        return Ok(first);
    }
    Err(failure(
        "pinned_result_frame_needed",
        function,
        "retain one unambiguous input record as the source for all other result fields",
    ))
}
