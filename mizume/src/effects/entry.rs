//! Narrow a file-effect projection when the selected CLI mode directly forwards arguments.
use super::{
    EffectIndex, EffectWitness, FunctionEffects,
    paths::{FileUse, UsePage},
};
use crate::model::{CliChoice, EntryInterface, FileEffect, Graph, Id, Node};
use std::collections::BTreeMap;

pub(crate) struct EffectScope<'a> {
    index: &'a EffectIndex,
    function: Id,
    forwarded: Option<Forwarded>,
}

struct Forwarded {
    call: Id,
    parameters: BTreeMap<Id, Id>,
}

impl EffectIndex {
    pub(crate) fn scope(&self, function: Id) -> EffectScope<'_> {
        EffectScope {
            index: self,
            function,
            forwarded: None,
        }
    }

    pub(crate) fn entry_mode(
        &self,
        graph: &Graph,
        entry: EntryInterface<'_>,
        code: i32,
    ) -> Option<EffectScope<'_>> {
        let Some(CliChoice::Boolean {
            parameter: selector,
            ..
        }) = entry.command?.choice
        else {
            return None;
        };
        // A linked archive can execute initialization before a CLI arm is
        // selected. Effects from the whole entry remain authoritative there.
        if self.report(entry.entry).external_call.is_some()
            || self.entry_path_checks.contains_key(&entry.entry)
        {
            return None;
        }
        let Node::Function { body, result, .. } = &graph.nodes[&entry.entry] else {
            return None;
        };
        if !matches!(&graph.nodes[body], Node::Block { statements } if statements.is_empty()) {
            return None;
        }
        let Node::IfValue {
            condition,
            when_true,
            when_false,
            ..
        } = &graph.nodes[result]
        else {
            return None;
        };
        if !matches!(&graph.nodes[condition], Node::Read { binding } if binding == selector) {
            return None;
        }
        let call = if code == 0 { *when_false } else { *when_true };
        let Node::Call { function, args } = &graph.nodes[&call] else {
            return None;
        };
        let Node::Function { params, .. } = &graph.nodes[function] else {
            return None;
        };
        let parameters = params
            .iter()
            .copied()
            .zip(args)
            .map(|(parameter, arg)| match &graph.nodes[arg] {
                Node::Read { binding } if entry.params.contains(binding) => {
                    Some((parameter, *binding))
                }
                _ => None,
            })
            .collect::<Option<_>>()?;
        Some(EffectScope {
            index: self,
            function: *function,
            forwarded: Some(Forwarded { call, parameters }),
        })
    }
}

impl EffectScope<'_> {
    pub(crate) fn report(&self) -> FunctionEffects {
        let mut effects = self.index.report(self.function);
        if let Some(forwarded) = &self.forwarded {
            for witness in [
                &mut effects.read,
                &mut effects.read_relative,
                &mut effects.write,
                &mut effects.pending,
                &mut effects.stream_read,
                &mut effects.stream_write,
                &mut effects.external_call,
            ]
            .into_iter()
            .flatten()
            {
                witness.first_call = Some(forwarded.call);
            }
        }
        effects
    }

    pub(crate) fn file_uses(&self, effect: FileEffect) -> Option<UsePage> {
        let paths = self.index.paths()?;
        let Some(forwarded) = &self.forwarded else {
            return Some(paths.page(self.function, effect));
        };
        let mut origins = BTreeMap::new();
        for use_ in paths.uses(self.function, effect) {
            let parameter = use_
                .parameter
                .and_then(|param| forwarded.parameters.get(&param).copied());
            origins.entry(parameter).or_insert(EffectWitness {
                first_call: Some(forwarded.call),
                ..use_.witness
            });
        }
        Some(UsePage::bounded(
            origins.len(),
            origins
                .into_iter()
                .map(|(parameter, witness)| FileUse { parameter, witness }),
        ))
    }
}
