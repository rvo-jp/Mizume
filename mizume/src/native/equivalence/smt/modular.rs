//! Replace total pure calls with consistent values subject to any verified contracts.
use super::super::{is_public_function, solver};
use super::{
    Body, Boundary, Lower, Lowered, Signature, ValueShape, arguments, bit_term, input_term, invoke,
    pack, preamble,
};
use crate::model::{Graph, Id, Node, Type};
use std::fmt::Write;

const MAX_QUERY_BYTES: usize = 512 * 1024;
pub(super) const MAX_CALLS: usize = 16;

#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct AbstractCall {
    pub(super) function: Id,
    pub(super) args: Vec<String>,
    pub(super) result: String,
    pub(super) sort: String,
}

struct Contract<'a, 'b> {
    boundary: &'b Boundary,
    rule: Lower<'a>,
    predicate: Id,
}

impl<'a, 'b> Contract<'a, 'b> {
    fn load(
        boundary: &'b Boundary,
        (approved, predicate): (&'a Graph, Id),
        phase: &'a str,
    ) -> Option<Self> {
        let declared = Boundary::for_function(approved, predicate).ok()?;
        if !is_public_function(approved, predicate)
            || declared.returns != ValueShape::Scalar(Type::Bool)
            || declared.params.split_last() != Some((&boundary.returns, &boundary.params))
            || !boundary.choices.is_empty()
        {
            return None;
        }
        let mut rule = Lower::new(approved, phase);
        rule.function(predicate, 0).ok()?;
        Some(Self {
            boundary,
            rule,
            predicate,
        })
    }

    fn apply(
        &self,
        implementation: &mut Lower<'_>,
        args: &[String],
        result: &str,
    ) -> Lowered<String> {
        let args = self
            .boundary
            .params
            .iter()
            .zip(args.iter().map(String::as_str))
            .chain([(&self.boundary.returns, result)])
            .map(|(shape, term)| {
                implementation.type_sort(shape.ty())?;
                Ok(repack(implementation, &self.rule, shape, term))
            })
            .collect::<Lowered<Vec<_>>>()?;
        Ok(invoke(&self.rule.symbol(self.predicate), &args))
    }
}

/// A record has a different packed representation in each historical revision.
fn repack(from: &Lower<'_>, to: &Lower<'_>, shape: &ValueShape, term: &str) -> String {
    let ValueShape::Record { id, fields } = shape else {
        return term.to_owned();
    };
    let source_order = from.graph.record_fields(*id).expect("aligned record");
    let order = to.graph.record_fields(*id).expect("aligned record");
    if source_order == order
        && fields
            .values()
            .all(|shape| matches!(shape, ValueShape::Scalar(_)))
    {
        return term.to_owned();
    }
    pack(
        order
            .iter()
            .map(|field| {
                let layout = from.packed_fields[field];
                let value = repack(from, to, &fields[field], &layout.extract(term));
                bit_term(layout.ty, value)
            })
            .collect(),
    )
}

/// Local computation with free results for calls, tied to one validated candidate.
#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub(crate) struct AbstractCaller {
    signature: Signature,
    callees: Vec<Id>,
    values: Body,
    result: String,
}

impl AbstractCaller {
    pub(crate) fn prepare(candidate: &Graph, target: Id) -> Option<Self> {
        if !is_public_function(candidate, target) {
            return None;
        }
        let signature = Signature::read(candidate, target).ok()?;
        let Node::Function {
            params,
            body,
            result,
            ..
        } = candidate.nodes.get(&target)?
        else {
            return None;
        };
        let mut implementation = Lower::new(candidate, "candidate");
        let mut values = Body {
            calls: Some(Vec::new()),
            ..Body::default()
        };
        for &ty in &signature.params {
            implementation.type_sort(ty).ok()?;
        }
        let mut env = params
            .iter()
            .copied()
            .zip(packed_arguments(params.len()))
            .collect();
        implementation.block(*body, &mut env, &mut values, 1).ok()?;
        let result = implementation
            .expression(*result, &env, &mut values, 1)
            .ok()?;

        let mut callees = Vec::new();
        for call in values.calls.as_ref()? {
            if !callees.contains(&call.function) {
                callees.push(call.function);
            }
        }
        (!callees.is_empty()).then_some(Self {
            signature,
            callees,
            values,
            result,
        })
    }

    pub(crate) fn callees(&self) -> &[Id] {
        &self.callees
    }

    pub(crate) fn repeats(&self, function: Id) -> bool {
        self.values
            .calls
            .iter()
            .flatten()
            .filter(|call| call.function == function)
            .nth(1)
            .is_some()
    }

    /// The premises follow the order of `callees()`. Present contracts must
    /// be verified in this candidate with aligned record and field IDs.
    /// Without a contract, check that the implementation is total and pure.
    pub(crate) fn proves(
        &self,
        candidate: &Graph,
        target: Id,
        premises: &[Option<(&Graph, Id)>],
        goal: (&Graph, Id),
    ) -> bool {
        let Ok(boundary) = Boundary::for_function(candidate, target) else {
            return false;
        };
        self.query(candidate, &boundary, premises, goal)
            .is_some_and(|query| {
                matches!(
                    solver::solve(
                        query,
                        &boundary,
                        &[],
                        solver::Strategy::Postcondition,
                        solver::Purpose::Verification
                    ),
                    Ok(None)
                )
            })
    }

    fn query(
        &self,
        candidate: &Graph,
        boundary: &Boundary,
        premises: &[Option<(&Graph, Id)>],
        goal: (&Graph, Id),
    ) -> Option<String> {
        if premises.len() != self.callees.len() {
            return None;
        }
        let boundaries: Vec<_> = self
            .callees
            .iter()
            .map(|&id| Boundary::for_function(candidate, id).ok())
            .collect::<Option<_>>()?;
        let namespaces: Vec<_> = (0..premises.len())
            .map(|i| format!("callee_rule{i}"))
            .collect();
        let mut rules = Vec::new();
        for (((boundary, &premise), namespace), &function) in boundaries
            .iter()
            .zip(premises)
            .zip(&namespaces)
            .zip(&self.callees)
        {
            let rule = match premise {
                Some(predicate) => Some(Contract::load(boundary, predicate, namespace)?),
                None if super::can_lower_function(candidate, function) => None,
                None => return None,
            };
            rules.push(rule);
        }
        let goal = Contract::load(boundary, goal, "whole_rule")?;
        let mut implementation = Lower::new(candidate, "candidate");
        let args = arguments(boundary);
        let inputs: Vec<_> = packed_arguments(args.len()).collect();
        let definitions: Vec<_> = rules
            .iter()
            .flatten()
            .chain([&goal])
            .map(|contract| contract.rule.definitions.as_str())
            .collect();
        let mut query = preamble(boundary, &args, &definitions);
        for ((shape, name), arg) in boundary.params.iter().zip(&inputs).zip(&args) {
            let sort = implementation.type_sort(shape.ty()).ok()?;
            let term = input_term(&implementation, arg, shape);
            writeln!(query, "(define-fun {name} () {sort} {term})").unwrap();
        }
        let mut constraints = String::from("(and");
        let calls = self.values.calls.as_ref()?;
        for (position, call) in calls.iter().enumerate() {
            let rule = self.callees.iter().position(|&id| id == call.function)?;
            for previous in &calls[..position] {
                if previous.function == call.function {
                    write_agreement(&mut constraints, previous, call);
                }
            }
            writeln!(query, "(declare-const {} {})", call.result, call.sort).unwrap();
            if let Some(contract) = &rules[rule] {
                let condition = contract
                    .apply(&mut implementation, &call.args, &call.result)
                    .ok()?;
                write!(constraints, " {condition}").unwrap();
            }
            if query.len() + constraints.len() > MAX_QUERY_BYTES {
                return None;
            }
        }
        let condition = goal
            .apply(&mut implementation, &inputs, &self.result)
            .ok()?;
        write!(constraints, " (not {condition}))").unwrap();
        query.push_str("(assert ");
        self.values.write(&mut query, &constraints);
        query.push_str(")\n");
        (query.len() <= MAX_QUERY_BYTES).then_some(query)
    }
}

/// A total pure function returns the same value for equal arguments.
fn write_agreement(text: &mut String, before: &AbstractCall, after: &AbstractCall) {
    if before.args == after.args {
        write!(text, " (= {} {})", before.result, after.result).unwrap();
    } else {
        text.push_str(" (=> (and");
        for (left, right) in before.args.iter().zip(&after.args) {
            write!(text, " (= {left} {right})").unwrap();
        }
        write!(text, ") (= {} {}))", before.result, after.result).unwrap();
    }
}

fn packed_arguments(count: usize) -> impl Iterator<Item = String> {
    (0..count).map(|index| format!("input{index}"))
}
