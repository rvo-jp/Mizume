use super::{PredicateObservation, direct_result, predicate_arguments};
use crate::model::{CallArguments, Graph, Id, Node, Operator};
use std::collections::BTreeMap;

/// The predicate compares one result observation with a call that receives
/// only input observations. All expressions in these slots are formal reads.
pub(crate) struct ResultEquation<'a> {
    pub(crate) calculation: Id,
    arguments: &'a CallArguments,
    result_slot: usize,
    input_slots: Vec<usize>,
}

impl<'a> ResultEquation<'a> {
    pub(crate) fn read(graph: &'a Graph, predicate: Id) -> Option<Self> {
        let Node::Function {
            params,
            body,
            result,
            ..
        } = graph.nodes.get(&predicate)?
        else {
            return None;
        };
        if !matches!(graph.nodes.get(body), Some(Node::Block { statements }) if statements.is_empty())
        {
            return None;
        }
        let Node::Binary {
            op: Operator::Equal | Operator::I64Equal | Operator::SizeEqual,
            left,
            right,
        } = graph.nodes.get(result)?
        else {
            return None;
        };
        let slot = |value| {
            let Node::Read { binding } = graph.nodes.get(&value)? else {
                return None;
            };
            params.iter().position(|id| id == binding)
        };
        let (result_slot, expression) = match (slot(*left), slot(*right)) {
            (Some(slot), None) => (slot, *right),
            (None, Some(slot)) => (slot, *left),
            _ => return None,
        };
        let Node::Call { function, args } = graph.nodes.get(&expression)? else {
            return None;
        };
        let input_slots: Vec<_> = args.values().map(slot).collect::<Option<_>>()?;
        (!input_slots.contains(&result_slot)).then_some(Self {
            calculation: *function,
            arguments: args,
            result_slot,
            input_slots,
        })
    }

    pub(crate) fn bind(
        &self,
        graph: &Graph,
        target: Id,
        observes: &[PredicateObservation],
    ) -> Option<BoundEquation<'a>> {
        let Node::Function { params, .. } = graph.nodes.get(&target)? else {
            return None;
        };
        let selected = predicate_arguments(graph, target, observes)?;
        let result = selected.get(self.result_slot)?;
        if result.parameter.is_some() {
            return None;
        }
        let inputs = self
            .arguments
            .values()
            .zip(&self.input_slots)
            .map(|(expression, &slot)| {
                let input = selected.get(slot)?;
                let parameter = params[input.parameter?];
                Some((
                    expression,
                    EquationInput {
                        parameter,
                        field: input.field,
                    },
                ))
            })
            .collect::<Option<_>>()?;
        Some(BoundEquation {
            calculation: self.calculation,
            arguments: self.arguments,
            inputs,
            field: result.field,
        })
    }
}

pub(crate) struct BoundEquation<'a> {
    calculation: Id,
    arguments: &'a CallArguments,
    inputs: BTreeMap<Id, EquationInput>,
    pub(crate) field: Option<Id>,
}

pub(crate) struct EquationInput {
    pub(crate) parameter: Id,
    pub(crate) field: Option<Id>,
}

impl BoundEquation<'_> {
    pub(crate) fn build_call<E>(
        &self,
        mut expression: impl FnMut(&EquationInput) -> Result<Id, E>,
    ) -> Result<Node, E> {
        let args = self
            .arguments
            .try_map_values(|id| expression(&self.inputs[&id]))?;
        Ok(Node::Call {
            function: self.calculation,
            args,
        })
    }

    pub(crate) fn input_node_count(&self) -> usize {
        self.inputs
            .values()
            .map(|input| 1 + usize::from(input.field.is_some()))
            .sum()
    }

    /// Check that the selected result has the same calculation and argument bindings.
    pub(crate) fn matches_return(&self, graph: &Graph, target: Id) -> bool {
        let Some(result) = direct_result(graph, target) else {
            return false;
        };
        let call = match (result, self.field) {
            (Node::RecordUpdate { fields, .. }, Some(field)) => fields
                .iter()
                .find(|value| value.field == field)
                .and_then(|value| graph.nodes.get(&value.value)),
            (_, None) => Some(result),
            _ => None,
        };
        let Some(Node::Call { function, args }) = call else {
            return false;
        };
        if *function != self.calculation {
            return false;
        }
        let Some(Node::Function { params, .. }) = graph.nodes.get(function) else {
            return false;
        };
        let (Some(expected), Some(actual)) =
            (self.arguments.invocation(params), args.invocation(params))
        else {
            return false;
        };
        expected.arguments.len() == actual.arguments.len()
            && expected.arguments.iter().zip(actual.arguments.iter()).all(|(before, &after)| {
                let input = &self.inputs[before];
                let expression = match input.field {
                    Some(field) => match graph.nodes.get(&after) {
                        Some(Node::RecordGet { value, field: observed }) if *observed == field => *value,
                        _ => return false,
                    },
                    None => after,
                };
                matches!(graph.nodes.get(&expression), Some(Node::Read { binding }) if *binding == input.parameter)
            })
    }
}
