//! Arguments are evaluated in stored order and bound to the selected formals.
use super::Id;
use serde::{Deserialize, Serialize};
use std::{borrow::Cow, collections::BTreeMap};

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(crate) enum CallArguments {
    Positional(Vec<Id>),
    Bound(Vec<CallBinding>),
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct CallBinding {
    pub(super) parameter: Id,
    pub(super) value: Id,
}

#[derive(Debug)]
pub(crate) struct CallInvocation<'a> {
    pub(crate) arguments: Cow<'a, [Id]>,
    evaluation: Vec<usize>,
}

impl CallArguments {
    pub(crate) fn len(&self) -> usize {
        match self {
            Self::Positional(args) => args.len(),
            Self::Bound(args) => args.len(),
        }
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub(crate) fn values(&self) -> impl Iterator<Item = Id> + '_ {
        let (positional, bindings): (&[Id], &[CallBinding]) = match self {
            Self::Positional(args) => (args, &[]),
            Self::Bound(args) => (&[], args),
        };
        positional
            .iter()
            .copied()
            .chain(bindings.iter().map(|binding| binding.value))
    }

    pub(super) fn try_map_values<E>(
        &self,
        mut map: impl FnMut(Id) -> Result<Id, E>,
    ) -> Result<Self, E> {
        match self {
            Self::Positional(values) => values
                .iter()
                .copied()
                .map(map)
                .collect::<Result<_, _>>()
                .map(Self::Positional),
            Self::Bound(bindings) => bindings
                .iter()
                .map(|binding| {
                    Ok(CallBinding {
                        parameter: binding.parameter,
                        value: map(binding.value)?,
                    })
                })
                .collect::<Result<_, _>>()
                .map(Self::Bound),
        }
    }

    /// Promote a legacy call using the callee declaration before it changes.
    pub(crate) fn bind_legacy(&self, parameters: &[Id]) -> Option<Self> {
        let Self::Positional(args) = self else {
            return None;
        };
        assert_eq!(args.len(), parameters.len(), "validated legacy invocation");
        Some(Self::Bound(
            parameters
                .iter()
                .zip(args)
                .map(|(&parameter, &value)| CallBinding { parameter, value })
                .collect(),
        ))
    }

    pub(crate) fn push(&mut self, parameter: Id, value: Id) {
        match self {
            Self::Positional(args) => args.push(value),
            Self::Bound(args) => args.push(CallBinding { parameter, value }),
        }
    }

    pub(crate) fn remap_formals(&mut self, replacements: &BTreeMap<Id, Id>) {
        if let Self::Bound(bindings) = self {
            for binding in bindings {
                if let Some(&parameter) = replacements.get(&binding.parameter) {
                    binding.parameter = parameter;
                }
            }
        }
    }

    /// Resolve evaluation slots against this callee's current formal order.
    pub(crate) fn invocation(&self, parameters: &[Id]) -> Option<CallInvocation<'_>> {
        match self {
            Self::Positional(args) => Some(CallInvocation {
                arguments: Cow::Borrowed(args),
                evaluation: Vec::new(),
            }),
            Self::Bound(_) => self.bound_invocation(parameters),
        }
    }

    pub(super) fn bound_invocation(&self, parameters: &[Id]) -> Option<CallInvocation<'static>> {
        let Self::Bound(bindings) = self else {
            return None;
        };
        if bindings.len() != parameters.len() {
            return None;
        }
        let mut index: BTreeMap<_, _> = parameters
            .iter()
            .copied()
            .enumerate()
            .map(|(slot, parameter)| (parameter, slot))
            .collect();
        let mut arguments = vec![Id(0); parameters.len()];
        let mut evaluation = Vec::with_capacity(parameters.len());
        for binding in bindings {
            let slot = index.remove(&binding.parameter)?;
            arguments[slot] = binding.value;
            evaluation.push(slot);
        }
        if evaluation.iter().copied().eq(0..evaluation.len()) {
            evaluation.clear();
        }
        Some(CallInvocation {
            arguments: Cow::Owned(arguments),
            evaluation,
        })
    }
}

impl CallInvocation<'_> {
    pub(crate) fn is_in_formal_order(&self) -> bool {
        self.evaluation.is_empty()
    }

    pub(crate) fn evaluate<T, E>(
        &self,
        mut evaluate: impl FnMut(Id) -> Result<T, E>,
    ) -> Result<Vec<T>, E> {
        if self.is_in_formal_order() {
            return self.arguments.iter().copied().map(evaluate).collect();
        }
        let mut values: Vec<_> = self.arguments.iter().map(|_| None).collect();
        for &slot in &self.evaluation {
            values[slot] = Some(evaluate(self.arguments[slot])?);
        }
        Ok(values
            .into_iter()
            .map(|value| value.expect("validated evaluation order"))
            .collect())
    }
}
