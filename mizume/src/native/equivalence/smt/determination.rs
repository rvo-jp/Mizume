//! Compare paired results using only already established summaries for callees.
use super::{
    AFTER, BEFORE, Boundary, Lower, Lowered, Signature, arguments, bit_term, declare,
    differing_outputs, invoke, output_terms, pack, write_definition,
};
use crate::model::{DeterminedResult, Graph, Id, Node, Type};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
};

pub(in crate::native::equivalence) struct EstablishedDetermination<'a> {
    pub(in crate::native::equivalence) requirement: Id,
    pub(in crate::native::equivalence) condition: &'a DeterminedResult,
}

pub(super) struct Premises<'a> {
    checked: &'a BTreeMap<Id, Vec<EstablishedDetermination<'a>>>,
    concrete_callee: Option<Id>,
    used: BTreeSet<Id>,
    abstracted: BTreeSet<Id>,
}

impl<'a> Premises<'a> {
    pub(super) fn for_function(&self, id: Id) -> Option<&'a [EstablishedDetermination<'a>]> {
        if self.concrete_callee == Some(id) {
            return None;
        }
        self.checked.get(&id).map(Vec::as_slice)
    }
}

/// Count unique executable nodes that would become visible when one summary is opened.
/// A proved boundary below it remains closed, even if the first query never reached it.
pub(in crate::native::equivalence) fn smallest_open_region(
    graph: &Graph,
    candidates: &BTreeSet<Id>,
    checked: &BTreeMap<Id, Vec<EstablishedDetermination<'_>>>,
) -> Option<Id> {
    let mut smallest = None;
    let mut limit = usize::MAX;
    for &function in candidates {
        let mut pending = vec![function];
        let mut visited = BTreeSet::new();
        while let Some(id) = pending.pop() {
            if !visited.insert(id) {
                continue;
            }
            if visited.len() >= limit {
                break;
            }
            if id == function || !checked.contains_key(&id) {
                graph.nodes[&id].executable_dependencies(|child| pending.push(child));
            }
        }
        if visited.len() < limit {
            limit = visited.len();
            smallest = Some(function);
        }
    }
    smallest
}

pub(in crate::native::equivalence) struct Query {
    pub(in crate::native::equivalence) inputs: Boundary,
    pub(in crate::native::equivalence) formula: String,
    pub(in crate::native::equivalence) premises: BTreeSet<Id>,
    pub(in crate::native::equivalence) abstracted: BTreeSet<Id>,
}

pub(in crate::native::equivalence) fn determination_query(
    graph: &Graph,
    target: Id,
    signature: &Boundary,
    varied: &[usize],
    field: Option<Id>,
    checked: &BTreeMap<Id, Vec<EstablishedDetermination<'_>>>,
    concrete_callee: Option<Id>,
) -> Lowered<Query> {
    let mut lower = Lower::new(graph, "determination");
    lower.determinations = (!checked.is_empty()).then(|| Premises {
        checked,
        concrete_callee,
        used: BTreeSet::new(),
        abstracted: BTreeSet::new(),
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
    let (premises, abstracted) = lower
        .determinations
        .map_or_else(Default::default, |p| (p.used, p.abstracted));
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
        abstracted,
    })
}

impl Lower<'_> {
    /// The real function is one admissible interpretation of these symbols.
    /// Each observed projection depends on the intersection of its proved
    /// input subsets. For two subsets, joining the inputs from both runs
    /// gives a third valid input sharing each subset with one of the runs.
    pub(super) fn define_determined_function(
        &mut self,
        function: Id,
        requirements: &[EstablishedDetermination<'_>],
    ) -> Lowered<()> {
        let Node::Function { params, .. } = &self.graph.nodes[&function] else {
            unreachable!("a proved determination targets a function");
        };
        let mut dependencies = BTreeMap::<Option<Id>, BTreeSet<Id>>::new();
        for EstablishedDetermination { condition, .. } in requirements {
            dependencies
                .entry(condition.field)
                .and_modify(|fixed| fixed.retain(|id| condition.determined_by.contains(id)))
                .or_insert_with(|| condition.determined_by.iter().copied().collect());
        }
        let whole = dependencies
            .remove(&None)
            .unwrap_or_else(|| params.iter().copied().collect());
        let signature = Signature::read(self.graph, function)?;
        let sorts = signature
            .params
            .iter()
            .map(|&ty| self.type_sort(ty))
            .collect::<Lowered<Vec<_>>>()?;
        let formals: Vec<_> = (0..params.len())
            .map(|position| format!("p{position}"))
            .collect();
        let result_sort = self.type_sort(signature.returns)?;
        let name = self.symbol(function);
        let mut term = |symbol: &str, inputs: &BTreeSet<Id>, returns: &str| {
            let mut argument_sorts = Vec::new();
            let mut arguments = Vec::new();
            for ((parameter, sort), formal) in params.iter().zip(&sorts).zip(&formals) {
                if inputs.contains(parameter) {
                    argument_sorts.push(sort.as_str());
                    arguments.push(formal.clone());
                }
            }
            let argument_sorts = argument_sorts.join(" ");
            writeln!(
                self.definitions,
                "(declare-fun {symbol} ({argument_sorts}) {returns})"
            )
            .unwrap();
            invoke(symbol, &arguments)
        };
        let unprojected = term(&format!("{name}_whole"), &whole, &result_sort);
        let result = if dependencies.is_empty() {
            unprojected
        } else {
            let Type::Record(record) = signature.returns else {
                unreachable!("a scalar projection has a checked return record");
            };
            let fields = self.graph.record_fields(record).expect("checked record");
            pack(
                fields
                    .iter()
                    .map(|id| {
                        let layout = self.packed_fields[id];
                        let value = if let Some(inputs) = dependencies.get_mut(&Some(*id)) {
                            inputs.retain(|id| whole.contains(id));
                            let returns =
                                super::sort(layout.ty).expect("a checked scalar projection");
                            term(&format!("{name}_field_{id}"), inputs, returns)
                        } else {
                            layout.extract(&unprojected)
                        };
                        bit_term(layout.ty, value)
                    })
                    .collect(),
            )
        };
        write_definition(
            &mut self.definitions,
            &name,
            &formals,
            &sorts,
            &result_sort,
            |output| {
                writeln!(output, "  {result}").unwrap();
            },
        );
        let premises = self.determinations.as_mut().expect("checked premises");
        premises
            .used
            .extend(requirements.iter().map(|premise| premise.requirement));
        premises.abstracted.insert(function);
        Ok(())
    }
}
