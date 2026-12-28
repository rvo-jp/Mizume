//! Validate bounded folds, their row scopes, and callback processing.
use super::{Binding, Checker, Scope};
use crate::model::{
    BYTE_LIMIT, BinaryLayouts, BlockInput, BlockShape, FoldDestination, FoldInput, FoldSource,
    Graph, Id, LineIndexKind, Node, PairedLineOrder, PairedLineOutcome, Type,
};
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

/// Return the first operation or recursive reference outside the total value subset.
pub(super) fn unsupported(graph: &Graph, root: Id) -> Option<Id> {
    let mut complete = BTreeMap::new();
    let mut pending = vec![(root, false)];
    while let Some((id, finish)) = pending.pop() {
        if finish {
            complete.insert(id, true);
            continue;
        }
        match complete.entry(id) {
            Entry::Occupied(entry) if !entry.get() => return Some(id),
            Entry::Occupied(_) => continue,
            Entry::Vacant(entry) => {
                entry.insert(false);
            }
        }
        let Some(node) = graph.nodes.get(&id) else {
            return Some(id);
        };
        match node {
            Node::Function { .. }
            | Node::Block { .. }
            | Node::Parameter { .. }
            | Node::Let { .. }
            | Node::Set { .. }
            | Node::Discard { .. }
            | Node::If { .. }
            | Node::IfValue { .. }
            | Node::IntegerDivision { .. }
            | Node::StoreElement { status: Some(_), .. }
            | Node::LoadElement { otherwise: Some(_), .. }
            | Node::ArrayLen { .. }
            | Node::ArrayBorrow { .. }
            | Node::ForRange { .. }
            | Node::Read { .. }
            | Node::Binary { .. }
            | Node::I32 { .. }
            | Node::I64 { .. }
            | Node::Bool { .. }
            | Node::Size { .. }
            | Node::SizeLowI32 { .. }
            | Node::SizeFromU32 { .. }
            | Node::I64FromSizeBits { .. }
            | Node::SizeFromI64Bits { .. }
            | Node::ByteViewLiteral { .. }
            | Node::ViewLen { .. }
            | Node::ViewSlice { .. }
            | Node::ViewByte { .. }
            | Node::ViewU32Le { .. }
            | Node::ViewWord { .. }
            | Node::ViewFind { .. }
            | Node::ViewFindWhere { .. }
            | Node::ViewTrimWhere { .. }
            | Node::FoldView { .. }
            | Node::ViewEqual { .. }
            | Node::ViewCompare { .. }
            | Node::LineIndexFlag { .. }
            | Node::I32Table { .. }
            | Node::Choose { .. }
            | Node::ChoiceIs { .. }
            | Node::ChoiceCode { .. }
            | Node::ChoiceFromCode { .. }
            | Node::SumValue { .. }
            | Node::MatchSum { .. }
            | Node::RecordValue { .. }
            | Node::RecordUpdate { .. }
            | Node::RecordGet { .. }
            | Node::ProjectRecord { .. }
            | Node::ReadBinaryRecord { .. }
            | Node::BinaryRecordWidth { .. }
            // A reachable Hole still prevents native generation.
            | Node::Hole { .. } => {}
            Node::Array { .. } if node.is_fixed_inline_array() => {}
            Node::Call { function, .. } => {
                pending.push((id, true));
                pending.push((*function, false));
                node.children(|node, _| pending.push((node, false)));
                continue;
            }
            _ => return Some(id),
        }
        pending.push((id, true));
        node.children(|node, _| pending.push((node, false)));
    }
    None
}

fn valid_rejection_binding(scope: &Scope, status: Option<Id>, observed: Id, state: Type) -> bool {
    status != Some(observed)
        && matches!(scope.bindings.get(&observed), Some(Binding::Scalar { ty, mutable: true }) if *ty == state)
}

impl Checker<'_> {
    fn block_input_type(&mut self, id: Id, block: &BlockInput, scope: &Scope) -> Option<Type> {
        let (width, prefix, ty) = match block.shape() {
            Some(BlockShape::Fixed { width, prefix }) => (width, prefix, Type::ByteView),
            Some(BlockShape::Requested(request)) => (request.fragment_bytes, None, Type::ByteView),
            Some(BlockShape::Framed {
                layout,
                decode: true,
            }) => {
                let layouts = self.binary_layout(id, layout, scope, false)?;
                (
                    layouts.max_frame_width(),
                    None,
                    Type::Record(layouts.record()),
                )
            }
            Some(BlockShape::Framed {
                layout,
                decode: false,
            }) => {
                let layouts = match BinaryLayouts::resolve(self.graph, layout) {
                    Ok(layouts) => layouts,
                    Err(message) => {
                        self.analysis
                            .error("invalid_binary_record_layout", id, message);
                        return None;
                    }
                };
                (layouts.max_frame_width(), None, Type::ByteView)
            }
            None => {
                self.analysis.error("invalid_block_input", id,
                    "select a fixed width, a state-based request, or a binary layout; only a binary layout can decode records");
                return None;
            }
        };
        if [Some(width), prefix]
            .into_iter()
            .flatten()
            .any(|size| !(1..=BYTE_LIMIT).contains(&(size as usize)))
        {
            self.analysis.error(
                "invalid_block_width",
                id,
                format!("give each block width a capacity from 1 to {BYTE_LIMIT} bytes"),
            );
        }
        Some(ty)
    }

    fn file_validation(
        &mut self,
        fold_byte: Id,
        validation: &crate::model::FileValidation,
        outer: &Scope,
    ) {
        if let Some(enabled) = validation.enabled {
            self.expect(enabled, Type::Bool, outer);
        }
        let Node::Parameter { ref name, ty, .. } = self.graph.nodes[&validation.state] else {
            unreachable!("the validation binding has the parameter role");
        };
        self.name(validation.state, name);
        if !ty.is_native_scalar() && !matches!(ty, Type::Record(_)) {
            self.analysis.error(
                "invalid_validation_state",
                validation.state,
                "file validation uses a scalar or a record",
            );
        }
        let mut scope = Scope::new(outer.module);
        self.expect(validation.initial, ty, &scope);
        scope
            .bindings
            .insert(validation.state, Binding::Scalar { ty, mutable: false });
        scope.bindings.insert(
            fold_byte,
            Binding::Scalar {
                ty: Type::I32,
                mutable: false,
            },
        );
        self.expect(validation.update, ty, &scope);
        scope.bindings.remove(&fold_byte);
        self.expect(validation.accept, Type::Bool, &scope);
        if let Some(reject) = validation.reject_when {
            self.expect(reject, Type::Bool, &scope);
        }
        for expression in [
            Some(validation.initial),
            Some(validation.update),
            Some(validation.accept),
            validation.reject_when,
        ]
        .into_iter()
        .flatten()
        {
            if let Some(witness) = unsupported(self.graph, expression) {
                self.analysis.error(
                    "invalid_file_validation",
                    witness,
                    "file validation requires total expressions without external effects",
                );
            }
        }
    }

    fn fold_scope(
        &mut self,
        state: Id,
        state_ty: Type,
        input: Id,
        input_ty: Type,
        scope: &Scope,
    ) -> Scope {
        let mut update_scope = Scope::new(scope.module);
        if !state_ty.is_native_scalar() && !matches!(state_ty, Type::Record(_)) {
            self.analysis.error(
                "invalid_fold_binding",
                state,
                "the state of a fold is a scalar or a record",
            );
        }
        self.check_read_parameter(state, state_ty, "invalid_fold_binding", &mut update_scope);
        self.check_read_parameter(input, input_ty, "invalid_fold_binding", &mut update_scope);
        update_scope
    }

    fn check_fold_limits(&mut self, fold: Id, status: Option<Id>, capacity: u32, scope: &Scope) {
        if let Some(binding) = status
            && !matches!(
                scope.bindings.get(&binding),
                Some(Binding::Scalar {
                    ty: Type::I32,
                    mutable: true
                })
            )
        {
            self.analysis.error(
                "invalid_fold_status",
                fold,
                "a file fold status needs an in-scope mutable i32 binding",
            );
        }
        if capacity == 0 || capacity as usize > BYTE_LIMIT {
            self.analysis.error(
                "invalid_fold_buffer_limit",
                fold,
                format!("give an input buffer capacity from 1 to {BYTE_LIMIT} bytes"),
            );
        }
    }

    fn check_fold_destination(
        &mut self,
        id: Id,
        target: Option<FoldDestination>,
        code: &'static str,
        scope: &Scope,
    ) {
        match target {
            Some(FoldDestination::Path { expression, .. }) => {
                self.expect(expression, Type::Path, scope)
            }
            Some(FoldDestination::Artifact(artifact)) => {
                self.expect_artifact_writer(id, artifact, scope);
            }
            Some(FoldDestination::Candidate | FoldDestination::Stdout) => {}
            None => {
                self.analysis
                    .error(code, id, "choose exactly one supported output destination")
            }
        }
    }

    fn check_stdout_used(
        &mut self,
        id: Id,
        stdout_on_dash: bool,
        stdout_used: Option<Id>,
        rejected_state: Option<Id>,
        scope: &Scope,
    ) {
        if let Some(binding) = stdout_used
            && (!stdout_on_dash
                || rejected_state == Some(binding)
                || !matches!(
                    scope.bindings.get(&binding),
                    Some(Binding::Scalar {
                        ty: Type::Bool,
                        mutable: true
                    })
                ))
        {
            self.analysis.error(
                "invalid_stdout_used",
                id,
                "use a separate mutable bool binding when stdout_on_dash is enabled",
            );
        }
    }

    pub(super) fn bind_line_index(&mut self, id: Id, kind: LineIndexKind, scope: &mut Scope) {
        let Node::LineIndexBinding { name } = &self.graph.nodes[&id] else {
            unreachable!("an index binding has a validated containment role");
        };
        self.name(id, name);
        scope.bindings.insert(id, Binding::LineIndex(kind));
    }

    fn check_line_captures(
        &mut self,
        captures: &[crate::model::LineCapture],
        scope: &Scope,
        update_scope: &mut Scope,
    ) {
        for capture in captures {
            let Node::Parameter { name, ty, .. } = &self.graph.nodes[&capture.binding] else {
                unreachable!("a capture has the parameter role");
            };
            self.name(capture.binding, name);
            let allowed = ty.is_native_scalar() || matches!(ty, Type::Record(_) | Type::ByteView);
            let borrowed = match (*ty, scope.bindings.get(&capture.from)) {
                (Type::LineIndexView(expected), Some(Binding::LineIndex(actual)))
                    if expected == *actual =>
                {
                    Binding::LineIndex(expected)
                }
                (expected, Some(Binding::Scalar { ty: actual, .. }))
                    if allowed && expected == *actual =>
                {
                    Binding::Scalar {
                        ty: expected,
                        mutable: false,
                    }
                }
                _ => {
                    self.analysis.error(
                        "invalid_line_capture",
                        capture.binding,
                        "capture an in-scope scalar, record, byte view, or line index of the same type",
                    );
                    continue;
                }
            };
            update_scope.bindings.insert(capture.binding, borrowed);
        }
    }

    fn check_line_history(&mut self, previous: &crate::model::LinePrevious, scope: &mut Scope) {
        self.check_read_parameter(
            previous.binding,
            Type::ByteView,
            "invalid_line_binding",
            scope,
        );
        self.check_read_parameter(previous.present, Type::Bool, "invalid_line_binding", scope);
    }

    fn check_line_projection(
        &mut self,
        line: Id,
        projection: &crate::model::LineProjection,
        row: &mut Scope,
    ) {
        let Node::Parameter {
            ty: ty @ Type::BorrowedRecord(_),
            ..
        } = self.graph.nodes[&projection.binding]
        else {
            self.analysis.error(
                "invalid_line_projection",
                projection.binding,
                "a row projection binds a borrowed record",
            );
            return;
        };
        self.check_output_value(projection.value, ty, row);
        if !self.view_derives_from(projection.value, line) {
            self.analysis.error(
                "invalid_line_projection_origin",
                projection.value,
                "a row projection must borrow from the current line",
            );
        }
        self.check_read_parameter(projection.binding, ty, "invalid_line_projection", row);
    }

    fn check_paired_order(&mut self, id: Id, order: &PairedLineOrder, scope: &mut Scope) {
        let key_type = order.key_type(self.graph);
        if key_type.is_none() || self.graph.owned_variant(order.sum).is_some() {
            self.analysis.error(
                "invalid_paired_line_key",
                id,
                "select a key sum variant with an i32, i64, or size payload and value-only alternatives",
            );
        }
        let mut key_scope = Scope::new(scope.module);
        self.check_read_parameter(
            order.row,
            Type::ByteView,
            "invalid_paired_line_key",
            &mut key_scope,
        );
        self.expect(order.key, Type::Sum(order.sum), &key_scope);
        if let Some(witness) = unsupported(self.graph, order.key) {
            self.analysis.error(
                "invalid_paired_line_key",
                witness,
                "a key expression must terminate without external effects",
            );
        }
        for binding in [order.left_selected, order.right_selected] {
            self.check_read_parameter(binding, Type::Bool, "invalid_paired_line_selection", scope);
        }
        if let (Some(binding), Some(ty)) = (order.selected_key, key_type) {
            self.check_read_parameter(binding, ty, "invalid_paired_line_selection", scope);
        }
    }

    fn check_paired_outcome(
        &mut self,
        id: Id,
        outcome: &PairedLineOutcome,
        state: Type,
        ordered: bool,
        scope: &Scope,
    ) {
        let sum = outcome.sum;
        let mut used = BTreeSet::from([outcome.complete, outcome.failed]);
        if used.len() != 2
            || self.graph.sum_payload(sum, outcome.complete) != Some(Some(state))
            || self.graph.sum_payload(sum, outcome.failed) != Some(Some(Type::I32))
            || self.graph.owned_variant(sum).is_some()
        {
            self.analysis.error(
                "invalid_paired_line_outcome",
                id,
                "select distinct value-only result variants for the state and i32 failure status",
            );
        }
        if let Some(error) = &outcome.key_error {
            let distinct = error
                .variants()
                .into_iter()
                .all(|variant| used.insert(variant));
            if let Some(record) = error.record(self.graph, sum)
                && ordered
                && distinct
            {
                self.can_access_record(id, record, scope);
            } else {
                self.analysis.error(
                    "invalid_paired_key_outcome",
                    id,
                    "use an ordered fold and three distinct variants with the same bool-side and size-ordinal record payload",
                );
            }
        }
    }

    fn check_paired_projection(
        &mut self,
        input: &crate::model::PairedLineInput,
        state: Id,
        row: &mut Scope,
    ) {
        let Some(projection) = &input.projection else {
            return;
        };
        if input.previous.is_none() {
            self.analysis.error("invalid_paired_projection", projection.binding,
                "supply a previous row binding so its storage remains valid while using a projection");
        }
        let Node::Parameter {
            ty: ty @ Type::BorrowedRecord(_),
            ..
        } = self.graph.nodes[&projection.binding]
        else {
            self.analysis.error(
                "invalid_paired_projection",
                projection.binding,
                "a row projection binds a borrowed record",
            );
            return;
        };
        let mut available = Scope::new(row.module);
        for binding in [
            Some(input.binding),
            Some(state),
            Some(input.present),
            input.terminated,
        ]
        .into_iter()
        .flatten()
        {
            if let Some(value) = row.bindings.get(&binding) {
                available.bindings.insert(binding, *value);
            }
        }
        self.check_output_value(projection.value, ty, &available);
        available
            .bindings
            .retain(|binding, _| *binding == input.binding);
        self.check_output_value(projection.absent, ty, &available);
        for value in [projection.value, projection.absent] {
            if !self.view_derives_from(value, input.binding) {
                self.analysis.error(
                    "invalid_line_projection_origin",
                    value,
                    "a row projection must borrow from this side's current row",
                );
            }
        }
        self.check_read_parameter(projection.binding, ty, "invalid_paired_projection", row);
        if let Some(previous) = projection.previous {
            self.check_read_parameter(previous, ty, "invalid_paired_projection", row);
        }
    }

    fn check_line_boundary(
        &mut self,
        fold: Id,
        boundary: &crate::model::LineBoundary,
        fold_state: Type,
        outer: &Scope,
        row: &mut Scope,
    ) {
        let Node::Parameter { ty: state, .. } = self.graph.nodes[&boundary.state] else {
            unreachable!("the boundary binding has the parameter role");
        };
        let offset_is_size = matches!(
            self.graph.nodes.get(&boundary.offset),
            Some(Node::RecordField { ty: Type::Size, .. })
        );
        if let Type::Record(record) = state
            && offset_is_size
            && self
                .graph
                .record_fields(record)
                .is_some_and(|fields| fields.contains(&boundary.offset))
        {
            self.can_access_record(fold, record, outer);
        } else {
            self.analysis.error(
                "invalid_line_boundary",
                fold,
                "use a boundary record containing the selected size offset field",
            );
        }
        self.check_fold_update(fold, boundary.initial, state, outer);
        let mut local =
            self.fold_scope(boundary.state, state, boundary.chunk, Type::ByteView, outer);
        if let Some(binding) = boundary.fold_state {
            self.check_read_parameter(binding, fold_state, "invalid_line_binding", &mut local);
        }
        self.check_fold_update(fold, boundary.update, state, &local);
        if let Some(binding) = boundary.observed {
            self.check_read_parameter(binding, state, "invalid_line_binding", row);
        }
    }

    fn check_fold_update(&mut self, fold: Id, update: Id, state_ty: Type, scope: &Scope) {
        self.expect(update, state_ty, scope);
        if let Some(witness) = unsupported(self.graph, update) {
            self.analysis.error(
                "invalid_fold_update",
                witness,
                format!("fold {fold} requires a total value update without external effects"),
            );
        }
    }

    fn check_fold_stop(&mut self, fold: Id, stop: Id, scope: &Scope) {
        self.expect(stop, Type::Bool, scope);
        if let Some(witness) = unsupported(self.graph, stop) {
            self.analysis.error(
                "invalid_fold_stop",
                witness,
                format!(
                    "file fold {fold} requires a total stop condition without external effects"
                ),
            );
        }
    }

    fn check_output_value(&mut self, expression: Id, ty: Type, scope: &Scope) {
        self.expect(expression, ty, scope);
        if let Some(witness) = unsupported(self.graph, expression) {
            self.analysis.error(
                "invalid_output_condition",
                witness,
                "file output values require a total expression without external effects",
            );
        }
    }

    fn check_line_parts(
        &mut self,
        fold: Id,
        parts: &[crate::model::LinePart],
        overlaps_projection: bool,
        scope: &Scope,
    ) {
        use crate::model::{LINE_PART_LIMIT, LINE_REPLACEMENT_LIMIT, LinePart};

        let mut literal_bytes = 0usize;
        for part in parts {
            if let Some(condition) = part.condition() {
                self.check_output_value(condition, Type::Bool, scope);
            }
            match *part {
                LinePart::View { value, .. } => {
                    self.check_output_value(value, Type::ByteView, scope)
                }
                LinePart::Decimal { value, .. } => {
                    self.check_output_value(value, Type::Size, scope)
                }
                LinePart::SignedDecimal { value, .. } => {
                    self.check_output_value(value, Type::I64, scope)
                }
                LinePart::Literal { ref bytes, .. } => {
                    literal_bytes = literal_bytes.saturating_add(bytes.len())
                }
            }
        }
        if parts.len() > LINE_PART_LIMIT
            || literal_bytes > LINE_REPLACEMENT_LIMIT
            || overlaps_projection
        {
            self.analysis.error("invalid_line_parts", fold,
                format!("use up to {LINE_PART_LIMIT} parts and {LINE_REPLACEMENT_LIMIT} literal bytes, without another range or splice"));
        }
    }

    fn check_copy_patch(
        &mut self,
        fold: Id,
        edge: &str,
        patch: &[crate::model::FileWordPatch],
        scope: &Scope,
    ) {
        let diagnostic = if edge == "prefix" {
            "invalid_block_prefix_patch"
        } else {
            "invalid_block_suffix_patch"
        };
        let mut ranges: Vec<_> = patch
            .iter()
            .map(|field| (u64::from(field.offset), field.end()))
            .collect();
        ranges.sort_unstable();
        let mut previous_end = 0;
        for (start, end) in ranges {
            if start < previous_end || end > BYTE_LIMIT as u64 {
                self.analysis.error(
                    diagnostic,
                    fold,
                    format!(
                        "{edge} word ranges must be disjoint and fit inside the byte buffer limit"
                    ),
                );
                break;
            }
            previous_end = end;
        }
        for field in patch {
            self.check_output_value(field.value, Type::Size, scope);
            if let Some(when) = field.when {
                self.check_output_value(when, Type::Bool, scope);
            }
        }
    }

    fn check_emissions(
        &mut self,
        fold: Id,
        emissions: &[crate::model::FileEmission],
        scope: &Scope,
    ) {
        if emissions.len() > BYTE_LIMIT {
            self.analysis.error(
                "invalid_fold_output",
                fold,
                "a file fold emission list exceeds the byte buffer limit",
            );
        }
        for emission in emissions {
            self.expect(emission.value, Type::I32, scope);
            if let Some(condition) = emission.when {
                self.expect(condition, Type::Bool, scope);
            }
            for expression in [Some(emission.value), emission.when].into_iter().flatten() {
                if let Some(witness) = unsupported(self.graph, expression) {
                    self.analysis.error(
                        "invalid_file_emission",
                        witness,
                        format!(
                            "file fold {fold} emits only total values without external effects"
                        ),
                    );
                }
            }
        }
    }

    /// The expression walker selects a fold or the corresponding line-index lookup.
    pub(super) fn fold_expression(&mut self, id: Id, scope: &Scope) -> Option<Type> {
        match &self.graph.nodes[&id] {
            Node::FoldView {
                view,
                initial,
                state,
                byte,
                update,
            } => {
                self.expect(*view, Type::ByteView, scope);
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                self.expect(*initial, state_ty, scope);
                let update_scope = self.fold_scope(*state, state_ty, *byte, Type::I32, scope);
                self.check_fold_update(id, *update, state_ty, &update_scope);
                Some(state_ty)
            }
            Node::LineIndexFlag { index, key } => {
                match scope.bindings.get(index) {
                    Some(Binding::LineIndex(LineIndexKind::Flag)) => {}
                    Some(Binding::LineIndex(LineIndexKind::Bytes)) => self.analysis.error(
                        "invalid_line_index_lookup",
                        id,
                        "look up a flag in a flag index",
                    ),
                    _ => self.out_of_scope(id, *index),
                }
                self.expect(*key, Type::ByteView, scope);
                Some(Type::I32)
            }
            node @ Node::FoldFile {
                initial,
                state,
                update,
                max_buffer_bytes,
                status,
                until,
                output,
                ..
            } => {
                match FoldSource::selected(node) {
                    Some(FoldSource::Path { path, .. }) => self.expect(path, Type::Path, scope),
                    Some(FoldSource::Range(range)) => self.check_file_range(id, range, scope),
                    None => {
                        self.analysis.error(
                            "invalid_fold_source", id,
                            "choose a path or a range of an open input; only a path can route to standard input",
                        );
                        return None;
                    }
                }
                let (input, input_ty, line, block) = match FoldInput::selected(node) {
                    Some(FoldInput::Byte(byte)) => (byte, Type::I32, None, None),
                    Some(FoldInput::Line(line)) => {
                        if line.max_bytes as usize > BYTE_LIMIT {
                            self.analysis
                                .error("invalid_line_fold", id, "use a bounded line view");
                        }
                        (line.binding, Type::ByteView, Some(line), None)
                    }
                    Some(FoldInput::Block(block)) => (
                        block.binding,
                        self.block_input_type(id, block, scope)?,
                        None,
                        Some(block),
                    ),
                    None => {
                        self.analysis.error(
                            "invalid_fold_input",
                            id,
                            "select one fold input: a byte, a bounded line, or a block",
                        );
                        return None;
                    }
                };
                self.check_fold_limits(id, *status, *max_buffer_bytes, scope);
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                self.expect(*initial, state_ty, scope);
                let mut update_scope = self.fold_scope(*state, state_ty, input, input_ty, scope);
                if let Some(line) = line {
                    self.check_line_captures(&line.captures, scope, &mut update_scope);
                    if let Some(binding) = line.terminated {
                        self.check_read_parameter(
                            binding,
                            Type::Bool,
                            "invalid_line_binding",
                            &mut update_scope,
                        );
                    }
                    if let Some(projection) = &line.projection {
                        self.check_line_projection(input, projection, &mut update_scope);
                    }
                    if let Some(ordinal) = line.ordinal {
                        self.check_read_parameter(
                            ordinal,
                            Type::Size,
                            "invalid_line_binding",
                            &mut update_scope,
                        );
                    }
                    if let Some(previous) = &line.previous {
                        self.check_line_history(previous, &mut update_scope);
                    }
                    if let Some(boundary) = &line.boundary {
                        self.check_line_boundary(id, boundary, state_ty, scope, &mut update_scope);
                    }
                    if let Some(capture) = &line.index_capture {
                        let kind = match scope.bindings.get(&capture.from) {
                            Some(Binding::LineIndex(kind)) => *kind,
                            _ => {
                                self.out_of_scope(capture.binding, capture.from);
                                LineIndexKind::Flag
                            }
                        };
                        self.bind_line_index(capture.binding, kind, &mut update_scope);
                        if let Some(probe) = &capture.probe {
                            if kind != LineIndexKind::Bytes {
                                self.analysis.error(
                                    "invalid_line_index_lookup",
                                    probe.key,
                                    "borrow a copied value from a byte payload index",
                                );
                            }
                            if let Some(when) = probe.when {
                                self.check_output_value(when, Type::Bool, &update_scope);
                            }
                            self.check_output_value(probe.key, Type::ByteView, &update_scope);
                            self.check_read_parameter(
                                probe.present,
                                Type::Bool,
                                "invalid_line_index_binding",
                                &mut update_scope,
                            );
                            self.check_read_parameter(
                                probe.value,
                                Type::ByteView,
                                "invalid_line_index_binding",
                                &mut update_scope,
                            );
                        }
                    }
                    if let Some(collection) = &line.collect_index {
                        if scope.index_build != Some(id)
                            || output.is_some()
                            || until.is_some()
                            || status.is_none()
                        {
                            self.analysis.error(
                                "invalid_line_index_build",
                                id,
                                "collect keys only while constructing this scoped line index",
                            );
                        }
                        if !(1..=crate::model::LINE_INDEX_LIMIT).contains(&collection.max_entries)
                            || !(1..=BYTE_LIMIT).contains(&(collection.max_key_bytes as usize))
                        {
                            self.analysis.error(
                                "invalid_line_index_capacity",
                                id,
                                "give both index entries and copied key bytes a positive bounded capacity",
                            );
                        }
                        if collection.flag.is_some() == collection.payload.is_some() {
                            self.analysis.error(
                                "invalid_line_index_collection",
                                id,
                                "collect exactly one of a boolean flag and a bounded byte payload",
                            );
                        }
                        if let Some(flag) = collection.flag {
                            self.check_output_value(flag, Type::Bool, &update_scope);
                        }
                        if let Some(payload) = &collection.payload
                            && !(1..=BYTE_LIMIT).contains(&(payload.max_bytes as usize))
                        {
                            self.analysis.error(
                                "invalid_line_index_capacity",
                                id,
                                "give copied payload bytes a positive bounded capacity",
                            );
                        }
                        let copied = std::iter::once((collection.key, "key")).chain(
                            collection
                                .payload
                                .iter()
                                .map(|payload| (payload.value, "value")),
                        );
                        for (view, name) in copied {
                            self.check_output_value(view, Type::ByteView, &update_scope);
                            if !self.view_derives_from(view, line.binding)
                                && !line.projection.as_ref().is_some_and(|projection| {
                                    self.view_derives_from(view, projection.binding)
                                })
                            {
                                self.analysis.error(
                                    "invalid_line_index_origin",
                                    view,
                                    format!("copy the index {name} from the row being collected"),
                                );
                            }
                        }
                        for condition in [collection.when, collection.reject_when]
                            .into_iter()
                            .flatten()
                        {
                            self.check_output_value(condition, Type::Bool, &update_scope);
                        }
                        if let Some(accept) = collection.accept {
                            let mut end = Scope::new(scope.module);
                            self.check_read_parameter(
                                *state,
                                state_ty,
                                "invalid_fold_state",
                                &mut end,
                            );
                            self.check_line_captures(&line.captures, scope, &mut end);
                            self.check_output_value(accept, Type::Bool, &end);
                        }
                        if let Some(observed) = collection.rejected_state
                            && !valid_rejection_binding(scope, *status, observed, state_ty)
                        {
                            self.analysis.error(
                                "invalid_rejected_state",
                                observed,
                                "capture a rejected index row in a separate mutable fold-state binding",
                            );
                        }
                    }
                }
                let request = block.as_ref().and_then(|block| match block.shape() {
                    Some(BlockShape::Requested(request)) => Some(request),
                    _ => None,
                });
                if let Some(request) = request {
                    let mut request_scope = update_scope.clone();
                    request_scope.bindings.remove(&input);
                    self.check_fold_update(id, request.bytes, Type::Size, &request_scope);
                    self.check_read_parameter(
                        request.complete,
                        Type::Bool,
                        "invalid_block_completion",
                        &mut update_scope,
                    );
                }
                let probe = line
                    .as_ref()
                    .and_then(|line| line.index_capture.as_ref()?.probe.as_ref());
                let row_bindings = [
                    Some(input),
                    request.map(|request| request.complete),
                    line.as_ref().and_then(|line| line.terminated),
                    line.as_ref().and_then(|line| line.ordinal),
                    line.as_ref()
                        .and_then(|line| Some(line.projection.as_ref()?.binding)),
                    line.as_ref()
                        .and_then(|line| line.boundary.as_ref()?.observed),
                    line.as_ref()
                        .and_then(|line| Some(line.previous.as_ref()?.binding)),
                    line.as_ref()
                        .and_then(|line| Some(line.previous.as_ref()?.present)),
                    probe.map(|probe| probe.present),
                    probe.map(|probe| probe.value),
                ];
                self.check_fold_update(id, *update, state_ty, &update_scope);
                if let Some(output) = output {
                    if let Some(condition) = output.stdout_when {
                        if line.is_none()
                            || !output.stdout
                            || output.stdout_frame_max_bytes.is_some()
                            || output.line_counts.is_some()
                            || output.count_keys.is_some()
                        {
                            self.analysis.error(
                                "invalid_optional_line_output",
                                id,
                                "choose buffered line output to stdout without output counts",
                            );
                        }
                        self.check_output_value(condition, Type::Bool, scope);
                    }
                    if let Some(fallback) = &output.line_fallback {
                        if line.is_none()
                            || output.keep_line.is_none()
                            || (output.path.is_none()
                                && output.artifact.is_none()
                                && !output.candidate)
                            || output.stdout
                            || output.stdout_on_dash
                            || output.stdout_frame_max_bytes.is_some()
                            || output.line_extent().is_some()
                            || output.line_view.is_some()
                            || !output.line_parts.is_empty()
                            || output.count_keys.is_some()
                        {
                            self.analysis.error(
                                "invalid_line_fallback",
                                id,
                                "use whole-line selection to a staged file, candidate or scoped artifact",
                            );
                        }
                        self.check_output_value(fallback.disabled_by, Type::Bool, &update_scope);
                        self.check_output_value(fallback.keep, Type::Bool, &update_scope);
                    }
                    if let Some(limit) = output.stdout_frame_max_bytes
                        && (!(1..=crate::model::STDOUT_FRAME_LIMIT).contains(&limit)
                            || !line.as_ref().is_some_and(|line| line.boundary.is_none())
                            || !output.stdout
                            || output.path.is_some()
                            || output.accept.is_some()
                            || output.line_counts.is_some()
                            || output.count_keys.is_some()
                            || !output.keep_line.is_some_and(|keep| {
                                self.graph.nodes.get(&keep) == Some(&Node::Bool { value: true })
                            }))
                    {
                        self.analysis.error(
                            "invalid_stdout_frames",
                            id,
                            "publish one bounded response per LF-delimited input line to stdout without an EOF acceptance condition",
                        );
                    }
                    let block_output = output.copy_input || output.encode_layout.is_some();
                    if (output.copy_input && output.encode_layout.is_some())
                        || block_output != block.is_some()
                        || (!block_output
                            && (output.copy_prefix.is_some() || output.copy_suffix.is_some()))
                        || (block_output
                            && (output.stdout
                                || output.stdout_on_dash
                                || !output.on_byte.is_empty()
                                || output.validation.is_some()))
                    {
                        self.analysis.error(
                            "invalid_block_copy",
                            id,
                            "choose one block output mode to a file or a candidate",
                        );
                    }
                    if let Some(layout) = output.encode_layout
                        && let Some(width) = self.binary_frame_width(id, layout)
                    {
                        if width as usize > BYTE_LIMIT {
                            self.analysis.error(
                                "invalid_block_width",
                                id,
                                format!(
                                    "give the encoded frame a width of at most {BYTE_LIMIT} bytes"
                                ),
                            );
                        }
                        if let Some(layouts) = self.binary_layout(id, layout, scope, true)
                            && input_ty != Type::Record(layouts.record())
                        {
                            self.analysis.error("invalid_block_encoding", id,
                                "encode blocks from a decoded input of the output layout's nominal record type");
                        }
                    }
                    if !output.prefix_patch.is_empty()
                        && (!block_output || output.copy_prefix.is_none())
                    {
                        self.analysis.error(
                            "invalid_block_prefix_patch",
                            id,
                            "patch a reserved prefix of staged block output",
                        );
                    }
                    if !output.suffix_patch.is_empty()
                        && (!block_output || output.copy_suffix.is_none())
                    {
                        self.analysis.error(
                            "invalid_block_suffix_patch",
                            id,
                            "patch a reserved suffix of staged block output",
                        );
                    }
                    for buffer in [output.copy_prefix, output.copy_suffix]
                        .into_iter()
                        .flatten()
                    {
                        self.expect_buffer(id, buffer, scope);
                    }
                    self.check_fold_destination(
                        id,
                        output.destination(),
                        "invalid_fold_destination",
                        scope,
                    );
                    if until.is_some() {
                        self.analysis.error(
                            "invalid_fold_output",
                            id,
                            "a streaming replacement reads through the end of the input",
                        );
                    }
                    if let Some(counts) = &output.count_keys {
                        if line.is_none()
                            || output.line_range.is_some() == counts.group_by.is_some()
                            || output.line_splice.is_some()
                            || output.line_view.is_some()
                            || !output.line_parts.is_empty()
                            || output.line_counts.is_some()
                            || !(1..=crate::model::LINE_KEY_LIMIT).contains(&counts.max_keys)
                            || !(1..=BYTE_LIMIT).contains(&(counts.max_key_bytes as usize))
                            || counts.key == counts.count
                            || counts.parts.is_empty()
                        {
                            self.analysis.error(
                                "invalid_line_key_counts",
                                id,
                                "count keys from a line range or a read-only byte view and render a key and count",
                            );
                        }
                        if let Some(group_by) = counts.group_by {
                            self.check_output_value(group_by, Type::ByteView, &update_scope);
                        }
                        let mut render_scope = Scope::new(scope.module);
                        self.check_read_parameter(
                            counts.key,
                            Type::ByteView,
                            "invalid_line_key_counts",
                            &mut render_scope,
                        );
                        self.check_read_parameter(
                            counts.count,
                            Type::Size,
                            "invalid_line_key_counts",
                            &mut render_scope,
                        );
                        self.check_line_parts(id, &counts.parts, false, &render_scope);
                    }
                    if let Some(splice) = &output.line_splice
                        && (output.line_range.is_some()
                            || splice.replacement.len() > crate::model::LINE_REPLACEMENT_LIMIT)
                    {
                        self.analysis.error(
                            "invalid_line_splice",
                            id,
                            format!(
                                "use a single line splice with at most {} replacement bytes",
                                crate::model::LINE_REPLACEMENT_LIMIT,
                            ),
                        );
                    }
                    if let Some(view) = output.line_view {
                        if output.line_extent().is_some() {
                            self.analysis.error(
                                "invalid_line_view",
                                view,
                                "use either one borrowed line view or one explicit range or splice",
                            );
                        }
                        self.check_output_value(view, Type::ByteView, &update_scope);
                        if !self.view_derives_from(view, input) {
                            self.analysis.error(
                                "invalid_line_view_origin",
                                view,
                                "select a view derived from the current line",
                            );
                        }
                    }
                    if !output.line_parts.is_empty() {
                        self.check_line_parts(
                            id,
                            &output.line_parts,
                            output.line_extent().is_some() || output.line_view.is_some(),
                            &update_scope,
                        );
                    }
                    match (line.is_some(), output.keep_line) {
                        (true, Some(keep))
                            if output.on_byte.is_empty()
                                && output.on_end.is_empty()
                                && output.validation.is_none() =>
                        {
                            self.check_output_value(keep, Type::Bool, &update_scope);
                            if let Some(condition) =
                                output.line_splice.as_ref().and_then(|splice| splice.when)
                            {
                                self.check_output_value(condition, Type::Bool, &update_scope);
                            }
                            if let Some(range) = output.line_extent() {
                                for end in [range.start, range.end] {
                                    self.check_output_value(end, Type::Size, &update_scope);
                                }
                            }
                        }
                        (false, None) if output.line_extent().is_some() || output.line_view.is_some()
                            || !output.line_parts.is_empty() => self.analysis.error(
                            "invalid_line_range",
                            id,
                            "a line range needs a line selection",
                        ),
                        (true, _) | (false, Some(_)) => self.analysis.error(
                            "invalid_line_output",
                            id,
                            "line output needs keep_line and does not combine with byte emissions or byte validation",
                        ),
                        (false, None) => {}
                    }
                    self.check_stdout_used(
                        id,
                        output.stdout_on_dash,
                        output.stdout_used,
                        output.rejected_state,
                        scope,
                    );
                    if let Some(counts) = &output.line_counts
                        && (line.is_none()
                            || counts.kept == counts.skipped
                            || [counts.kept, counts.skipped].iter().any(|binding| {
                                !matches!(
                                    scope.bindings.get(binding),
                                    Some(Binding::Scalar {
                                        ty: Type::Size,
                                        mutable: true
                                    })
                                )
                            }))
                    {
                        self.analysis.error(
                            "invalid_line_counts",
                            id,
                            "line counts need two distinct mutable size bindings outside the fold",
                        );
                    }
                    if let Some(observed) = output.rejected_state
                        && ((output.reject_when.is_none() && output.accept.is_none())
                            || status.is_none()
                            || !valid_rejection_binding(scope, *status, observed, state_ty)
                            || output.line_counts.as_ref().is_some_and(|counts| {
                                observed == counts.kept || observed == counts.skipped
                            }))
                    {
                        let code = if line.is_none() && block.is_none() {
                            "invalid_rejected_byte_state"
                        } else {
                            "invalid_rejected_line_state"
                        };
                        self.analysis.error(
                            code,
                            id,
                            "use a rejection condition, a status and a distinct mutable variable of the fold's state type",
                        );
                    }
                    if let Some(validation) = &output.validation {
                        self.file_validation(input, validation, scope);
                    }
                    self.check_emissions(id, &output.on_byte, &update_scope);
                    for binding in row_bindings.iter().flatten() {
                        update_scope.bindings.remove(binding);
                    }
                    self.check_copy_patch(id, "prefix", &output.prefix_patch, &update_scope);
                    self.check_copy_patch(id, "suffix", &output.suffix_patch, &update_scope);
                    self.check_emissions(id, &output.on_end, &update_scope);
                    for predicate in [output.reject_when, output.accept].into_iter().flatten() {
                        self.check_output_value(predicate, Type::Bool, &update_scope);
                    }
                }
                if let Some(until) = until {
                    for binding in row_bindings.iter().flatten() {
                        update_scope.bindings.remove(binding);
                    }
                    self.check_fold_stop(id, *until, &update_scope);
                }
                Some(state_ty)
            }
            Node::FoldLinePair {
                left,
                right,
                order,
                captures,
                initial,
                state,
                update,
                max_buffer_bytes,
                max_line_bytes,
                status,
                outcome,
                output,
                until,
            } => {
                self.check_fold_limits(id, *status, *max_buffer_bytes, scope);
                if *max_line_bytes as usize > BYTE_LIMIT {
                    self.analysis
                        .error("invalid_line_fold", id, "use bounded line views");
                }
                let Node::Parameter { ty: state_ty, .. } = self.graph.nodes[state] else {
                    unreachable!("fold bindings have a validated containment role");
                };
                if let Some(outcome) = outcome {
                    self.check_paired_outcome(id, outcome, state_ty, order.is_some(), scope);
                    if status.is_some() {
                        self.analysis.error(
                            "invalid_paired_line_outcome",
                            id,
                            "select either a typed outcome or a scalar status",
                        );
                    }
                }
                self.expect(*initial, state_ty, scope);
                let mut row =
                    self.fold_scope(*state, state_ty, left.binding, Type::ByteView, scope);
                self.check_read_parameter(
                    right.binding,
                    Type::ByteView,
                    "invalid_line_binding",
                    &mut row,
                );
                for input in [left, right] {
                    self.expect(input.path, Type::Path, scope);
                    for binding in [Some(input.present), input.terminated]
                        .into_iter()
                        .flatten()
                    {
                        self.check_read_parameter(
                            binding,
                            Type::Bool,
                            "invalid_line_binding",
                            &mut row,
                        );
                    }
                }
                for previous in [left.previous.as_ref(), right.previous.as_ref()]
                    .into_iter()
                    .flatten()
                {
                    self.check_line_history(previous, &mut row);
                }
                for input in [left, right] {
                    self.check_paired_projection(input, *state, &mut row);
                }
                if let Some(order) = order {
                    if left.advance.is_some() || right.advance.is_some() {
                        self.analysis.error(
                            "invalid_paired_line_order",
                            id,
                            "select either ordered keys or explicit input advancement",
                        );
                    }
                    self.check_paired_order(id, order, &mut row);
                }
                let mut captured_scope = Scope::new(scope.module);
                self.check_line_captures(captures, scope, &mut captured_scope);
                row.bindings.extend(
                    captured_scope
                        .bindings
                        .iter()
                        .map(|(&id, &binding)| (id, binding)),
                );
                self.check_fold_update(id, *update, state_ty, &row);
                for choice in [left.advance, right.advance].into_iter().flatten() {
                    self.check_output_value(choice, Type::Bool, &row);
                }
                if let Some(output) = output {
                    self.check_fold_destination(
                        id,
                        output.destination(),
                        "invalid_output_destination",
                        scope,
                    );
                    self.check_stdout_used(
                        id,
                        output.stdout_on_dash,
                        output.stdout_used,
                        output.rejected_state,
                        scope,
                    );
                    let selects_raw = output.keep_left.is_some() || output.keep_right.is_some();
                    if selects_raw == output.render.is_some() {
                        self.analysis.error(
                            "invalid_line_output",
                            id,
                            "select the original rows to emit or specify one composed output record",
                        );
                    }
                    if let Some(render) = &output.render {
                        self.check_output_value(render.when, Type::Bool, &row);
                        self.check_line_parts(id, &render.parts, false, &row);
                    }
                    if let Some(observed) = output.rejected_state
                        && (output.reject_when.is_none()
                            || (status.is_none() && outcome.is_none())
                            || !valid_rejection_binding(scope, *status, observed, state_ty))
                    {
                        self.analysis.error("invalid_rejected_line_state", id,
                            "use a distinct mutable state binding, a rejection condition, and a status or typed outcome");
                    }
                    for condition in [output.keep_left, output.keep_right, output.reject_when]
                        .into_iter()
                        .flatten()
                    {
                        self.check_output_value(condition, Type::Bool, &row);
                    }
                }
                if let Some(until) = until {
                    if output.is_some() {
                        self.analysis.error(
                            "invalid_fold_output",
                            id,
                            "a streaming replacement reads through the end of both inputs",
                        );
                    }
                    captured_scope.bindings.insert(*state, row.bindings[state]);
                    self.check_fold_stop(id, *until, &captured_scope);
                }
                Some(
                    outcome
                        .as_ref()
                        .map_or(state_ty, |outcome| Type::Sum(outcome.sum)),
                )
            }
            _ => unreachable!("the expression walker selects a fold or line index"),
        }
    }
}
