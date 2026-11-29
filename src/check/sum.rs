//! A sum value can be constructed only with the payload of its single chosen variant.
use super::{Analysis, Checker, Scope};
use crate::model::{Graph, Id, MAX_SUM_VARIANTS, Node, SumArm, Type};
use std::collections::BTreeSet;

pub(super) fn check_definition<'a>(
    graph: &'a Graph,
    id: Id,
    name: &'a str,
    variants: &[Id],
    known: &mut BTreeSet<&'a str>,
    analysis: &mut Analysis,
) {
    if name.trim().is_empty()
        || !known.insert(name)
        || !(1..=MAX_SUM_VARIANTS).contains(&variants.len())
    {
        analysis.error(
            "invalid_sum_type",
            id,
            "name a distinct sum with one to sixteen variants",
        );
    }
    let mut names = BTreeSet::new();
    for &variant in variants {
        if let Some(Node::SumVariant { name, payload }) = graph.nodes.get(&variant)
            && (name.trim().is_empty()
                || !names.insert(name)
                || !payload.is_none_or(|ty| ty.is_native_scalar() || matches!(ty, Type::Record(_))))
        {
            analysis.error(
                "invalid_sum_variant",
                variant,
                "use a distinct nonempty name and an optional scalar or record payload",
            );
        }
    }
}

impl Checker<'_> {
    pub(super) fn sum_value(
        &mut self,
        id: Id,
        sum: Id,
        variant: Id,
        payload: Option<Id>,
        scope: &Scope,
    ) -> Option<Type> {
        match (self.graph.sum_payload(sum, variant), payload) {
            (Some(Some(ty)), Some(value)) => self.expect(value, ty, scope),
            (Some(None), None) => {}
            _ => {
                self.analysis.error(
                    "invalid_sum_value",
                    id,
                    "select one variant of the sum and supply its declared payload",
                );
                return None;
            }
        }
        Some(Type::Sum(sum))
    }

    pub(super) fn match_sum(
        &mut self,
        id: Id,
        sum: Id,
        value: Id,
        returns: Type,
        arms: &[SumArm],
        scope: &Scope,
    ) -> Option<Type> {
        self.expect(value, Type::Sum(sum), scope);
        if !(returns.is_native_scalar() || matches!(returns, Type::Record(_) | Type::Sum(_))) {
            self.analysis.error(
                "invalid_match_result",
                id,
                "return an owned scalar, record or sum from each arm",
            );
        }
        let Some(variants) = self.graph.sum_variants(sum) else {
            self.analysis
                .error("invalid_sum_type", id, "match a declared sum");
            return None;
        };
        let mut remaining: BTreeSet<_> = variants.iter().copied().collect();
        for arm in arms {
            for variant in arm.variants() {
                if !remaining.remove(&variant) {
                    self.analysis.error(
                        "invalid_match_variant",
                        id,
                        format!("variant {variant} must belong to this sum and occur once"),
                    );
                }
            }
            if let Some(binding) = arm.binding {
                let Some(Some(ty)) = self.graph.sum_payload(sum, arm.variant) else {
                    self.analysis.error(
                        "invalid_match_binding",
                        binding,
                        "this variant does not carry a payload",
                    );
                    continue;
                };
                if !arm
                    .alternatives
                    .iter()
                    .all(|&variant| self.graph.sum_payload(sum, variant) == Some(Some(ty)))
                {
                    self.analysis.error(
                        "invalid_match_binding",
                        binding,
                        "all alternatives sharing a bound payload need the same type",
                    );
                    continue;
                }
                let mut local = scope.clone();
                self.check_read_parameter(binding, ty, "invalid_match_binding", &mut local);
                self.expect(arm.result, returns, &local);
            } else {
                self.expect(arm.result, returns, scope);
            }
        }
        if !remaining.is_empty() {
            self.analysis.error(
                "nonexhaustive_sum_match",
                id,
                format!("add results for variants {remaining:?}"),
            );
        }
        Some(returns)
    }
}
