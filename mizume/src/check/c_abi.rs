//! Validate C declarations, argument layouts, and the lifetime of borrowed resources.
use super::{Analysis, Binding, Checker, Scope, signature_matches};
use crate::{
    diagnostic::Diagnostic,
    digest::is_sha256,
    effects::EffectIndex,
    model::{
        ArchivePin, CAbiType, CArgument, CBufferResult, CLengthEncoding, CResourceBorrow,
        CSignature, CSignatureRef, Graph, Id, Literal, Membership, Node, Type, c_abi::valid_symbol,
    },
};
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct Declarations<'a> {
    graph: &'a Graph,
    memberships: &'a BTreeMap<Id, Membership>,
    symbols: BTreeSet<&'a str>,
}

impl<'a> Declarations<'a> {
    pub(super) fn new(graph: &'a Graph, memberships: &'a BTreeMap<Id, Membership>) -> Self {
        Self {
            graph,
            memberships,
            symbols: BTreeSet::new(),
        }
    }

    /// Check one C import, export, resource, or native archive in graph order.
    pub(super) fn check(&mut self, id: Id, node: &'a Node, analysis: &mut Analysis) {
        let graph = self.graph;
        let memberships = self.memberships;
        match node {
            Node::NativeArchive {
                name,
                sha256,
                targets,
            } => {
                if name.trim().is_empty() {
                    analysis.error(
                        "empty_name",
                        id,
                        "provide a nonempty display name for the archive",
                    );
                }
                match (sha256, targets) {
                    (Some(digest), None) => check_archive_digest(digest, id, analysis),
                    (None, Some(targets)) if !targets.is_empty() => {
                        for digest in targets.values() {
                            check_archive_digest(digest, id, analysis);
                        }
                    }
                    _ => analysis.error(
                        "invalid_native_archive_targets",
                        id,
                        "provide one sha256 or nonempty targets for a shared native archive",
                    ),
                }
            }
            Node::CExport {
                symbol,
                function,
                arity,
                signature,
                result,
                layout,
            } => {
                self.check_symbol(id, symbol, analysis, "use a distinct ASCII C symbol");
                let compatible = CSignatureRef::declared(
                    *arity,
                    signature.as_ref(),
                    result.as_ref(),
                    layout.as_ref(),
                )
                .is_some_and(|sig| {
                    sig.returns().graph_type().is_native_scalar()
                        && signature_matches(
                            graph,
                            *function,
                            sig.graph_returns(),
                            sig.params().map(|p| p.graph_type()),
                        )
                });
                if !memberships.get(function).is_some_and(|m| m.exported) || !compatible {
                    analysis.error(
                        "invalid_c_export",
                        id,
                        "provide an arity or C signature matching a module export and its result",
                    );
                }
                if let (Some(signature), Some(result)) = (signature, result)
                    && !c_buffer_result_matches(graph, signature, result)
                {
                    analysis.error(
                        "invalid_c_export_result",
                        id,
                        "map the C return value and distinct byte-parameter lengths to all fields of a compatible record",
                    );
                }
                if let (Some(signature), Some(layout)) = (signature, layout)
                    && !c_argument_layout_matches(
                        CSignatureRef::typed(signature, result.as_ref()),
                        None,
                        &layout.arguments,
                        layout.on_negative_length,
                    )
                {
                    analysis.error(
                        "invalid_c_argument_layout",
                        id,
                        "place each C argument component once and set a typed result for negative signed lengths",
                    );
                }
            }
            Node::CImport {
                symbol,
                signature,
                archive,
                result,
                non_null_empty,
                borrow,
                invalidates,
                layout,
            } => {
                self.check_symbol(id, symbol, analysis, "use a distinct ASCII C symbol");
                if !signature.returns.graph_type().is_native_scalar() {
                    analysis.error(
                        "invalid_c_import",
                        id,
                        "a C import needs an i32, u32, size or f64 return type",
                    );
                }
                if let Some(result) = result
                    && !c_buffer_result_matches(graph, signature, result)
                {
                    analysis.error(
                        "invalid_c_import_result",
                        id,
                        "map the C return value and distinct byte-parameter lengths to all fields of a compatible record",
                    );
                }
                let mut positions = BTreeSet::new();
                if !non_null_empty.iter().all(|&position| {
                    c_byte_parameter(signature, position) && positions.insert(position)
                }) {
                    analysis.error(
                        "invalid_c_empty_pointer_policy",
                        id,
                        "select distinct byte parameters for non-null addresses on empty input",
                    );
                }
                check_archive(graph, archive.as_ref(), id, analysis);
                let mut resources = BTreeSet::new();
                if !invalidates.iter().all(|id| {
                    resources.insert(id)
                        && matches!(graph.nodes.get(id), Some(Node::CResource { .. }))
                }) {
                    analysis.error(
                        "invalid_c_resource_invalidation",
                        id,
                        "select distinct declared resources that this C call can invalidate",
                    );
                }
                if let Some(borrow) = borrow
                    && (!matches!(
                        graph.nodes.get(&borrow.resource),
                        Some(Node::CResource { .. })
                    ) || match (borrow.argument, layout.is_some()) {
                        (Some(position), false) => position > signature.params.len(),
                        (None, true) => false,
                        _ => true,
                    } || archive.is_some())
                {
                    analysis.error(
                        "invalid_c_resource_borrow",
                        id,
                        "select a resource, place its argument in the natural or explicit order, and use the resource's archive",
                    );
                }
                if let Some(layout) = layout
                    && !c_argument_layout_matches(
                        CSignatureRef::typed(signature, result.as_ref()),
                        *borrow,
                        &layout.arguments,
                        layout.on_overflow,
                    )
                {
                    analysis.error(
                        "invalid_c_argument_layout",
                        id,
                        "place each C argument component once and set a typed overflow result for narrowed lengths passed by value",
                    );
                }
            }
            Node::CResource {
                c_tag,
                acquire_params,
                acquire_borrow,
                release_returns,
                require_release_result,
                release_retry,
                archive,
                ..
            } => {
                for symbol in node.native_symbols() {
                    self.check_symbol(
                        id,
                        symbol,
                        analysis,
                        "use distinct ASCII C symbols for acquisition, release and any fallback",
                    );
                }
                if !valid_symbol(c_tag)
                    || !acquire_params
                        .iter()
                        .all(|ty| ty.is_acquisition_parameter())
                    || release_returns.is_some_and(|ty| !ty.is_release_status())
                {
                    analysis.error(
                        "invalid_c_resource",
                        id,
                        "provide an opaque C struct tag or void, scalar or read-only byte acquisition parameters, and a void or integer release result",
                    );
                }
                if let Some(borrow) = acquire_borrow
                    && (borrow.resource == id
                        || !matches!(
                            graph.nodes.get(&borrow.resource),
                            Some(Node::CResource { .. })
                        )
                        || borrow
                            .argument
                            .is_some_and(|position| position > acquire_params.len()))
                {
                    analysis.error(
                        "invalid_c_acquire_borrow",
                        id,
                        "select a different declared parent resource and a valid logical argument position",
                    );
                }
                if *require_release_result && release_returns.is_none() {
                    analysis.error(
                        "invalid_c_resource",
                        id,
                        "declare a scalar result to require capture on release",
                    );
                }
                if let Some(retry) = release_retry
                    && (!release_returns
                        .is_some_and(|ty| ty.graph_type() == retry.retained_result.ty())
                        || retry
                            .fallback_returns
                            .is_some_and(|ty| !ty.is_release_status()))
                {
                    analysis.error(
                        "invalid_c_release_retry",
                        id,
                        "match a scalar release result and declare a void or scalar fallback",
                    );
                }
                check_archive(graph, archive.as_ref(), id, analysis);
            }
            _ => unreachable!("the structure walk selects the C declarations"),
        }
    }

    /// Report collisions with runtime symbols after the declaration walk.
    pub(super) fn finish(self, analysis: &mut Analysis) {
        let graph = self.graph;
        if let Some(symbol) = crate::native::VIEW_COMPARISON_SYMBOLS
            .iter()
            .find(|symbol| self.symbols.contains(**symbol))
            && let Some((&comparison, _)) = graph
                .nodes
                .iter()
                .find(|(_, node)| matches!(node, Node::ViewEqual { .. } | Node::ViewCompare { .. }))
        {
            analysis.error(
                "native_runtime_symbol_conflict",
                comparison,
                format!("byte view comparisons can use the native {symbol} symbol"),
            );
        }
        if let Some((operation, symbol)) = graph.nodes.iter().find_map(|(&id, node)| {
            crate::native::byte_memory_symbols(node)
                .iter()
                .find(|&&symbol| self.symbols.contains(symbol))
                .map(|symbol| (id, symbol))
        }) {
            analysis.error(
                "native_runtime_symbol_conflict",
                operation,
                format!("this byte operation can use the native {symbol} symbol"),
            );
        }
    }

    fn check_symbol(
        &mut self,
        id: Id,
        symbol: &'a str,
        analysis: &mut Analysis,
        message: &'static str,
    ) {
        if !valid_symbol(symbol) || !self.symbols.insert(symbol) {
            analysis.error("invalid_c_symbol", id, message);
        }
    }
}

fn c_byte_parameter(signature: &CSignature, index: usize) -> bool {
    signature
        .params
        .get(index)
        .is_some_and(|parameter| parameter.graph_type().is_borrowed_bytes())
}

fn c_buffer_result_matches(graph: &Graph, signature: &CSignature, result: &CBufferResult) -> bool {
    let Some(fields) = graph.record_fields(result.record) else {
        return false;
    };
    if graph.opaque_record_owner(result.record).is_some() {
        return false;
    }
    if result.lengths.is_empty() {
        return false;
    }
    let mut parameters = BTreeSet::new();
    let mut mapped = BTreeMap::from([(result.returned, signature.returns.graph_type())]);
    for length in &result.lengths {
        if !parameters.insert(length.parameter)
            || !c_byte_parameter(signature, length.parameter)
            || mapped.insert(length.field, Type::Size).is_some()
        {
            return false;
        }
    }
    fields.len() == mapped.len()
        && fields.iter().all(|field| {
            matches!(graph.nodes.get(field), Some(Node::RecordField { ty, .. })
                if mapped.get(field) == Some(ty))
        })
}

fn c_argument_layout_matches(
    signature: CSignatureRef<'_>,
    borrow: Option<CResourceBorrow>,
    arguments: &[CArgument],
    range_error: Option<Literal>,
) -> bool {
    let mut needed: BTreeSet<_> = signature
        .c_arguments(borrow, None)
        .iter()
        .copied()
        .collect();
    let mut narrows_length = false;
    for &argument in arguments {
        let role = match argument {
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::I32,
            } => {
                if signature.passes_length_by_reference(parameter) {
                    return false;
                }
                narrows_length = true;
                CArgument::Length {
                    parameter,
                    encoding: CLengthEncoding::Size,
                }
            }
            argument => argument,
        };
        if !needed.remove(&role) {
            return false;
        }
    }
    needed.is_empty()
        && match range_error {
            Some(value) => narrows_length && value.ty() == signature.returns().graph_type(),
            None => !narrows_length,
        }
}

fn check_archive_digest(sha: &str, id: Id, analysis: &mut Analysis) {
    if !is_sha256(sha) {
        analysis.error(
            "invalid_archive_digest",
            id,
            "use a lowercase SHA-256 digest for a static archive",
        );
    }
}

fn check_archive(graph: &Graph, archive: Option<&ArchivePin>, id: Id, analysis: &mut Analysis) {
    match archive {
        Some(ArchivePin::Digest(digest)) => check_archive_digest(digest, id, analysis),
        Some(ArchivePin::Shared { dependency })
            if !matches!(
                graph.nodes.get(dependency),
                Some(Node::NativeArchive { .. })
            ) =>
        {
            analysis.error(
                "invalid_native_archive_reference",
                id,
                "select a native archive declaration",
            );
        }
        _ => {}
    }
}

impl Checker<'_> {
    /// Check a WithCResource statement and its nested scopes.
    pub(super) fn with_c_resource(&mut self, statement: Id, node: &Node, scope: &mut Scope) {
        let Node::WithCResource {
            resource,
            acquire_scope,
            args,
            body,
            on_unavailable,
            release_result,
            on_release_retained,
        } = node
        else {
            unreachable!("the statement is an owned C resource scope");
        };
        match self.graph.nodes.get(resource) {
            Some(Node::CResource {
                acquire_params,
                acquire_borrow,
                release_returns,
                require_release_result,
                release_retry,
                ..
            }) => {
                self.c_arguments(statement, args, acquire_params, scope);
                self.c_resource_scope(statement, *acquire_borrow, *acquire_scope, scope);
                self.c_release_result(
                    statement,
                    *release_result,
                    *release_returns,
                    *require_release_result,
                    scope,
                );
                if on_release_retained.is_some() && release_retry.is_none() {
                    self.analysis.error("invalid_c_release_retry", statement,
                        "declare the resource's retained release result and fallback before providing a recovery block");
                }
            }
            _ => self.analysis.error(
                "invalid_c_resource",
                statement,
                "select a C resource declaration",
            ),
        }
        scope.resources.insert(statement, *resource);
        self.nested_block(*body, scope);
        if let Some(block) = on_release_retained {
            self.nested_block(*block, scope);
        }
        scope.resources.remove(&statement);
        self.nested_block(*on_unavailable, scope);
    }

    pub(super) fn call_c(
        &mut self,
        id: Id,
        import: Id,
        args: &[Id],
        resource_scope: Option<Id>,
        scope: &Scope,
    ) -> Option<Type> {
        let Some(Node::CImport {
            signature,
            result,
            borrow,
            invalidates,
            ..
        }) = self.graph.nodes.get(&import)
        else {
            self.analysis.error(
                "invalid_c_import",
                id,
                format!("expected a C import declaration at {import}"),
            );
            for &arg in args {
                self.expression(arg, scope);
            }
            return None;
        };
        self.c_resource_scope(id, *borrow, resource_scope, scope);
        self.check_resource_invalidation(id, scope, |resource| {
            invalidates.contains(&resource).then_some(id)
        });
        self.c_arguments(id, args, &signature.params, scope);
        Some(CSignatureRef::typed(signature, result.as_ref()).graph_returns())
    }

    fn c_resource_scope(
        &mut self,
        id: Id,
        borrow: Option<CResourceBorrow>,
        resource_scope: Option<Id>,
        scope: &Scope,
    ) {
        let compatible_scope = match (borrow, resource_scope) {
            (None, None) => true,
            (Some(borrow), Some(owner)) => scope.resources.get(&owner) == Some(&borrow.resource),
            _ => false,
        };
        if !compatible_scope {
            self.analysis.error(
                "invalid_c_resource_scope",
                id,
                "use the matching resource inside its active scope",
            );
        }
    }

    fn check_resource_invalidation(
        &mut self,
        id: Id,
        scope: &Scope,
        mut invalidates: impl FnMut(Id) -> Option<Id>,
    ) {
        for (&owner, &resource) in &scope.resources {
            if let Some(operation) = invalidates(resource) {
                let mut diagnostic = Diagnostic::new(
                    "active_c_resource_invalidated",
                    id,
                    "perform the invalidating call after the matching resource scope closes",
                );
                diagnostic.resource_invalidation = Some(crate::diagnostic::ResourceInvalidation {
                    resource,
                    scope: owner,
                    operation,
                });
                self.analysis.diagnostics.push(diagnostic);
            }
        }
    }

    fn c_arguments(&mut self, id: Id, args: &[Id], params: &[CAbiType], scope: &Scope) {
        if args.len() != params.len() {
            self.analysis.error(
                "arity_mismatch",
                id,
                format!("expected {} C arguments, got {}", params.len(), args.len()),
            );
        }
        for (index, &arg) in args.iter().enumerate() {
            if let Some(ty) = params.get(index) {
                self.expect(arg, ty.graph_type(), scope);
            } else {
                self.expression(arg, scope);
            }
        }
    }

    fn c_release_result(
        &mut self,
        at: Id,
        binding: Option<Id>,
        result: Option<CAbiType>,
        required: bool,
        scope: &Scope,
    ) {
        if let Some(binding) = binding {
            if !matches!(scope.bindings.get(&binding), Some(Binding::Scalar { ty, mutable: true })
                if result.is_some_and(|result| result.graph_type() == *ty))
            {
                self.analysis.error(
                    "invalid_c_release_result", at,
                    format!("binding {binding} must be an in-scope mutable local matching the scalar release result"),
                );
            }
        } else if required {
            self.analysis.error(
                "missing_c_release_result",
                at,
                "capture the required release result in a mutable local",
            );
        }
    }

    pub(super) fn check_indirect_invalidation(&mut self, id: Id, function: Id, scope: &Scope) {
        if !scope.resources.is_empty() {
            let effects = EffectIndex::of(self.graph, false);
            self.check_resource_invalidation(id, scope, |resource| {
                effects.resource_invalidation(function, resource)
            });
        }
    }
}
