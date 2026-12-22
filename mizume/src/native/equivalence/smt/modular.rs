//! Replace calls with arbitrary values that satisfy currently verified contracts.
use super::super::{is_public_function, solver};
use super::{
    Body, Boundary, Lower, Lowered, Signature, ValueShape, arguments, bit_term, input_term, invoke,
    pack, preamble,
};
use crate::model::{Graph, Id, Node, Type};
use std::fmt::Write;

const MAX_QUERY_BYTES: usize = 512 * 1024;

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
        phase: &'static str,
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
    callees: [Id; 2],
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
                if callees.len() > 2 {
                    return None;
                }
            }
        }
        Some(Self {
            signature,
            callees: callees.try_into().ok()?,
            values,
            result,
        })
    }

    pub(crate) fn callees(&self) -> [Id; 2] {
        self.callees
    }

    /// The premises must describe the two callees in this exact candidate and
    /// have been verified. Record and field IDs must already be aligned.
    pub(crate) fn proves(
        &self,
        candidate: &Graph,
        target: Id,
        approvals: [(&Graph, Id); 3],
    ) -> bool {
        let Ok(boundary) = Boundary::for_function(candidate, target) else {
            return false;
        };
        self.query(candidate, &boundary, approvals)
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
        [first_rule, second_rule, goal]: [(&Graph, Id); 3],
    ) -> Option<String> {
        let [first, second] = self.callees;
        let first_boundary = Boundary::for_function(candidate, first).ok()?;
        let second_boundary = Boundary::for_function(candidate, second).ok()?;
        let first_rule = Contract::load(&first_boundary, first_rule, "source_rule")?;
        let second_rule = Contract::load(&second_boundary, second_rule, "sink_rule")?;
        let goal = Contract::load(boundary, goal, "whole_rule")?;
        let mut implementation = Lower::new(candidate, "candidate");
        let args = arguments(boundary);
        let inputs: Vec<_> = packed_arguments(args.len()).collect();
        let mut query = preamble(
            boundary,
            &args,
            &[
                &first_rule.rule.definitions,
                &second_rule.rule.definitions,
                &goal.rule.definitions,
            ],
        );
        for ((shape, name), arg) in boundary.params.iter().zip(&inputs).zip(&args) {
            let sort = implementation.type_sort(shape.ty()).ok()?;
            let term = input_term(&implementation, arg, shape);
            writeln!(query, "(define-fun {name} () {sort} {term})").unwrap();
        }
        let mut constraints = String::from("(and");
        for call in self.values.calls.as_ref()? {
            let contract = if call.function == first {
                &first_rule
            } else if call.function == second {
                &second_rule
            } else {
                return None;
            };
            writeln!(query, "(declare-const {} {})", call.result, call.sort).unwrap();
            let condition = contract
                .apply(&mut implementation, &call.args, &call.result)
                .ok()?;
            write!(constraints, " {condition}").unwrap();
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

fn packed_arguments(count: usize) -> impl Iterator<Item = String> {
    (0..count).map(|index| format!("input{index}"))
}
