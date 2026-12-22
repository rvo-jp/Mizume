//! Compare public results across changes to the private fold state.
use super::{
    Equivalence,
    byte_fold::canonical_step,
    prove_condition, smt,
    solver::{Counterexample, Purpose},
};
use crate::{
    check::{
        byte_report::{self, Report},
        field_projection,
    },
    model::{Graph, Id, Input, Literal, ReturnValue, Type},
    native::{
        affine_fold::{self, Machine, Readout, Seeded},
        returns,
    },
};
use std::{borrow::Cow, collections::BTreeSet};

const OCTETS: usize = 256;

pub(super) struct Projection<'a> {
    graph: Cow<'a, Graph>,
    seeded: Seeded,
    readout: Readout,
    returns: Type,
}

struct Observed {
    count: Option<Id>,
    finish: Vec<Literal>,
}

#[derive(Clone, Copy)]
pub(super) struct Transition {
    pub(super) mode: usize,
    pub(super) increment: i32,
}

impl<'a> Projection<'a> {
    pub(super) fn recognize(graph: &'a Graph, target: Id, selected: Option<Id>) -> Option<Self> {
        let source = Report::from_view(graph, target)?;
        let returns = match selected {
            Some(field) => field_projection(graph, target, field)?.1,
            None => source.result,
        };
        if !matches!(returns, Type::I32 | Type::Bool | Type::Record(_)) {
            return None;
        }
        let readout = match source.readout {
            byte_report::Readout::State => selected.map_or(Readout::State, Readout::Field),
            byte_report::Readout::Field(field) => Readout::Field(field),
            byte_report::Readout::Finalizer(function) => Readout::Finalizer {
                function,
                field: selected,
            },
        };
        let (graph, step) = canonical_step(graph, source.step, source.state).ok()?;
        let seeded = Seeded::at(&graph, step, source.initial)?;
        Some(Self {
            graph,
            seeded,
            readout,
            returns,
        })
    }

    fn seed(&self, mode: usize, one: Option<Id>) -> Input {
        let fields = self
            .seeded
            .numbers
            .keys()
            .map(|&field| {
                (
                    field,
                    ReturnValue::from(Literal::Integer(i32::from(one == Some(field)))),
                )
            })
            .chain(self.seeded.mode.iter().enumerate().map(|(bit, &field)| {
                (
                    field,
                    ReturnValue::from(Literal::Boolean(mode & (1 << bit) != 0)),
                )
            }))
            .collect();
        Input::Record {
            record: self.seeded.record,
            fields,
        }
    }

    fn observe(&self, graph: &Graph) -> Result<Observed, &'static str> {
        let modes = 1 << self.seeded.mode.len();
        let function = match self.readout {
            Readout::Field(field) => {
                return if let Some(bit) = self.seeded.mode.iter().position(|&id| id == field) {
                    let finish = (0..modes)
                        .map(|mode| Literal::Boolean(mode & (1 << bit) != 0))
                        .collect();
                    Ok(Observed {
                        count: None,
                        finish,
                    })
                } else {
                    let count = self.seeded.numbers.contains_key(&field).then_some(field);
                    if count.is_none() {
                        return Err("unsupported_fold_field");
                    }
                    Ok(Observed {
                        count,
                        finish: vec![Literal::Integer(0); modes],
                    })
                };
            }
            Readout::Finalizer {
                function,
                field: None,
            } => function,
            _ => return Err("unproved_fold_report"),
        };
        if !smt::can_lower_function(graph, function) {
            return Err("unsupported_fold_finalizer");
        }
        let mut args: Vec<_> = (0..modes).map(|mode| [self.seed(mode, None)]).collect();
        let wanted = match self.returns {
            Type::I32 => {
                args.extend(
                    self.seeded
                        .numbers
                        .keys()
                        .map(|&id| [self.seed(0, Some(id))]),
                );
                Literal::Integer(0)
            }
            Type::Bool => Literal::Boolean(false),
            _ => unreachable!("the finalizer returns an i32 or bool"),
        };
        let target = [function];
        let expected = wanted.into();
        let examples = args
            .iter()
            .map(|args| (function, target.as_slice(), args.as_slice(), &expected))
            .collect::<Vec<_>>();
        let actual = returns::probe_group(graph, &examples)
            .map_err(|_| "unobserved_fold_finalizer")?
            .into_iter()
            .map(|sample| match sample.result.actual {
                Some(ReturnValue::Scalar(value)) if value.ty() == self.returns => Some(value),
                _ => None,
            })
            .collect::<Option<Vec<_>>>()
            .filter(|actual| actual.len() == args.len())
            .ok_or("unobserved_fold_finalizer")?;
        let (finish, probes) = actual.split_at(modes);
        let mut count = None;
        if let Literal::Integer(base) = finish[0] {
            for (&field, &result) in self.seeded.numbers.keys().zip(probes) {
                if result != Literal::Integer(base) {
                    if result != Literal::Integer(base.wrapping_add(1)) || count.is_some() {
                        return Err("unproved_fold_finalizer");
                    }
                    count = Some(field);
                }
            }
        }
        // One-hot probes propose an optional counter. All integer field values
        // still participate in the symbolic check of the selected result.
        let valid = prove_condition(graph, function, Purpose::Verification, |signature| {
            smt::record_finalizer_query(
                graph,
                function,
                signature,
                &self.seeded.mode,
                count,
                finish,
            )
        })?;
        if !valid {
            return Err("unproved_fold_finalizer");
        }
        Ok(Observed {
            count,
            finish: finish.to_vec(),
        })
    }

    fn exact(&self, selected: Option<&BTreeSet<Id>>) -> Option<Machine> {
        Machine::derive(
            &self.graph,
            &self.seeded,
            self.readout,
            self.returns,
            selected,
        )
    }

    fn model(&self) -> Result<Machine, &'static str> {
        if let Some(derived) = self.exact(None) {
            return Ok(derived);
        }
        if matches!(self.returns, Type::Record(_)) {
            return Err("unproved_fold_report");
        }
        self.derive_with_solver(&self.graph)
    }

    fn derive_with_solver(&self, graph: &Graph) -> Result<Machine, &'static str> {
        if !smt::can_lower_function(graph, self.seeded.step) {
            return Err("unsupported_fold_step");
        }
        let observed = self.observe(graph)?;
        if self.seeded.mode.is_empty() && observed.count.is_none() {
            let table = std::iter::repeat_n((0, 0), OCTETS);
            return Ok(Machine::from_scalar_table(table, 0, None, observed.finish));
        }
        let mut inputs = Vec::new();
        for index in 0..1 << self.seeded.mode.len() {
            let seed = self.seed(index, None);
            inputs.extend((0..OCTETS as i32).map(|byte| [seed.clone(), Input::I32(byte)]));
        }
        let expected = ReturnValue::Record {
            record: self.seeded.record,
            fields: observed
                .count
                .map(|field| (field, ReturnValue::from(Literal::Integer(0))))
                .into_iter()
                .chain(
                    self.seeded
                        .mode
                        .iter()
                        .map(|&field| (field, ReturnValue::from(Literal::Boolean(false)))),
                )
                .collect(),
        };
        let target = [self.seeded.step];
        let examples: Vec<_> = inputs
            .iter()
            .map(|args| {
                (
                    self.seeded.step,
                    target.as_slice(),
                    args.as_slice(),
                    &expected,
                )
            })
            .collect();
        let samples = returns::probe_group(graph, &examples).map_err(|_| "unobserved_fold_step")?;
        let table = samples
            .into_iter()
            .map(|sample| {
                let ReturnValue::Record { fields, .. } = sample.result.actual? else {
                    return None;
                };
                let increment = match observed.count {
                    Some(field) => {
                        let Literal::Integer(value) = fields.get(&field)?.scalar()? else {
                            return None;
                        };
                        value
                    }
                    None => 0,
                };
                let mut mode = 0;
                for (bit, id) in self.seeded.mode.iter().enumerate() {
                    let Some(Literal::Boolean(value)) =
                        fields.get(id).and_then(ReturnValue::scalar)
                    else {
                        return None;
                    };
                    mode |= usize::from(value) << bit;
                }
                Some(Transition { mode, increment })
            })
            .collect::<Option<Vec<_>>>()
            .filter(|table| table.len() == inputs.len())
            .ok_or("unobserved_fold_step")?;
        // The samples propose a table. The proof checks it with arbitrary
        // values for both the projected counter and the other integer fields.
        let valid = prove_condition(
            graph,
            self.seeded.step,
            Purpose::Verification,
            |signature| {
                smt::record_projection_query(
                    graph,
                    self.seeded.step,
                    self.seeded.record,
                    signature,
                    &self.seeded.mode,
                    observed.count,
                    &table,
                )
            },
        )?;
        if !valid {
            return Err("unproved_fold_projection");
        }
        Ok(Machine::from_scalar_table(
            table
                .into_iter()
                .map(|transition| (transition.mode, transition.increment)),
            self.seeded.initial_mode,
            observed.count.map(|field| self.seeded.numbers[&field]),
            observed.finish,
        ))
    }
}

pub(super) fn prove_fields(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    fields: &BTreeSet<Id>,
) -> Option<()> {
    let before = Projection::recognize(prior, target, None)?.exact(Some(fields))?;
    let after = Projection::recognize(candidate, target, None)?.exact(Some(fields))?;
    affine_fold::compare(before, after)?.is_none().then_some(())
}

pub(super) fn compare_domain(
    prior: &Graph,
    candidate: &Graph,
    target: Id,
    fields: &BTreeSet<Id>,
    relation: affine_fold::Relation,
) -> Result<Option<Counterexample>, Equivalence> {
    let unproved = |reason| Equivalence::Inconclusive { reason };
    let exact = |graph| {
        let source =
            Projection::recognize(graph, target, None).ok_or("unsupported_domain_report")?;
        source.exact(Some(fields)).ok_or("unproved_domain_report")
    };
    let before = exact(prior).map_err(unproved)?;
    let after = exact(candidate).map_err(unproved)?;
    compare_models(before, after, relation)
}

pub(super) fn compare(
    before: Projection<'_>,
    after: Projection<'_>,
) -> Result<Option<Counterexample>, Equivalence> {
    let unproved = |reason| Equivalence::Inconclusive { reason };
    use super::shape::ValueShape;
    if ValueShape::for_type(&before.graph, before.returns)
        != ValueShape::for_type(&after.graph, after.returns)
    {
        return Err(unproved("public_result_type_changed"));
    }
    let before = before.model().map_err(unproved)?;
    let after = after.model().map_err(unproved)?;
    compare_models(before, after, affine_fold::Relation::Equal)
}

fn compare_models(
    before: Machine,
    after: Machine,
    relation: affine_fold::Relation,
) -> Result<Option<Counterexample>, Equivalence> {
    affine_fold::compare_with(before, after, relation)
        .map(|mismatch| {
            mismatch.map(|mismatch| Counterexample {
                inputs: vec![Input::Bytes(mismatch.bytes.into())],
                outputs: vec![mismatch.before, mismatch.after],
            })
        })
        .ok_or(Equivalence::Inconclusive {
            reason: "fold_comparison_limit",
        })
}
