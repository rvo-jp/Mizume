//! Validate saved reference and result policies at their declared scope.
use super::{Analysis, byte_walk_state, field_projection, record_frame_input, signature_matches};
use crate::{
    digest::is_sha256,
    model::{
        ApprovedPostcondition, Graph, Id, Membership, Node, PredicatePin, RecordFrameSource, Type,
        predicate_arguments,
    },
};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

pub(super) struct ResultPolicies<'a> {
    graph: &'a Graph,
    memberships: Arc<BTreeMap<Id, Membership>>,
    predicate_pins: BTreeMap<Id, Option<PredicatePin>>,
    reference_policies: BTreeMap<Id, Id>,
}

impl<'a> ResultPolicies<'a> {
    pub(super) fn new(graph: &'a Graph) -> Self {
        Self {
            graph,
            memberships: graph.function_memberships(),
            predicate_pins: BTreeMap::new(),
            reference_policies: BTreeMap::new(),
        }
    }

    /// Check each requirement from this graph in ascending ID order so a
    /// duplicate policy cites the previous declaration. The node must come
    /// from `id` in this graph. A different node kind panics.
    pub(super) fn check(&mut self, id: Id, node: &Node, analysis: &mut Analysis) {
        let Node::Requirement {
            retained,
            targets,
            preserve_reference,
            preserve_result_from,
            postcondition,
            ..
        } = node
        else {
            unreachable!("result policies are declared by requirements");
        };
        let graph = self.graph;
        let memberships = &self.memberships;
        if preserve_result_from.is_some() || postcondition.is_some() {
            let result_type = |ty: Type| {
                (ty.is_native_scalar() || matches!(ty, Type::Record(_)))
                    && supports_proof_record_layout(graph, ty)
            };
            let supported_public_value_signature = |target| {
                memberships
                    .get(target)
                    .is_some_and(|member| member.exported)
                    && matches!(graph.nodes.get(target), Some(Node::Function { returns, params, .. })
                        if result_type(*returns) && params.iter().all(|param| matches!(
                            graph.nodes.get(param), Some(Node::Parameter { ty, .. }) if result_type(*ty))))
            };
            let public_function =
                targets.len() == 1 && supported_public_value_signature(&targets[0]);
            if let Some(reference) = preserve_result_from {
                let module = matches!(targets.as_slice(), [target]
                    if matches!(graph.nodes.get(target), Some(Node::Module { .. })));
                let byte_view_report = matches!(targets.as_slice(), [target]
                    if memberships.get(target).is_some_and(|member| member.exported)
                    && matches!(graph.nodes.get(target), Some(Node::Function { returns, .. })
                        if (matches!(returns, Type::I32 | Type::I64 | Type::Bool | Type::Size) || matches!(returns,
                            Type::Record(_) if supports_proof_record_layout(graph, *returns)))
                            && signature_matches(graph, *target, *returns, [Type::ByteView].into_iter())));
                let seeded_byte_walk = matches!(targets.as_slice(), [target]
                    if memberships.get(target).is_some_and(|member| member.exported)
                        && byte_walk_state(graph, *target).is_some_and(result_type));
                let public_byte_function = byte_view_report || seeded_byte_walk;
                let supported = if let Some(domain) = reference.domain() {
                    (public_function || byte_view_report)
                        && matches!(targets.as_slice(), [target]
                        if field_projection(graph, *target, domain.accept)
                            .is_some_and(|(_, ty)| ty == Type::Bool)
                        && domain.fields.iter().flatten().all(|&field|
                            field_projection(graph, *target, field)
                                .is_some_and(|(_, ty)| if public_function {
                                    ty.is_native_scalar()
                                } else {
                                    matches!(ty, Type::Bool | Type::I32)
                                })))
                } else if let Some(field) = reference.field() {
                    matches!(targets.as_slice(), [target]
                        if field_projection(graph, *target, field).is_some_and(|(_, ty)|
                            (public_function && ty.is_native_scalar())
                            || (byte_view_report && ty == Type::Size)
                            || (public_byte_function && matches!(ty, Type::I32 | Type::Bool))))
                } else {
                    module || public_function || public_byte_function
                };
                if !*retained || !crate::history::valid_oid(reference.commit()) || !supported {
                    analysis.error("invalid_result_equivalence", id,
                        "retain an exact approved Git commit and one module or supported public function: scalar or record values, an ordered byte walk, or a scalar or record projection from one read-only byte view. For a field, select a member of one public function’s return record");
                }
            }
            if let Some(condition) = postcondition {
                match condition.as_ref() {
                    ApprovedPostcondition::Predicate { commit, predicate } => {
                        let public_module = matches!(targets.as_slice(), [target]
                            if matches!(graph.nodes.get(target), Some(Node::Module { exports, .. })
                                if !exports.is_empty() && exports.iter().all(supported_public_value_signature)));
                        if !*retained
                            || !crate::history::valid_oid(commit)
                            || predicate.0 == 0
                            || !(public_function || public_module)
                        {
                            analysis.error("invalid_postcondition", id,
                                "retain one exact approval with a predicate and a supported public function or a nonempty module of supported public functions");
                        }
                    }
                    ApprovedPostcondition::Pinned {
                        pinned_predicate,
                        observes,
                    } => {
                        let rule = pinned_predicate.function;
                        let functions = node.requirement_targets(graph).expect("requirement node");
                        if !*retained || targets.len() != 1 || functions.is_empty() || !is_sha256(&pinned_predicate.sha256) {
                            analysis.error("invalid_postcondition", id,
                                "retain a pinned predicate on one public function or a module with public functions");
                        } else if let Some(message) = functions.iter().find_map(|target| {
                            if !supported_public_value_signature(target) {
                                return Some(format!("function {target} must have a supported public value signature"));
                            }
                            let Some(args) = predicate_arguments(graph, *target, observes) else {
                                return Some(format!("select existing parameters, roles, and record fields of function {target}"));
                            };
                            (!signature_matches(graph, rule, Type::Bool, args.into_iter().map(|arg| arg.ty)))
                                .then(|| format!("the pinned Boolean predicate must accept the observations of function {target} in order"))
                        }) {
                            analysis.error("invalid_postcondition", id, message);
                        } else if self.predicate_pins
                            .entry(rule)
                            .or_insert_with(|| PredicatePin::capture(graph, rule))
                            .as_ref()
                            != Some(pinned_predicate)
                        {
                            analysis.error("pinned_predicate_changed", id,
                                "the public predicate or a referenced declaration differs from the saved fingerprint");
                        }
                    }
                    ApprovedPostcondition::Determined(result) => {
                        let unique = result.determined_by.iter().collect::<BTreeSet<_>>();
                        let valid = public_function
                            && matches!(targets.as_slice(), [target]
                            if matches!(graph.nodes.get(target), Some(Node::Function { params, .. })
                                if unique.iter().all(|parameter| params.contains(parameter)))
                                && result.field.is_none_or(|field| {
                                    field_projection(graph, *target, field)
                                        .is_some_and(|(_, ty)| ty.is_native_scalar())
                                }));
                        if !*retained || !valid || unique.len() != result.determined_by.len() {
                            analysis.error("invalid_postcondition", id,
                                "retain a determination over distinct parameters and an optional scalar result field of one supported public function");
                        }
                    }
                    ApprovedPostcondition::KeepsFields { keeps_fields } => {
                        let functions = node.requirement_targets(graph).expect("requirement node");
                        let single_scope = matches!(targets.as_slice(), [target]
                            if !matches!(graph.nodes.get(target), Some(Node::Module { .. }))
                            || matches!(keeps_fields.from, RecordFrameSource::Role { .. }));
                        if !*retained || !single_scope || functions.is_empty() {
                            analysis.error("invalid_postcondition", id,
                                "retain a record frame on one public function or select the input record by role for a public module");
                        } else if let Some(function) = functions.iter().find(|target| {
                            !supported_public_value_signature(target)
                                || record_frame_input(graph, **target, keeps_fields).is_none()
                        }) {
                            analysis.error("invalid_postcondition", id,
                                format!("function {function} must receive the selected input record and return the same record with the declared exceptions"));
                        }
                    }
                }
            }
        }
        if *preserve_reference {
            let valid = *retained && !targets.is_empty() && targets.iter().all(|target| {
                memberships.get(target).is_some_and(|m| m.exported)
                    && matches!(graph.nodes.get(target), Some(Node::Function {
                        returns, params, ..
                    }) if returns.is_native_scalar() && params.iter().all(|param| matches!(graph.nodes.get(param),
                        Some(Node::Parameter { ty: Type::I32 | Type::Bool | Type::Size | Type::ByteView, .. }))))
            });
            if !valid {
                analysis.error("invalid_reference_policy", id,
                    "keep a retained reference policy on public functions that support native return examples");
            } else {
                for target in targets {
                    if let Some(prior) = self.reference_policies.insert(*target, id) {
                        analysis.error(
                            "duplicate_reference_policy",
                            id,
                            format!(
                                "public function {target} already has reference policy {prior}"
                            ),
                        );
                    }
                }
            }
        }
    }
}

fn supports_proof_record_layout(graph: &Graph, ty: Type) -> bool {
    let mut pending = vec![ty];
    let mut seen = BTreeSet::new();
    while let Some(ty) = pending.pop() {
        match ty {
            // The proof surface uses only scalar and record values.
            Type::Sum(_) => return false,
            Type::Record(record) if seen.insert(record) => {
                if graph.opaque_record_owner(record).is_some() {
                    return false;
                }
                for field in graph.record_fields(record).into_iter().flatten() {
                    if let Some(Node::RecordField {
                        ty: ty @ (Type::Record(_) | Type::Sum(_)),
                        ..
                    }) = graph.nodes.get(field)
                    {
                        pending.push(*ty);
                    }
                }
            }
            _ => {}
        }
    }
    true
}
