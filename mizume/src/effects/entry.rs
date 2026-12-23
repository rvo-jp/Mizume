//! Narrow a file-effect projection when the selected CLI mode directly forwards arguments.
use super::{
    EffectIndex, EffectWitness, FunctionEffects, Signal,
    paths::{FileUse, UsePage},
};
use crate::model::{CliChoice, EntryInterface, FileEffect, Graph, Id, Node};
use std::collections::BTreeMap;

pub(crate) struct EffectScope<'a> {
    index: &'a EffectIndex,
    function: Id,
    forwarded: Option<Forwarded>,
    publication_stream_effect: Option<PublicationStreamEffect>,
    publication_output: Option<(Id, EffectWitness)>,
}

struct Forwarded {
    call: Id,
    parameters: BTreeMap<Id, Id>,
}

enum PublicationStreamEffect {
    MissingCandidate(EffectWitness),
    ArtifactStream(EffectWitness),
    InputAlias(EffectWitness),
}

impl EffectIndex {
    pub(crate) fn scope(&self, function: Id) -> EffectScope<'_> {
        EffectScope {
            index: self,
            function,
            forwarded: None,
            publication_stream_effect: None,
            publication_output: None,
        }
    }

    pub(crate) fn executable_scope(&self, entry: Id) -> EffectScope<'_> {
        EffectScope {
            publication_stream_effect: self.publication_stream_effect(entry),
            publication_output: self
                .publication_output
                .filter(|(_, witness)| witness.function == entry),
            ..self.scope(entry)
        }
    }

    fn publication_stream_effect(&self, entry: Id) -> Option<PublicationStreamEffect> {
        self.witnesses
            .get(&(entry, Signal::MissingPublicationCandidate))
            .copied()
            .map(PublicationStreamEffect::MissingCandidate)
            .or_else(|| {
                self.publication_stream
                    .filter(|witness| witness.function == entry)
                    .map(PublicationStreamEffect::ArtifactStream)
            })
            .or_else(|| {
                self.entry_path_checks
                    .get(&entry)
                    .copied()
                    .map(PublicationStreamEffect::InputAlias)
            })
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
        // Fixed publication checks can access paths outside the selected call.
        let output_checks = self.entry_path_checks.get(&entry.entry).copied();
        if self.report(entry.entry).external_call.is_some()
            || output_checks.is_some_and(|witness| {
                graph
                    .output_paths(&graph.nodes[&witness.operation])
                    .is_some_and(|paths| {
                        paths.is_ok_and(|paths| paths.has_unconditional_path_checks())
                    })
            })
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
            .zip(args.invocation(params)?.arguments.iter())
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
            publication_stream_effect: self.publication_stream_effect(entry.entry),
            publication_output: self
                .publication_output
                .filter(|(_, witness)| witness.function == entry.entry),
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
                &mut effects.candidate_write,
                &mut effects.candidate_read,
                &mut effects.artifact_write,
                &mut effects.file_view_read,
            ]
            .into_iter()
            .flatten()
            {
                witness.first_call = Some(forwarded.call);
            }
        }
        if let Some((_, witness)) = self.publication_output {
            effects.write = Some(witness);
        }
        let wrapper = match self.publication_stream_effect {
            Some(
                PublicationStreamEffect::MissingCandidate(witness)
                | PublicationStreamEffect::ArtifactStream(witness),
            ) => Some(witness),
            Some(PublicationStreamEffect::InputAlias(witness))
                if effects.read.is_some() && effects.write.is_some() =>
            {
                Some(witness)
            }
            _ => None,
        };
        effects.stream_write = effects.stream_write.or(wrapper);
        effects
    }

    pub(crate) fn file_uses(&self, effect: FileEffect) -> Option<UsePage> {
        let paths = self.index.paths()?;
        if effect == FileEffect::Write
            && let Some((parameter, witness)) = self.publication_output
        {
            return Some(UsePage::bounded(
                1,
                std::iter::once(FileUse {
                    parameter: Some(parameter),
                    witness,
                }),
            ));
        }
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
