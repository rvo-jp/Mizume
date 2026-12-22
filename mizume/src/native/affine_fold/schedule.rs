//! Restrict a finite affine update to compositions suitable for native summaries.
use super::{Machine, Readout, ResultForm, Scalar, Seeded, byte_classes};
use crate::{
    check::byte_report::ByteStep,
    model::{Graph, Id, Type},
};
mod local;
pub(crate) use local::{LocalScan, Mask};

pub(in crate::native) fn plan(
    graph: &Graph,
    step: Id,
    initial: Id,
    record: Id,
) -> Option<CopySchedule> {
    let source = Seeded::at(graph, ByteStep::state_then_octet(step), initial)?;
    if source.record != record {
        return None;
    }
    let ty = Type::Record(record);
    let machine = Machine::derive(graph, &source, Readout::State, ty, None)?;
    CopySchedule::from_machine(machine, graph.record_fields(record)?)
}

/// A new finite mode and a simultaneous assignment from at most one old word per word.
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct CopyAction {
    pub(crate) mode: usize,
    /// The source index equal to the word count denotes a constant.
    pub(crate) words: Vec<(usize, u32)>,
}

impl CopyAction {
    pub(crate) fn then(&self, later: &Self) -> Self {
        let words = later
            .words
            .iter()
            .map(|&(source, offset)| match self.words.get(source) {
                Some(&(prior, base)) => (prior, offset.wrapping_add(base)),
                None => (source, offset),
            })
            .collect();
        Self {
            mode: later.mode,
            words,
        }
    }
}

pub(crate) struct CopySchedule {
    pub(crate) classes: Vec<u8>,
    pub(crate) class_count: usize,
    pub(crate) transitions: Vec<CopyAction>,
    /// The record positions of the words represented by the summary.
    pub(crate) words: Vec<usize>,
    /// Columns of exact control values in model-mode order.
    pub(crate) controls: Vec<(usize, Type, Vec<u32>)>,
    pub(crate) modes: usize,
    pub(crate) local: Option<LocalScan>,
}

impl CopySchedule {
    fn from_machine(machine: Machine, fields: &[Id]) -> Option<Self> {
        let word_count = machine.initial.len();
        let mut words = vec![None; word_count];
        let mut controls = Vec::new();
        let ResultForm::Record { fields: first, .. } = &machine.modes.first()?.finish else {
            return None;
        };
        for (field, id) in fields.iter().enumerate() {
            if let ResultForm::Scalar(Scalar::Word(row)) = first.get(id)?
                && row.literal().is_none()
            {
                let column = row
                    .factors
                    .iter()
                    .position(|&coefficient| coefficient == 1)?;
                words[column] = Some(field);
                continue;
            }
            let values = machine
                .modes
                .iter()
                .map(|mode| {
                    let ResultForm::Record { fields, .. } = &mode.finish else {
                        return None;
                    };
                    let constant = match fields.get(id)? {
                        ResultForm::Scalar(Scalar::Flag(flag)) => u32::from(*flag),
                        ResultForm::Scalar(Scalar::Word(row)) => row.literal()?,
                        ResultForm::Record { .. } => return None,
                    };
                    Some(constant)
                })
                .collect::<Option<_>>()?;
            let ty = match first.get(id)? {
                ResultForm::Scalar(Scalar::Flag(_)) => Type::Bool,
                ResultForm::Scalar(Scalar::Word(_)) => Type::I32,
                ResultForm::Record { .. } => return None,
            };
            controls.push((field, ty, values));
        }
        let words = words.into_iter().collect::<Option<_>>()?;
        let modes = machine.modes.len();
        let (classes, byte_for_class) = byte_classes(machine.modes.iter(), 32)?;
        let class_count = byte_for_class.len();
        let width = 1 + 2 * word_count;
        if modes * class_count * width > 16 * 1024 {
            return None;
        }
        let mut transitions = Vec::new();
        for mode in &machine.modes {
            for &byte in &byte_for_class {
                let step = &mode.transitions[usize::from(byte)];
                let mut assignments = Vec::with_capacity(word_count);
                for row in &step.update {
                    let mut column = None;
                    for (index, &coefficient) in row.factors.iter().enumerate() {
                        if coefficient != 0 && (coefficient != 1 || column.replace(index).is_some())
                        {
                            return None;
                        }
                    }
                    assignments.push((column.unwrap_or(word_count), row.offset));
                }
                transitions.push(CopyAction {
                    mode: step.mode,
                    words: assignments,
                });
            }
        }
        let mut schedule = Self {
            classes,
            class_count,
            transitions,
            words,
            controls,
            modes,
            local: None,
        };
        schedule.local = LocalScan::derive(&schedule);
        Some(schedule)
    }
}
