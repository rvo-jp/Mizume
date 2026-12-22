//! Compare two evaluations of the same function with selected inputs shared.
use super::{ComparedRun, Postcondition, unsupported};
use crate::{
    check::field_projection,
    model::{DeterminedResult, Graph, Id, Node, ReturnValue},
    native::equivalence::{
        replay_examples,
        shape::{Boundary, ValueShape},
        smt::{self, AFTER, BEFORE},
        solver::{self, Purpose, Strategy},
    },
};
use std::collections::BTreeMap;

pub(crate) fn verify_result_determination(
    graph: &Graph,
    function: Id,
    condition: &DeterminedResult,
    checked: &BTreeMap<Id, Id>,
) -> (Postcondition, Vec<Id>) {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("a validated determination targets one public function");
    };
    let varied: Vec<_> = params
        .iter()
        .enumerate()
        .filter_map(|(slot, id)| (!condition.determined_by.contains(id)).then_some(slot))
        .collect();
    let mut signature = match Boundary::for_function(graph, function) {
        Ok(signature) => signature,
        Err(issue) => return (unsupported("candidate", issue), Vec::new()),
    };
    let observed = condition.field.map(|field| {
        let (record, ty) =
            field_projection(graph, function, field).expect("validated scalar projection");
        signature.returns = ValueShape::Scalar(ty);
        (record, field)
    });
    let exact = BTreeMap::new();
    let prepare = |premises| {
        smt::determination_query(
            graph,
            function,
            &signature,
            &varied,
            condition.field,
            premises,
        )
    };
    let outputs = [(BEFORE, &signature.returns), (AFTER, &signature.returns)];
    let solve = |prepared: smt::DeterminationQuery, outputs: &[(&str, &ValueShape)]| {
        solver::solve(
            prepared.formula,
            &prepared.inputs,
            outputs,
            Strategy::Equality,
            Purpose::Verification,
        )
    };
    let exact_query = match prepare(checked) {
        Ok(prepared) if prepared.premises.is_empty() => Ok(prepared),
        Ok(mut prepared) => {
            let used = std::mem::take(&mut prepared.premises);
            if matches!(solve(prepared, &[]), Ok(None)) {
                return (Postcondition::Satisfied, used.into_iter().collect());
            }
            prepare(&exact)
        }
        Err(_) if !checked.is_empty() => prepare(&exact),
        Err(issue) => Err(issue),
    };
    let prepared = match exact_query {
        Ok(prepared) => prepared,
        Err(issue) => return (unsupported("candidate", issue), Vec::new()),
    };
    let result = match solve(prepared, &outputs) {
        Ok(None) => Postcondition::Satisfied,
        Ok(Some(mut model)) => {
            let alternate = model.inputs.split_off(params.len());
            let mut second = model.inputs.clone();
            for (slot, value) in varied.into_iter().zip(alternate) {
                second[slot] = value;
            }
            let [left, right]: [ReturnValue; 2] =
                model.outputs.try_into().expect("two requested outputs");
            let expected = |result: &ReturnValue| {
                if let Some((crate::model::Type::Record(record), field)) = observed {
                    ReturnValue::Record {
                        record,
                        fields: [(field, result.clone())].into(),
                    }
                } else {
                    result.clone()
                }
            };
            let target = [function];
            let examples = [
                (
                    function,
                    target.as_slice(),
                    model.inputs.as_slice(),
                    &expected(&left),
                ),
                (
                    function,
                    target.as_slice(),
                    second.as_slice(),
                    &expected(&right),
                ),
            ];
            if left != right && replay_examples(graph, &examples) {
                Postcondition::Violated {
                    inputs: model.inputs,
                    result: left,
                    comparison: Some(Box::new(ComparedRun {
                        inputs: second,
                        result: right,
                    })),
                }
            } else {
                Postcondition::Inconclusive {
                    reason: "native_witness_not_confirmed",
                }
            }
        }
        Err(reason) => Postcondition::Inconclusive { reason },
    };
    (result, Vec::new())
}
