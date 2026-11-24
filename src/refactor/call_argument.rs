//! Change one policy literal at the direct call sites of a selected caller.
use super::{IdOrName, unique_named, validate};
use crate::{
    kernel::{Outcome, failure},
    model::{Graph, Id, Literal, Node},
};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CallArgumentChange {
    caller: IdOrName,
    callee: IdOrName,
    parameter: IdOrName,
    from: Literal,
    to: Literal,
}

#[derive(Serialize)]
pub(crate) struct CallArgumentReceipt {
    caller: Id,
    callee: Id,
    parameter: Id,
    updated_calls: usize,
}

fn function(graph: &Graph, selector: &IdOrName) -> Outcome<Id> {
    match selector {
        IdOrName::Id(id) if matches!(graph.nodes.get(id), Some(Node::Function { .. })) => Ok(*id),
        IdOrName::Id(id) => Err(failure("expected_function", *id, "select a function")),
        IdOrName::Name(name) => unique_named(
            graph.nodes.iter().filter_map(|(&id, node)| {
                matches!(node, Node::Function {name: n, ..} if n == name).then_some(id)
            }),
            "function",
            name,
            None,
        ),
    }
}

fn literal_node(literal: Literal) -> Node {
    match literal {
        Literal::Integer(value) => Node::I32 { value },
        Literal::Boolean(value) => Node::Bool { value },
    }
}

impl CallArgumentChange {
    pub(crate) fn apply(self, graph: &mut Graph) -> Outcome<CallArgumentReceipt> {
        validate(graph)?;
        let caller = function(graph, &self.caller)?;
        let callee = function(graph, &self.callee)?;
        let Node::Function { params, .. } = &graph.nodes[&callee] else {
            unreachable!()
        };
        let parameter = match self.parameter {
            IdOrName::Id(id) => id,
            IdOrName::Name(name) => unique_named(
                params.iter().copied().filter(
                    |id| matches!(&graph.nodes[id], Node::Parameter {name: n, ..} if *n == name),
                ),
                "parameter",
                &name,
                Some(callee),
            )?,
        };
        let Some(index) = params.iter().position(|&id| id == parameter) else {
            return Err(failure(
                "missing_argument",
                callee,
                "select a parameter of the callee",
            ));
        };
        let Node::Parameter { ty, .. } = graph.nodes[&parameter] else {
            unreachable!()
        };
        if self.from.ty() != ty || self.to.ty() != ty {
            return Err(failure(
                "policy_type_mismatch",
                parameter,
                "both literals must match the selected parameter type",
            ));
        }
        if self.from == self.to {
            return Err(failure(
                "unchanged_argument",
                parameter,
                "choose a different new literal",
            ));
        }
        let mut sites = Vec::new();
        let mut pending = vec![caller];
        while let Some(id) = pending.pop() {
            let node = &graph.nodes[&id];
            if let Node::Call { function, args } = node
                && *function == callee
            {
                let argument = args[index];
                match self.from.matches(&graph.nodes[&argument]) {
                    Some(true) => sites.push(argument),
                    Some(false) => {
                        return Err(failure(
                            "call_literal_mismatch",
                            argument,
                            "the selected caller already passes a different value",
                        ));
                    }
                    None => {
                        return Err(failure(
                            "call_literal_unknown",
                            argument,
                            "the selected caller passes a computed argument",
                        ));
                    }
                }
            }
            node.children(|child, _| pending.push(child));
        }
        if sites.is_empty() {
            return Err(failure(
                "missing_caller",
                caller,
                "no direct calls to the selected callee in this function",
            ));
        }
        // Structural validation guarantees each argument expression has exactly one owner.
        for id in &sites {
            graph.nodes.insert(*id, literal_node(self.to));
        }
        if let Err(errors) = validate(graph) {
            for id in &sites {
                graph.nodes.insert(*id, literal_node(self.from));
            }
            return Err(errors);
        }
        Ok(CallArgumentReceipt {
            caller,
            callee,
            parameter,
            updated_calls: sites.len(),
        })
    }
}
