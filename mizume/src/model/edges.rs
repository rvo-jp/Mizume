//! Structural roles and the single traversal of contained and referenced IDs.
use super::call::CallBinding;
use super::{
    ApprovedPostcondition, ApprovedResult, ArchivePin, ArgumentPack, ArrayRepeat, ArtifactFailure,
    BinaryField, BinaryLayoutMember, BinaryObservation, BinaryReadOutcome, BlockInput,
    BlockRequest, BooleanCondition, BoundArgument, BoundArgumentValue, BoundArguments,
    CBufferResult, CLengthResult, CResourceBorrow, CallArguments, CallScope, ChoiceLiteral,
    CliArgumentParser, CliChoice, ConditionalFileEffects, Delegation, DeterminedResult,
    DomainCompatibility, FieldValue, FileEffectPolicy, FileEmission, FileInputRange,
    FileInputSection, FilePermission, FileReadLimit, FileReportOutput, FileTransform,
    FileValidation, FileWordPatch, Id, Input, JsonField, LineBoundary, LineCapture, LineCounts,
    LineFallback, LineIndexCapture, LineIndexCollection, LineIndexPayload, LineIndexProbe,
    LineInput, LineKeyCounts, LinePart, LinePrevious, LineProjection, LineRange, LineSplice,
    Literal, Node, OutputPaths, OutputPublication, OutputVerification, PairedKeyError,
    PairedLineInput, PairedLineOrder, PairedLineOutcome, PairedLineOutput, PairedLineProjection,
    PairedLineRender, ParameterFlow, ParameterSource, PathPolicySource, PredicateObservation,
    PredicatePin, ProjectionOutcome, ProjectionRow, RecordFrame, RecordFrameSource,
    RelativeFileRead, ReturnValue, Substitution, SumArm, Type, ViewComparisonRange,
};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Role {
    NativeArchive,
    CResource,
    CImport,
    CExport,
    Module,
    CommandLine,
    RecordType,
    RecordProjection,
    BinaryRecordLayout,
    BinaryLayoutFamily,
    RecordField,
    SumType,
    SumVariant,
    ChoiceType,
    ArrayViewType,
    ChoiceVariant,
    Function,
    ParameterRole,
    Parameter,
    LineIndexBinding,
    Block,
    Statement,
    Expression,
    PolicyPathDefinition,
    Requirement,
}

// Incoming queries report one kind per source. Prefer specialized roles and
// containment when the same source has several edges to the same target.
#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub(crate) enum EdgeKind {
    Binding,
    AcquireBorrow,
    AcquireScope,
    ReleaseResult,
    CExport,
    Call,
    Requirement,
    ModuleContract,
    FilePolicy,
    ParameterRole,
    ArgumentBinding,
    Type,
    Field,
    Containment,
    Reference,
}

// Keep containment traversal and ID translation on the same list of graph edges.
// Bindings in these patterns can be either shared or mutable references.
macro_rules! type_reference {
    ($ty:expr, $reference:ident) => {
        type_reference!(Some($ty), $reference, optional);
    };
    ($ty:expr, $reference:ident, optional) => {
        if let Some(named_type!(record)) = $ty {
            $reference!(record, Type);
        }
    };
}

macro_rules! choice_references {
    ($value:expr, $reference:ident) => {
        if let Literal::Choice(ChoiceLiteral { choice, variant }) = $value {
            $reference!(choice, Type);
            $reference!(variant);
        }
    };
}

macro_rules! c_result_references {
    ($result:expr, $reference:ident) => {
        if let Some(CBufferResult {
            record,
            returned,
            lengths,
        }) = $result
        {
            $reference!(record, Type);
            $reference!(returned, Field);
            for CLengthResult { field, .. } in lengths {
                $reference!(field, Field);
            }
        }
    };
}

macro_rules! archive_reference {
    ($archive:expr, $reference:ident) => {
        if let Some(ArchivePin::Shared { dependency }) = $archive {
            $reference!(dependency);
        }
    };
}

macro_rules! permission_reference {
    ($entry:expr, $reference:ident) => {
        match $entry {
            FilePermission::Parameter { parameter, .. } => $reference!(parameter),
            FilePermission::Role { role, .. } => $reference!(role, ParameterRole, read),
            FilePermission::Any(_) | FilePermission::Argument { .. } => {}
        }
    };
}

macro_rules! line_part_edges {
    ($parts:expr, $child:ident) => {
        for part in $parts {
            let (value, when) = match part {
                LinePart::View { value, when }
                | LinePart::Decimal { value, when }
                | LinePart::SignedDecimal { value, when } => (Some(value), when),
                LinePart::Literal { when, .. } => (None, when),
            };
            if let Some(condition) = when {
                $child!(condition, Expression);
            }
            if let Some(value) = value {
                $child!(value, Expression);
            }
        }
    };
}

macro_rules! node_edges {
    ($node:expr, $child:ident, $reference:ident, $permissions:ident, $literal:ident, $borrow:ident) => {
        macro_rules! relative_source_edges {
            ($source:expr) => {
                if let Some(RelativeFileRead {
                    directory,
                    name,
                    length,
                    status,
                }) = $source.$borrow()
                {
                    $reference!(directory);
                    $child!(name, Expression);
                    $child!(length, Expression);
                    $reference!(status, Binding);
                }
            };
        }
        match $node {
            Node::CommandLine {
                entry,
                output,
                choice,
                parsers,
                positionals,
                ..
            } => {
                $reference!(entry);
                if let Some(output) = output {
                    $child!(output, Parameter);
                }
                if let Some(positionals) = positionals {
                    for parameter in positionals {
                        $reference!(parameter, Binding);
                    }
                }
                match choice {
                    Some(CliChoice::Boolean { parameter, .. }) => {
                        $reference!(parameter);
                    }
                    Some(CliChoice::Variants {
                        parameter,
                        default_variant,
                        ..
                    }) => {
                        $reference!(parameter);
                        if let Some(variant) = default_variant {
                            $reference!(variant);
                        }
                    }
                    None => {}
                }
                for CliArgumentParser {
                    parameter,
                    function,
                    success,
                } in parsers
                {
                    $reference!(parameter, Binding);
                    $reference!(function, Call);
                    $reference!(success);
                }
            }
            Node::Module {
                functions,
                exports,
                records,
                opaque_records,
                contracts,
                formats,
                ..
            } => {
                for function in functions {
                    $child!(function, Function);
                }
                for function in exports {
                    $reference!(function);
                }
                for record in records.into_iter().chain(opaque_records) {
                    $reference!(record, Type);
                }
                for contract in contracts {
                    $reference!(contract, ModuleContract, read);
                }
                for format in formats {
                    $reference!(format);
                }
            }
            Node::ArrayViewType { element, .. } => {
                type_reference!(element, $reference);
            }
            Node::RecordProjection {
                source,
                view,
                axes,
                rows,
                ..
            } => {
                $reference!(source, Type);
                $reference!(view, Type);
                for field in axes {
                    $reference!(field, Field);
                }
                for ProjectionRow { field, .. } in rows {
                    $reference!(field, Field);
                }
            }
            Node::BinaryRecordLayout {
                record,
                fields,
                observations,
                ..
            } => {
                $reference!(record, Type);
                for BinaryField { field, .. } in fields {
                    $reference!(field, Field);
                }
                for BinaryObservation {
                    projection, field, ..
                } in observations
                {
                    $reference!(projection);
                    $reference!(field, Field);
                }
            }
            Node::BinaryLayoutFamily { members, .. } => {
                for BinaryLayoutMember { layout, .. } in members {
                    $reference!(layout);
                }
            }
            Node::ChoiceType { variants, .. } => {
                for variant in variants {
                    $child!(variant, ChoiceVariant);
                }
            }
            Node::Choose { choice, variant } => {
                $reference!(choice, Type);
                $reference!(variant);
            }
            Node::ChoiceIs {
                value,
                choice,
                variant,
            } => {
                $child!(value, Expression);
                $reference!(choice, Type);
                $reference!(variant);
            }
            Node::ChoiceFromCode {
                value,
                choice,
                fallback,
            } => {
                $child!(value, Expression);
                $reference!(choice, Type);
                $reference!(fallback);
            }
            Node::ChoiceCode { value } => {
                $child!(value, Expression);
            }
            Node::SumType { variants, .. } => {
                for variant in variants {
                    $child!(variant, SumVariant);
                }
            }
            Node::SumVariant { payload, .. } => {
                type_reference!(payload, $reference, optional);
            }
            Node::SumValue {
                sum,
                variant,
                payload,
            } => {
                $reference!(sum, Type);
                $reference!(variant);
                if let Some(value) = payload {
                    $child!(value, Expression);
                }
            }
            Node::MatchSum {
                sum,
                value,
                returns,
                arms,
            } => {
                $reference!(sum, Type);
                type_reference!(returns, $reference);
                $child!(value, Expression);
                for SumArm {
                    variant,
                    alternatives,
                    binding,
                    result,
                } in arms
                {
                    $reference!(variant);
                    for alternative in alternatives {
                        $reference!(alternative);
                    }
                    if let Some(binding) = binding {
                        $child!(binding, Parameter);
                    }
                    $child!(result, Expression);
                }
            }
            Node::RecordType { fields, .. } => {
                for field in fields {
                    $child!(field, RecordField);
                }
            }
            Node::Function {
                params,
                body,
                result,
                returns,
                borrows_from,
                ..
            } => {
                if let Some(source) = borrows_from {
                    $reference!(source, Binding);
                }
                for param in params {
                    $child!(param, Parameter);
                }
                $child!(body, Block);
                $child!(result, Expression);
                type_reference!(returns, $reference);
            }
            Node::Block { statements } => {
                for statement in statements {
                    $child!(statement, Statement);
                }
            }
            Node::ViewByte { view, index }
            | Node::ViewU32Le { view, index, .. }
            | Node::ViewWord { view, index, .. } => {
                $child!(view, Expression);
                $child!(index, Expression);
            }
            Node::ViewWriteByte { view, index, value } => {
                $child!(view, Expression);
                $child!(index, Expression);
                $child!(value, Expression);
            }
            Node::ViewCopy {
                source,
                output,
                offset,
            } => {
                $child!(source, Expression);
                $child!(output, Expression);
                $child!(offset, Expression);
            }
            Node::RecordValue { record, fields } => {
                $reference!(record, Type);
                for FieldValue { field, value } in fields {
                    $reference!(field, Field);
                    $child!(value, Expression);
                }
            }
            Node::RecordUpdate {
                record,
                base,
                fields,
            } => {
                $reference!(record, Type);
                $child!(base, Expression);
                for FieldValue { field, value } in fields {
                    $reference!(field, Field);
                    $child!(value, Expression);
                }
            }
            Node::RecordGet { value, field } => {
                $child!(value, Expression);
                $reference!(field, Field);
            }
            Node::ProjectRecord { projection, source } => {
                $reference!(projection, Reference, read);
                $child!(source, Expression);
            }
            Node::AmendRecordProjection {
                projection,
                source,
                fields,
                outcome,
            } => {
                $reference!(projection, Reference, read);
                $child!(source, Expression);
                for FieldValue { field, value } in fields {
                    $reference!(field, Field);
                    $child!(value, Expression);
                }
                let ProjectionOutcome {
                    sum,
                    updated,
                    unrepresentable,
                } = outcome;
                $reference!(sum, Type);
                $reference!(updated, Reference, read);
                $reference!(unrepresentable, Reference, read);
            }
            Node::ReadBinaryRecord {
                layout,
                source,
                offset,
                outcome,
            } => {
                $reference!(layout);
                $child!(source, Expression);
                $child!(offset, Expression);
                let BinaryReadOutcome {
                    sum,
                    decoded,
                    invalid,
                } = outcome;
                $reference!(sum, Type);
                $reference!(decoded);
                $reference!(invalid);
            }
            Node::PatchBinaryRecord {
                layout,
                output,
                offset,
                value,
            }
            | Node::EncodeBinaryRecord {
                layout,
                output,
                offset,
                value,
            } => {
                $reference!(layout);
                $child!(output, Expression);
                $child!(offset, Expression);
                $child!(value, Expression);
            }
            Node::BinaryRecordWidth { layout } => {
                $reference!(layout);
            }
            Node::ViewLen { view } => {
                $child!(view, Expression);
            }
            Node::ViewSlice { view, start, end } => {
                $child!(view, Expression);
                $child!(start, Expression);
                $child!(end, Expression);
            }
            Node::SizeLowI32 { value }
            | Node::SizeFromU32 { value }
            | Node::I64FromSizeBits { value }
            | Node::SizeFromI64Bits { value } => {
                $child!(value, Expression);
            }
            Node::Let { value, ty, .. } => {
                $child!(value, Expression);
                type_reference!(ty, $reference);
            }
            Node::Discard { value } => {
                $child!(value, Expression);
            }
            Node::Set { binding, value } => {
                $reference!(binding, Binding);
                $child!(value, Expression);
            }
            Node::Array {
                elements,
                ty,
                repeat,
                ..
            } => {
                if let Some(ArrayRepeat::Bounded { length, .. }) = repeat {
                    $child!(length, Expression);
                }
                for element in elements {
                    $child!(element, Expression);
                }
                type_reference!(ty, $reference);
            }
            Node::ByteBuffer {
                source,
                expected_contents,
                range,
                relative,
                ..
            } => {
                if let Some(source) = source {
                    $child!(source, Expression);
                }
                if let Some(expected) = expected_contents {
                    $child!(expected, Expression);
                }
                if let Some(FileInputRange {
                    input,
                    offset,
                    length,
                }) = range
                {
                    $reference!(input);
                    $child!(offset, Expression);
                    $child!(length, Expression);
                }
                relative_source_edges!(relative);
            }
            Node::AppendByte { buffer, value }
            | Node::AppendView {
                buffer,
                view: value,
            }
            | Node::AppendI32 { buffer, value }
            | Node::AppendSize { buffer, value } => {
                $reference!(buffer, Binding);
                $child!(value, Expression);
            }
            Node::AppendChoiceJson {
                buffer,
                value,
                choice,
            } => {
                $reference!(buffer, Binding);
                $reference!(choice, Type);
                $child!(value, Expression);
            }
            Node::AppendJsonLine {
                buffer,
                fields,
                record,
            } => {
                $reference!(buffer, Binding);
                if let Some(record) = record {
                    $child!(record, Expression);
                }
                for JsonField { value, when, .. } in fields.into_iter().flatten() {
                    if let Some(condition) = when {
                        $child!(condition, Expression);
                    }
                    if let Some(value) = value {
                        $child!(value, Expression);
                    }
                }
            }
            Node::AppendText { buffer, .. } | Node::WriteStream { buffer, .. } => {
                $reference!(buffer, Binding);
            }
            Node::AppendRepeatedByte {
                buffer,
                value,
                count,
            } => {
                $reference!(buffer, Binding);
                $child!(value, Expression);
                $child!(count, Expression);
            }
            Node::TruncateBytes { buffer, length } => {
                $reference!(buffer, Binding);
                $child!(length, Expression);
            }
            Node::SaveBytes {
                buffer,
                path,
                protect_inputs,
                ..
            } => {
                $reference!(buffer, Binding);
                $child!(path, Expression);
                for input in protect_inputs {
                    $child!(input, Expression);
                }
            }
            Node::StoreElement {
                array,
                index,
                value,
                status,
            } => {
                $reference!(array, Binding);
                $child!(index, Expression);
                $child!(value, Expression);
                if let Some(status) = status {
                    $reference!(status, Binding);
                }
            }
            Node::I32Table { index, .. } => {
                $child!(index, Expression);
            }
            Node::LoadElement {
                array,
                index,
                otherwise,
            } => {
                $reference!(array, Binding);
                $child!(index, Expression);
                if let Some(fallback) = otherwise {
                    $child!(fallback, Expression);
                }
            }
            Node::ByteAt { buffer, index } => {
                $reference!(buffer, Binding);
                $child!(index, Expression);
            }
            Node::FoldView {
                view,
                initial,
                state,
                byte,
                update,
            } => {
                $child!(view, Expression);
                $child!(initial, Expression);
                $child!(state, Parameter);
                $child!(byte, Parameter);
                $child!(update, Expression);
            }
            Node::FoldFile {
                path,
                range,
                initial,
                state,
                byte,
                line,
                block,
                update,
                status,
                until,
                output,
                ..
            } => {
                if let Some(status) = status {
                    $reference!(status, Binding);
                }
                if let Some(path) = path {
                    $child!(path, Expression);
                }
                if let Some(FileInputRange {
                    input,
                    offset,
                    length,
                }) = range
                {
                    $reference!(input, Binding, read);
                    $child!(offset, Expression);
                    $child!(length, Expression);
                }
                $child!(initial, Expression);
                $child!(state, Parameter);
                if let Some(byte) = byte {
                    $child!(byte, Parameter);
                }
                if let Some(BlockInput {
                    binding,
                    request,
                    layout,
                    ..
                }) = block
                {
                    $child!(binding, Parameter);
                    if let Some(BlockRequest {
                        bytes, complete, ..
                    }) = request
                    {
                        $child!(bytes, Expression);
                        $child!(complete, Parameter);
                    }
                    if let Some(layout) = layout {
                        $reference!(layout);
                    }
                }
                if let Some(LineInput {
                    binding,
                    captures,
                    terminated,
                    boundary,
                    ordinal,
                    previous,
                    projection,
                    collect_index,
                    index_capture,
                    ..
                }) = line
                {
                    $child!(binding, Parameter);
                    if let Some(terminated) = terminated {
                        $child!(terminated, Parameter);
                    }
                    if let Some(ordinal) = ordinal {
                        $child!(ordinal, Parameter);
                    }
                    if let Some(LinePrevious { binding, present }) = previous {
                        $child!(binding, Parameter);
                        $child!(present, Parameter);
                    }
                    for LineCapture { binding, from } in captures {
                        $child!(binding, Parameter);
                        $reference!(from, Binding, read);
                    }
                    if let Some(LineProjection { binding, value }) = projection {
                        $child!(binding, Parameter);
                        $child!(value, Expression);
                    }
                    if let Some(LineIndexCapture {
                        binding,
                        from,
                        probe,
                    }) = index_capture
                    {
                        $child!(binding, LineIndexBinding);
                        $reference!(from, Binding, read);
                        if let Some(LineIndexProbe {
                            key,
                            when,
                            present,
                            value,
                        }) = probe
                        {
                            $child!(key, Expression);
                            if let Some(when) = when {
                                $child!(when, Expression);
                            }
                            $child!(present, Parameter);
                            $child!(value, Parameter);
                        }
                    }
                    if let Some(LineIndexCollection {
                        key,
                        flag,
                        payload,
                        when,
                        reject_when,
                        accept,
                        rejected_state,
                        ..
                    }) = collect_index
                    {
                        $child!(key, Expression);
                        if let Some(flag) = flag {
                            $child!(flag, Expression);
                        }
                        if let Some(LineIndexPayload { value, .. }) = payload {
                            $child!(value, Expression);
                        }
                        for condition in [when, reject_when, accept].into_iter().flatten() {
                            $child!(condition, Expression);
                        }
                        if let Some(binding) = rejected_state {
                            $reference!(binding, Binding);
                        }
                    }
                    if let Some(LineBoundary {
                        state,
                        initial,
                        chunk,
                        update,
                        offset,
                        observed,
                        fold_state,
                    }) = boundary
                    {
                        $child!(state, Parameter);
                        $child!(chunk, Parameter);
                        $child!(initial, Expression);
                        $child!(update, Expression);
                        $reference!(offset, Field);
                        if let Some(binding) = observed {
                            $child!(binding, Parameter);
                        }
                        if let Some(binding) = fold_state {
                            $child!(binding, Parameter);
                        }
                    }
                }
                $child!(update, Expression);
                if let Some(until) = until {
                    $child!(until, Expression);
                }
                if let Some(FileTransform {
                    encode_layout,
                    path,
                    artifact,
                    copy_prefix,
                    copy_suffix,
                    prefix_patch,
                    suffix_patch,
                    stdout_used,
                    stdout_when,
                    on_byte,
                    keep_line,
                    line_fallback,
                    line_range,
                    line_view,
                    line_parts,
                    line_splice,
                    line_counts,
                    count_keys,
                    on_end,
                    reject_when,
                    rejected_state,
                    accept,
                    validation,
                    ..
                }) = output.$borrow()
                {
                    if let Some(path) = path {
                        $child!(path, Expression);
                    }
                    if let Some(artifact) = artifact {
                        $reference!(artifact, Binding);
                    }
                    if let Some(layout) = encode_layout {
                        $reference!(layout);
                    }
                    for buffer in [copy_prefix, copy_suffix].into_iter().flatten() {
                        $reference!(buffer, Binding);
                    }
                    if let Some(binding) = stdout_used {
                        $reference!(binding, Binding);
                    }
                    if let Some(condition) = stdout_when {
                        $child!(condition, Expression);
                    }
                    for FileWordPatch { value, when, .. } in
                        [prefix_patch, suffix_patch].into_iter().flatten()
                    {
                        if let Some(condition) = when {
                            $child!(condition, Expression);
                        }
                        $child!(value, Expression);
                    }
                    for emissions in [on_byte, on_end] {
                        for FileEmission { value, when } in emissions {
                            if let Some(condition) = when {
                                $child!(condition, Expression);
                            }
                            $child!(value, Expression);
                        }
                    }
                    if let Some(keep) = keep_line {
                        $child!(keep, Expression);
                    }
                    if let Some(LineFallback {
                        disabled_by, keep, ..
                    }) = line_fallback
                    {
                        $child!(disabled_by, Expression);
                        $child!(keep, Expression);
                    }
                    if let Some(LineRange { start, end }) = line_range {
                        $child!(start, Expression);
                        $child!(end, Expression);
                    }
                    if let Some(view) = line_view {
                        $child!(view, Expression);
                    }
                    let grouped_parts = count_keys.$borrow().map(
                        |LineKeyCounts {
                             group_by,
                             key,
                             count,
                             parts,
                             ..
                         }| {
                            if let Some(group_by) = group_by {
                                $child!(group_by, Expression);
                            }
                            $child!(key, Parameter);
                            $child!(count, Parameter);
                            parts
                        },
                    );
                    line_part_edges!(
                        IntoIterator::into_iter(line_parts)
                            .chain(grouped_parts.into_iter().flatten()),
                        $child
                    );
                    if let Some(LineSplice { range, when, .. }) = line_splice {
                        if let Some(condition) = when {
                            $child!(condition, Expression);
                        }
                        let LineRange { start, end } = range;
                        $child!(start, Expression);
                        $child!(end, Expression);
                    }
                    if let Some(LineCounts { kept, skipped }) = line_counts {
                        $reference!(kept, Binding);
                        $reference!(skipped, Binding);
                    }
                    if let Some(rejected) = reject_when {
                        $child!(rejected, Expression);
                    }
                    if let Some(observed) = rejected_state {
                        $reference!(observed, Binding);
                    }
                    if let Some(accepted) = accept {
                        $child!(accepted, Expression);
                    }
                    if let Some(FileValidation {
                        enabled,
                        initial,
                        state,
                        update,
                        reject_when,
                        accept,
                    }) = validation
                    {
                        if let Some(enabled) = enabled {
                            $child!(enabled, Expression);
                        }
                        $child!(initial, Expression);
                        $child!(state, Parameter);
                        $child!(update, Expression);
                        if let Some(rejected) = reject_when {
                            $child!(rejected, Expression);
                        }
                        $child!(accept, Expression);
                    }
                }
            }
            Node::FoldLinePair {
                left,
                right,
                order,
                captures,
                initial,
                state,
                update,
                status,
                outcome,
                output,
                until,
                ..
            } => {
                if let Some(status) = status {
                    $reference!(status, Binding);
                }
                if let Some(PairedLineOutcome {
                    sum,
                    complete,
                    failed,
                    key_error,
                }) = outcome
                {
                    $reference!(sum, Type);
                    $reference!(complete);
                    $reference!(failed);
                    if let Some(PairedKeyError {
                        rejected,
                        duplicate,
                        descending,
                        right,
                        ordinal,
                    }) = key_error
                    {
                        for variant in [rejected, duplicate, descending] {
                            $reference!(variant);
                        }
                        $reference!(right);
                        $reference!(ordinal);
                    }
                }
                for PairedLineInput {
                    path,
                    binding,
                    present,
                    terminated,
                    advance,
                    previous,
                    projection,
                    ..
                } in [left, right]
                {
                    $child!(path, Expression);
                    $child!(binding, Parameter);
                    $child!(present, Parameter);
                    if let Some(terminated) = terminated {
                        $child!(terminated, Parameter);
                    }
                    if let Some(advance) = advance {
                        $child!(advance, Expression);
                    }
                    if let Some(LinePrevious { binding, present }) = previous {
                        $child!(binding, Parameter);
                        $child!(present, Parameter);
                    }
                    if let Some(PairedLineProjection {
                        binding,
                        value,
                        absent,
                        previous,
                    }) = projection
                    {
                        $child!(binding, Parameter);
                        $child!(value, Expression);
                        $child!(absent, Expression);
                        if let Some(previous) = previous {
                            $child!(previous, Parameter);
                        }
                    }
                }
                if let Some(PairedLineOrder {
                    row,
                    key,
                    sum,
                    success,
                    left_selected,
                    right_selected,
                    selected_key,
                }) = order
                {
                    $child!(row, Parameter);
                    $child!(key, Expression);
                    $reference!(sum, Type);
                    $reference!(success);
                    $child!(left_selected, Parameter);
                    $child!(right_selected, Parameter);
                    if let Some(binding) = selected_key {
                        $child!(binding, Parameter);
                    }
                }
                for LineCapture { binding, from } in captures {
                    $child!(binding, Parameter);
                    $reference!(from, Binding, read);
                }
                $child!(initial, Expression);
                $child!(state, Parameter);
                $child!(update, Expression);
                if let Some(until) = until {
                    $child!(until, Expression);
                }
                if let Some(PairedLineOutput {
                    path,
                    artifact,
                    stdout_used,
                    keep_left,
                    keep_right,
                    render,
                    reject_when,
                    rejected_state,
                    ..
                }) = output
                {
                    if let Some(path) = path {
                        $child!(path, Expression);
                    }
                    if let Some(artifact) = artifact {
                        $reference!(artifact, Binding);
                    }
                    if let Some(binding) = stdout_used {
                        $reference!(binding, Binding);
                    }
                    for condition in [keep_left, keep_right, reject_when].into_iter().flatten() {
                        $child!(condition, Expression);
                    }
                    if let Some(PairedLineRender { when, parts }) = render {
                        $child!(when, Expression);
                        line_part_edges!(parts, $child);
                    }
                    if let Some(rejected) = rejected_state {
                        $reference!(rejected, Binding);
                    }
                }
            }
            Node::If {
                condition,
                then_block,
                else_block,
            } => {
                $child!(condition, Expression);
                $child!(then_block, Block);
                $child!(else_block, Block);
            }
            Node::While { condition, body } => {
                $child!(condition, Expression);
                $child!(body, Block);
            }
            Node::ForRange {
                index,
                start,
                end,
                body,
                next,
            } => {
                $child!(start, Expression);
                $child!(end, Expression);
                $child!(index, Parameter);
                $child!(body, Block);
                if let Some(next) = next {
                    $child!(next, Expression);
                }
            }
            Node::WithBytes { value, body } => {
                $child!(value, Expression);
                $child!(body, Block);
            }
            Node::WithFileBytes {
                path,
                body,
                on_missing,
                on_unavailable,
                on_limit,
            } => {
                $child!(path, Expression);
                $child!(body, Block);
                $child!(on_missing, Block);
                $child!(on_unavailable, Block);
                if let Some(on_limit) = on_limit {
                    $child!(on_limit, Block);
                }
            }
            Node::WithFileInput {
                path,
                artifact,
                view,
                section,
                relative,
                extent,
                body,
            } => {
                if let Some(path) = path {
                    $child!(path, Expression);
                }
                if let Some(artifact) = artifact {
                    $child!(artifact, Expression);
                }
                if let Some(view) = view {
                    $child!(view, Expression);
                }
                if let Some(FileInputSection {
                    range:
                        FileInputRange {
                            input,
                            offset,
                            length,
                        },
                    status,
                }) = section
                {
                    $reference!(input, Binding, read);
                    $child!(offset, Expression);
                    $child!(length, Expression);
                    $reference!(status, Binding);
                }
                relative_source_edges!(relative);
                $child!(extent, Parameter);
                $child!(body, Block);
            }
            Node::WithArtifact {
                build,
                extent,
                body,
                status,
                on_failure,
                ..
            } => {
                $child!(build, Block);
                $child!(extent, Parameter);
                $child!(body, Block);
                $child!(status, Parameter);
                $child!(on_failure, Block);
            }
            Node::BuildArtifact {
                build,
                outcome,
                finish_status,
                ..
            } => {
                $child!(build, Block);
                if let Some(finish_status) = finish_status {
                    $child!(finish_status, Expression);
                }
                if let Some(sum) = outcome {
                    $reference!(sum, Type);
                }
            }
            Node::WithArtifactValue {
                value,
                extent,
                body,
                failure,
            } => {
                $child!(value, Expression);
                $child!(extent, Parameter);
                $child!(body, Block);
                if let Some(ArtifactFailure { status, body }) = failure {
                    $child!(status, Parameter);
                    $child!(body, Block);
                }
            }
            Node::AppendArtifact { artifact, view } => {
                $reference!(artifact, Binding);
                $child!(view, Expression);
            }
            Node::AppendArtifactRange {
                artifact,
                source,
                offset,
                length,
            } => {
                $reference!(artifact, Binding);
                $child!(source, Expression);
                $child!(offset, Expression);
                $child!(length, Expression);
            }
            Node::SubmitArtifact { artifact } => {
                $reference!(artifact, Binding, read);
            }
            Node::WithDirectoryInput {
                path,
                max_read_bytes,
                body,
                on_unavailable,
                close_status,
            } => {
                $child!(path, Expression);
                if let Some(limit) = max_read_bytes {
                    $child!(limit, Expression);
                }
                $child!(body, Block);
                $child!(on_unavailable, Block);
                if let Some(status) = close_status {
                    $reference!(status, Binding);
                }
            }
            Node::WithLineIndex {
                binding,
                build,
                body,
                on_failure,
            } => {
                $child!(binding, LineIndexBinding);
                $child!(build, Expression);
                $child!(body, Block);
                $child!(on_failure, Block);
            }
            Node::LineIndexFlag { index, key } => {
                $reference!(index, Binding);
                $child!(key, Expression);
            }
            Node::WithCResource {
                resource,
                acquire_scope,
                args,
                body,
                on_unavailable,
                release_result,
                on_release_retained,
            } => {
                $reference!(resource);
                if let Some(owner) = acquire_scope {
                    $reference!(owner, AcquireScope);
                }
                if let Some(binding) = release_result {
                    $reference!(binding, ReleaseResult);
                }
                for arg in args {
                    $child!(arg, Expression);
                }
                $child!(body, Block);
                $child!(on_unavailable, Block);
                if let Some(block) = on_release_retained {
                    $child!(block, Block);
                }
            }
            Node::ViewFind { view, start, .. } => {
                $child!(view, Expression);
                $child!(start, Expression);
            }
            Node::ViewTrimWhere {
                view,
                byte,
                predicate,
            } => {
                $child!(view, Expression);
                $child!(byte, Parameter);
                $child!(predicate, Expression);
            }
            Node::ViewFindWhere {
                view,
                start,
                byte,
                predicate,
            } => {
                $child!(view, Expression);
                $child!(start, Expression);
                $child!(byte, Parameter);
                $child!(predicate, Expression);
            }
            Node::ViewEqual { left, right, range } => {
                $child!(left, Expression);
                $child!(right, Expression);
                if let Some(ViewComparisonRange {
                    left_offset,
                    right_offset,
                    length,
                }) = range
                {
                    $child!(left_offset, Expression);
                    $child!(right_offset, Expression);
                    $child!(length, Expression);
                }
            }
            Node::PolicyPath(PathPolicySource::Requirements { requirements })
            | Node::PolicyPathDefinition { requirements } => {
                for requirement in requirements {
                    $reference!(requirement, FilePolicy, read);
                }
            }
            Node::PolicyPath(PathPolicySource::Definition { definition }) => {
                $reference!(definition, FilePolicy, read);
            }
            Node::IfValue {
                condition,
                when_true,
                when_false,
                returns,
            } => {
                $child!(condition, Expression);
                $child!(when_true, Expression);
                $child!(when_false, Expression);
                type_reference!(returns, $reference);
            }
            Node::IntegerDivision {
                dividend,
                divisor,
                otherwise,
                ty,
                ..
            } => {
                $child!(dividend, Expression);
                $child!(divisor, Expression);
                $child!(otherwise, Expression);
                type_reference!(ty, $reference);
            }
            Node::Binary { left, right, .. } | Node::ViewCompare { left, right } => {
                $child!(left, Expression);
                $child!(right, Expression);
            }
            Node::SealBytes { buffer } => {
                $reference!(buffer, Binding);
            }
            Node::Call { function, args } => {
                $reference!(function, Call);
                match args {
                    CallArguments::Positional(args) => {
                        for arg in args {
                            $child!(arg, Expression);
                        }
                    }
                    CallArguments::Bound(bindings) => {
                        for CallBinding { parameter, value } in bindings {
                            $reference!(parameter, ArgumentBinding, read);
                            $child!(value, Expression);
                        }
                    }
                }
            }
            Node::UnsafeCCall {
                import,
                args,
                scope,
            } => {
                $reference!(import);
                if let Some(scope) = scope {
                    $reference!(scope);
                }
                for arg in args {
                    $child!(arg, Expression);
                }
            }
            Node::Read { binding } => {
                $reference!(binding, Binding, read);
            }
            Node::ArrayBorrow { array, view } => {
                $reference!(array, Binding, read);
                if let Some(view) = view {
                    $reference!(view, Type);
                }
            }
            Node::ArtifactBorrow { artifact, writable } => {
                if *writable {
                    $reference!(artifact, Binding);
                } else {
                    $reference!(artifact, Binding, read);
                }
            }
            Node::FileBorrow { input } => {
                $reference!(input, Binding, read);
            }
            Node::ArrayLen { array } => {
                $reference!(array, Binding);
            }
            Node::ByteLen { buffer } | Node::BufferView { buffer, .. } => {
                $reference!(buffer, Binding);
            }
            Node::CExport {
                function, result, ..
            } => {
                $reference!(function, CExport);
                c_result_references!(result, $reference);
            }
            Node::Requirement {
                targets,
                preserve_result_from,
                postcondition,
                delegation,
                allowed_file_effects,
                file_read_limits,
                publish_output_on_success,
                forbid_calls,
                parameter_flow,
                substitute,
                expected_result,
                inputs,
                arguments,
                ..
            } => {
                for target in targets {
                    $reference!(target);
                }
                match preserve_result_from.$borrow() {
                    Some(ApprovedResult::Field { field, .. }) => {
                        $reference!(field);
                    }
                    Some(ApprovedResult::Domain { domain, .. }) => {
                        let DomainCompatibility { accept, fields, .. } = domain;
                        $reference!(accept);
                        if let Some(fields) = fields {
                            for field in fields {
                                $reference!(field);
                            }
                        }
                    }
                    _ => {}
                }
                match postcondition.$borrow() {
                    Some(ApprovedPostcondition::Pinned {
                        pinned_predicate: PredicatePin { function, .. },
                        observes,
                    }) => {
                        $reference!(function);
                        for observation in observes {
                            let field = match observation {
                                PredicateObservation::Input { parameter, field } => {
                                    $reference!(parameter);
                                    field
                                }
                                PredicateObservation::InputRole { role, field } => {
                                    $reference!(role, ParameterRole, read);
                                    field
                                }
                                PredicateObservation::Result { field } => field,
                            };
                            if let Some(field) = field {
                                $reference!(field);
                            }
                        }
                    }
                    Some(ApprovedPostcondition::Determined(DeterminedResult {
                        determined_by,
                        field,
                    })) => {
                        for parameter in determined_by {
                            $reference!(parameter);
                        }
                        if let Some(field) = field {
                            $reference!(field);
                        }
                    }
                    Some(ApprovedPostcondition::KeepsFields {
                        keeps_fields: RecordFrame { from, except },
                    }) => {
                        match from {
                            RecordFrameSource::Parameter(parameter) => {
                                $reference!(parameter);
                            }
                            RecordFrameSource::Role { role } => {
                                $reference!(role, ParameterRole, read);
                            }
                        }
                        for field in except {
                            $reference!(field);
                        }
                    }
                    _ => {}
                }
                if let Some(spec) = delegation {
                    match spec {
                        Delegation::Default {
                            function,
                            default: value,
                        }
                        | Delegation::Bound {
                            function, value, ..
                        } => {
                            $reference!(function);
                            choice_references!(value, $reference);
                        }
                        Delegation::BytePipeline { function, .. } => {
                            $reference!(function);
                        }
                        Delegation::FileProjection {
                            function, output, ..
                        } => {
                            $reference!(function);
                            if let Some(FileReportOutput { accept, fields }) = output {
                                $reference!(accept);
                                for field in fields {
                                    $reference!(field);
                                }
                            }
                        }
                        Delegation::Projection { function, project } => {
                            $reference!(function);
                            $reference!(project);
                        }
                        Delegation::Field { function, field } => {
                            $reference!(function);
                            $reference!(field);
                        }
                        Delegation::Packed {
                            function,
                            pack: ArgumentPack { record, fields, .. },
                        } => {
                            $reference!(function);
                            $reference!(record);
                            for field in fields {
                                $reference!(field);
                            }
                        }
                        Delegation::Dispatch {
                            flag,
                            when_false,
                            when_true,
                        } => {
                            $reference!(flag);
                            $reference!(when_false);
                            $reference!(when_true);
                        }
                    }
                }
                if let Some(Substitution {
                    function,
                    replacement,
                }) = substitute
                {
                    $reference!(function);
                    $reference!(replacement);
                }
                match allowed_file_effects {
                    Some(FileEffectPolicy::Always(entries)) => {
                        $permissions!(entries);
                    }
                    Some(FileEffectPolicy::Conditional(ConditionalFileEffects { when, allow })) => {
                        match when {
                            BooleanCondition::Parameter { parameter, .. } => {
                                $reference!(parameter);
                            }
                            BooleanCondition::Role { role, .. } => {
                                $reference!(role, ParameterRole, read);
                            }
                            BooleanCondition::Argument { .. } => {}
                        }
                        $permissions!(allow);
                    }
                    None => {}
                }
                if let Some(value) = expected_result {
                    $literal!(value, value);
                }
                for input in inputs {
                    match input {
                        Input::Record { record, fields } => {
                            $reference!(record);
                            $literal!(fields, fields);
                        }
                        Input::Choice(ChoiceLiteral { choice, variant }) => {
                            $reference!(choice, Type);
                            $reference!(variant);
                        }
                        Input::Sum(value) => {
                            $literal!(value, sum);
                        }
                        _ => {}
                    }
                }
                if let Some(BoundArguments(arguments)) = arguments.$borrow() {
                    for BoundArgument { parameter, value } in arguments {
                        $reference!(parameter);
                        if let BoundArgumentValue::Variant { variant } = value {
                            $reference!(variant);
                        }
                    }
                }
                let verification = match publish_output_on_success.$borrow() {
                    Some(OutputPublication::Destination(destination)) => {
                        $reference!(destination);
                        None
                    }
                    Some(OutputPublication::Checked(OutputPaths {
                        destination,
                        protect_inputs,
                        verify_candidate,
                        ..
                    })) => {
                        $reference!(destination);
                        for path in protect_inputs {
                            $reference!(path);
                        }
                        Some(verify_candidate)
                    }
                    Some(OutputPublication::FromFileEffects {
                        verify_candidate, ..
                    }) => Some(verify_candidate),
                    None => None,
                };
                if let Some(Some(OutputVerification {
                    function,
                    arguments,
                    success_variant,
                })) = verification
                {
                    $reference!(function);
                    for argument in arguments {
                        $reference!(argument);
                    }
                    if let Some(variant) = success_variant {
                        $reference!(variant);
                    }
                }
                if let Some(limits) = file_read_limits {
                    for limit in limits {
                        if let FileReadLimit {
                            parameter: Some(parameter),
                            ..
                        } = limit
                        {
                            $reference!(parameter);
                        }
                        if let FileReadLimit {
                            role: Some(role), ..
                        } = limit
                        {
                            $reference!(role, ParameterRole, read);
                        }
                    }
                }
                if let Some(ParameterFlow {
                    sources,
                    target_parameter,
                    ..
                }) = parameter_flow.$borrow()
                {
                    $reference!(target_parameter);
                    for ParameterSource {
                        function,
                        parameter,
                    } in sources
                    {
                        $reference!(function);
                        $reference!(parameter);
                    }
                }
                if let Some(CallScope {
                    modules,
                    except_callers,
                }) = forbid_calls.$borrow()
                {
                    for module in modules {
                        $reference!(module);
                    }
                    for caller in except_callers {
                        $reference!(caller);
                    }
                }
            }
            Node::Parameter { ty, role, .. } => {
                type_reference!(ty, $reference);
                if let Some(role) = role {
                    $reference!(role, ParameterRole, read);
                }
            }
            Node::RecordField { ty, default, .. } => {
                type_reference!(ty, $reference);
                if let Some(Literal::Choice(ChoiceLiteral { choice, variant })) = default {
                    $reference!(choice, Type);
                    $reference!(variant);
                }
            }
            Node::ParameterRole { ty, .. } | Node::Hole { ty } => {
                type_reference!(ty, $reference);
            }
            Node::CImport {
                result,
                borrow,
                archive,
                invalidates,
                ..
            } => {
                c_result_references!(result, $reference);
                for resource in invalidates {
                    $reference!(resource);
                }
                archive_reference!(archive, $reference);
                if let Some(CResourceBorrow { resource, .. }) = borrow {
                    $reference!(resource);
                }
            }
            Node::CResource {
                archive,
                acquire_borrow,
                ..
            } => {
                archive_reference!(archive, $reference);
                if let Some(CResourceBorrow { resource, .. }) = acquire_borrow {
                    $reference!(resource, AcquireBorrow);
                }
            }
            Node::NativeArchive { .. }
            | Node::ChoiceVariant { .. }
            | Node::LineIndexBinding { .. }
            | Node::Size { .. }
            | Node::F64 { .. }
            | Node::I32 { .. }
            | Node::I64 { .. }
            | Node::ByteViewLiteral { .. }
            | Node::Bool { .. } => {}
        }
    };
}

impl Node {
    pub fn role(&self) -> Role {
        match self {
            Self::NativeArchive { .. } => Role::NativeArchive,
            Self::CResource { .. } => Role::CResource,
            Self::CImport { .. } => Role::CImport,
            Self::CExport { .. } => Role::CExport,
            Self::Module { .. } => Role::Module,
            Self::CommandLine { .. } => Role::CommandLine,
            Self::RecordType { .. } => Role::RecordType,
            Self::RecordProjection { .. } => Role::RecordProjection,
            Self::BinaryRecordLayout { .. } => Role::BinaryRecordLayout,
            Self::BinaryLayoutFamily { .. } => Role::BinaryLayoutFamily,
            Self::RecordField { .. } => Role::RecordField,
            Self::SumType { .. } => Role::SumType,
            Self::SumVariant { .. } => Role::SumVariant,
            Self::ChoiceType { .. } => Role::ChoiceType,
            Self::ArrayViewType { .. } => Role::ArrayViewType,
            Self::ChoiceVariant { .. } => Role::ChoiceVariant,
            Self::Function { .. } => Role::Function,
            Self::ParameterRole { .. } => Role::ParameterRole,
            Self::Parameter { .. } => Role::Parameter,
            Self::LineIndexBinding { .. } => Role::LineIndexBinding,
            Self::Block { .. } => Role::Block,
            Self::Let { .. }
            | Self::Set { .. }
            | Self::Discard { .. }
            | Self::Array { .. }
            | Self::StoreElement { .. }
            | Self::ByteBuffer { .. }
            | Self::AppendByte { .. }
            | Self::AppendView { .. }
            | Self::AppendArtifact { .. }
            | Self::AppendArtifactRange { .. }
            | Self::SubmitArtifact { .. }
            | Self::AppendRepeatedByte { .. }
            | Self::AppendI32 { .. }
            | Self::AppendSize { .. }
            | Self::AppendText { .. }
            | Self::AppendChoiceJson { .. }
            | Self::AppendJsonLine { .. }
            | Self::TruncateBytes { .. }
            | Self::SaveBytes { .. }
            | Self::WriteStream { .. }
            | Self::If { .. }
            | Self::While { .. }
            | Self::ForRange { .. }
            | Self::WithFileInput { .. }
            | Self::WithArtifact { .. }
            | Self::WithArtifactValue { .. }
            | Self::WithBytes { .. }
            | Self::WithFileBytes { .. }
            | Self::WithDirectoryInput { .. }
            | Self::WithLineIndex { .. }
            | Self::WithCResource { .. } => Role::Statement,
            Self::Size { .. }
            | Self::F64 { .. }
            | Self::SizeLowI32 { .. }
            | Self::SizeFromU32 { .. }
            | Self::I64FromSizeBits { .. }
            | Self::SizeFromI64Bits { .. }
            | Self::ViewByte { .. }
            | Self::ViewU32Le { .. }
            | Self::ViewWord { .. }
            | Self::LineIndexFlag { .. }
            | Self::ViewFind { .. }
            | Self::ViewFindWhere { .. }
            | Self::ViewTrimWhere { .. }
            | Self::ViewEqual { .. }
            | Self::ViewCompare { .. }
            | Self::ViewWriteByte { .. }
            | Self::ViewCopy { .. }
            | Self::SumValue { .. }
            | Self::MatchSum { .. }
            | Self::RecordValue { .. }
            | Self::RecordGet { .. }
            | Self::ProjectRecord { .. }
            | Self::AmendRecordProjection { .. }
            | Self::ReadBinaryRecord { .. }
            | Self::PatchBinaryRecord { .. }
            | Self::EncodeBinaryRecord { .. }
            | Self::BinaryRecordWidth { .. }
            | Self::RecordUpdate { .. }
            | Self::ByteViewLiteral { .. }
            | Self::ViewLen { .. }
            | Self::ViewSlice { .. }
            | Self::BufferView { .. }
            | Self::I32 { .. }
            | Self::I64 { .. }
            | Self::Bool { .. }
            | Self::Read { .. }
            | Self::I32Table { .. }
            | Self::Choose { .. }
            | Self::ChoiceIs { .. }
            | Self::ChoiceCode { .. }
            | Self::ChoiceFromCode { .. }
            | Self::LoadElement { .. }
            | Self::ArrayLen { .. }
            | Self::ArrayBorrow { .. }
            | Self::ArtifactBorrow { .. }
            | Self::FileBorrow { .. }
            | Self::ByteAt { .. }
            | Self::ByteLen { .. }
            | Self::FoldView { .. }
            | Self::FoldFile { .. }
            | Self::FoldLinePair { .. }
            | Self::PolicyPath(_)
            | Self::IfValue { .. }
            | Self::IntegerDivision { .. }
            | Self::Binary { .. }
            | Self::Call { .. }
            | Self::SealBytes { .. }
            | Self::BuildArtifact { .. }
            | Self::UnsafeCCall { .. }
            | Self::Hole { .. } => Role::Expression,
            Self::PolicyPathDefinition { .. } => Role::PolicyPathDefinition,
            Self::Requirement { .. } => Role::Requirement,
        }
    }

    pub fn children(&self, mut visit: impl FnMut(Id, Role)) {
        macro_rules! child {
            ($id:expr, $role:ident) => {
                visit(*$id, Role::$role)
            };
        }
        macro_rules! ignore {
            ($id:expr $(, $kind:ident $(, $access:ident)?)?) => {
                let _ = $id;
            };
        }
        node_edges!(self, child, ignore, ignore, ignore, as_deref);
    }

    pub(crate) fn dependencies(&self, mut visit: impl FnMut(Id)) {
        self.edges(|id, _, _| visit(id));
    }

    /// Follow code, types, and constructive declarations. A requirement's
    /// targets describe its scope and are not implementation dependencies.
    pub(crate) fn implementation_dependencies(&self, visit: impl FnMut(Id)) {
        if !matches!(self, Self::Requirement { .. }) {
            self.dependencies(visit);
        }
    }

    /// Policy references affect the choice but carry no executable code.
    pub(crate) fn executable_dependencies(&self, mut visit: impl FnMut(Id)) {
        self.edges(|id, kind, _| {
            if !matches!(
                kind,
                EdgeKind::FilePolicy | EdgeKind::ModuleContract | EdgeKind::ParameterRole
            ) {
                visit(id);
            }
        });
    }

    pub(crate) fn visit_possible_local_writes(&self, mut visit: impl FnMut(Id)) {
        self.edges(|id, _, may_write| {
            if may_write {
                visit(id);
            }
        });
    }

    pub(super) fn edges(&self, mut visit: impl FnMut(Id, EdgeKind, bool)) {
        let ordinary = if matches!(self, Self::Requirement { .. }) {
            EdgeKind::Requirement
        } else {
            EdgeKind::Reference
        };
        // A reference to a local may be a destination unless the edge is
        // explicitly marked as reading the value, as with a fold capture.
        macro_rules! reference {
            ($id:expr) => {
                visit(*$id, ordinary, true)
            };
            ($id:expr, $kind:ident) => {
                visit(*$id, EdgeKind::$kind, true)
            };
            ($id:expr, $kind:ident, read) => {
                visit(*$id, EdgeKind::$kind, false)
            };
        }
        macro_rules! child {
            ($id:expr, $role:ident) => {
                visit(*$id, EdgeKind::Containment, false)
            };
        }
        macro_rules! permissions {
            ($entries:expr) => {
                for entry in $entries {
                    permission_reference!(entry, reference);
                }
            };
        }
        macro_rules! literal {
            ($fields:expr, fields) => {
                ReturnValue::field_references($fields, &mut |id, kind| {
                    visit(id, kind.unwrap_or(ordinary), true)
                });
            };
            ($value:expr, $kind:ident) => {
                $value.references(&mut |id, kind| visit(id, kind.unwrap_or(ordinary), true));
            };
        }
        node_edges!(self, child, reference, permissions, literal, as_deref);
    }

    pub(crate) fn map_ids(&mut self, mut map: impl FnMut(Id) -> Id) {
        macro_rules! reference {
            ($id:expr $(, $kind:ident $(, $access:ident)?)?) => {
                *$id = map(*$id)
            };
        }
        macro_rules! child {
            ($id:expr, $role:ident) => {
                reference!($id)
            };
        }
        macro_rules! permissions {
            ($entries:expr) => {
                *$entries = std::mem::take($entries)
                    .into_iter()
                    .map(|mut item| {
                        permission_reference!(&mut item, reference);
                        item
                    })
                    .collect();
            };
        }
        macro_rules! literal {
            ($fields:expr, fields) => {
                ReturnValue::map_fields($fields, &mut map);
            };
            ($value:expr, $kind:ident) => {
                $value.map_ids(&mut map);
            };
        }
        node_edges!(self, child, reference, permissions, literal, as_deref_mut);
        if let Self::Requirement {
            postcondition: Some(postcondition),
            ..
        } = self
        {
            match postcondition.as_mut() {
                ApprovedPostcondition::Determined(result) => result.determined_by.sort_unstable(),
                ApprovedPostcondition::KeepsFields { keeps_fields } => {
                    keeps_fields.except.sort_unstable()
                }
                ApprovedPostcondition::Predicate { .. } | ApprovedPostcondition::Pinned { .. } => {}
            }
        }
    }
}
