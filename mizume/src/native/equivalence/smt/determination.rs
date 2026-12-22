//! Compare paired results using only already established summaries for callees.
use super::{
    AFTER, BEFORE, Boundary, Lower, Lowered, Signature, arguments, bit_term, declare,
    differing_outputs, invoke, output_terms, pack,
};
use crate::model::{ApprovedPostcondition, Graph, Id, Node, Type};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
};

pub(super) struct Premises<'a> {
    pub(super) checked: &'a BTreeMap<Id, Id>,
    used: BTreeSet<Id>,
}

pub(in crate::native::equivalence) struct Query {
    pub(in crate::native::equivalence) inputs: Boundary,
    pub(in crate::native::equivalence) formula: String,
    pub(in crate::native::equivalence) premises: BTreeSet<Id>,
}

pub(in crate::native::equivalence) fn determination_query(
    graph: &Graph,
    target: Id,
    signature: &Boundary,
    varied: &[usize],
    field: Option<Id>,
    checked: &BTreeMap<Id, Id>,
) -> Lowered<Query> {
    let mut lower = Lower::new(graph, "determination");
    lower.determinations = (!checked.is_empty()).then(|| Premises {
        checked,
        used: BTreeSet::new(),
    });
    lower.function(target, 0)?;

    let arity = signature.params.len();
    let mut inputs = signature.clone();
    inputs
        .params
        .extend(varied.iter().map(|&slot| signature.params[slot].clone()));
    let arguments = arguments(&inputs);
    let (first, alternate) = arguments.split_at(arity);
    let mut second = first.to_vec();
    for (&slot, value) in varied.iter().zip(alternate) {
        second[slot].clone_from(value);
    }
    let mut projections = String::new();
    for (name, args) in [(BEFORE, first), (AFTER, second.as_slice())] {
        output_terms(
            &mut projections,
            name,
            &mut lower,
            target,
            signature,
            args,
            field,
        )?;
    }
    let premises = lower.determinations.map_or_else(BTreeSet::new, |p| p.used);
    let logic = if premises.is_empty() {
        "QF_BV"
    } else {
        "QF_UFBV"
    };
    let mut formula = declare(&inputs, &arguments, &[&lower.definitions], logic);
    formula.push_str(&projections);
    let differs = differing_outputs(&signature.returns, &signature.returns);
    writeln!(formula, "(assert {differs})").unwrap();
    Ok(Query {
        inputs,
        formula,
        premises,
    })
}

impl Lower<'_> {
    /// The real function is one admissible interpretation of these symbols.
    /// The observed result uses the proved input subset. Other fields may
    /// still depend on every input to the call.
    pub(super) fn define_determined_function(
        &mut self,
        function: Id,
        requirement: Id,
    ) -> Lowered<()> {
        let Node::Requirement {
            postcondition: Some(condition),
            ..
        } = &self.graph.nodes[&requirement]
        else {
            unreachable!("a proved determination is a retained requirement")
        };
        let ApprovedPostcondition::Determined(condition) = condition.as_ref() else {
            unreachable!("the established premise is a determination");
        };
        let Node::Function { params, .. } = &self.graph.nodes[&function] else {
            unreachable!("a proved determination targets a function");
        };
        let signature = Signature::read(self.graph, function)?;
        let sorts = signature
            .params
            .iter()
            .map(|&ty| self.type_sort(ty))
            .collect::<Lowered<Vec<_>>>()?;
        let formals: Vec<_> = (0..params.len())
            .map(|position| format!("p{position}"))
            .collect();
        let selected: Vec<_> = params
            .iter()
            .enumerate()
            .filter_map(|(position, id)| condition.determined_by.contains(id).then_some(position))
            .collect();
        let result_sort = self.type_sort(signature.returns)?;
        let abstract_value = format!("{}_determined", self.symbol(function));
        let observed_sort = match condition.field {
            Some(field) => self.type_sort(self.packed_fields[&field].ty)?,
            None => result_sort.clone(),
        };
        let selected_sorts = selected
            .iter()
            .map(|&i| sorts[i].as_str())
            .collect::<Vec<_>>()
            .join(" ");
        writeln!(
            self.definitions,
            "(declare-fun {abstract_value} ({selected_sorts}) {observed_sort})"
        )
        .unwrap();
        let abstract_args = selected
            .iter()
            .map(|&i| formals[i].clone())
            .collect::<Vec<_>>();
        let observed = invoke(&abstract_value, &abstract_args);
        let result = if let Some(field) = condition.field {
            let Type::Record(record) = signature.returns else {
                unreachable!("a scalar projection has a checked return record");
            };
            let remainder = format!("{}_other_fields", self.symbol(function));
            let argument_sorts = sorts.join(" ");
            writeln!(
                self.definitions,
                "(declare-fun {remainder} ({argument_sorts}) {result_sort})"
            )
            .unwrap();
            let rest = invoke(&remainder, &formals);
            let fields = self.graph.record_fields(record).expect("checked record");
            pack(
                fields
                    .iter()
                    .map(|id| {
                        let layout = self.packed_fields[id];
                        let value = if *id == field {
                            observed.clone()
                        } else {
                            layout.extract(&rest)
                        };
                        bit_term(layout.ty, value)
                    })
                    .collect(),
            )
        } else {
            observed
        };
        let name = self.symbol(function);
        write!(self.definitions, "(define-fun {name} (").unwrap();
        for (name, sort) in formals.iter().zip(sorts) {
            write!(self.definitions, "({name} {sort})").unwrap();
        }
        writeln!(self.definitions, ") {result_sort} {result})").unwrap();
        self.determinations
            .as_mut()
            .expect("checked premises")
            .used
            .insert(requirement);
        Ok(())
    }
}
