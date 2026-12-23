mod call;
pub(crate) use call::{CallArguments, CallInvocation};

mod binary64;
mod binary_layout;
pub(crate) mod c_abi;
mod command_line;
mod dependencies;
mod incoming;
mod node_table;
mod predicate;
mod publication;
mod record_projection;
mod signed64;
mod stream_check;

pub use binary_layout::{
    BinaryField, BinaryLayoutMember, BinaryObservation, BinaryReadOutcome, ByteOrder,
};
pub(crate) use binary_layout::{BinaryLayout, BinaryLayouts, BinaryPlacement};
pub use binary64::Binary64;
pub(crate) use command_line::{
    BoundArgument, BoundArgumentValue, BoundArguments, CliArgumentParser, CliChoice,
    CommandLineRef, EntryInterface, valid_fixture_argument,
};
pub(crate) use dependencies::{same_function_dependencies, same_function_slice};
pub(crate) use node_table::{DeclarationKind, NodeTable};
pub(crate) use predicate::{
    BoundEquation, PredicateArgument, ResultEquation, direct_result, predicate_arguments,
};
pub use predicate::{PredicateObservation, PredicatePin};
pub(crate) use publication::{
    OutputPaths, OutputPublication, OutputVerification, PublicationSource, PublicationSuccess,
    ReturnedArtifact,
};
pub(crate) use record_projection::{AffineForm, RecordProjection};
pub use record_projection::{ProjectionOutcome, ProjectionRow};
pub(crate) use stream_check::StreamCheck;

use crate::check::Analysis;
use serde::{Deserialize, Serialize};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fmt,
    sync::Arc,
};

pub const FORMAT: u32 = 1;
pub const BYTE_LIMIT: usize = 8 * 1024 * 1024;
pub(crate) const MAX_PROTECTED_INPUTS: usize = 16;
pub(crate) const MAX_EXACT_JSON_INTEGER: u64 = (1 << 53) - 1;
pub const USAGE_EXIT: u8 = 64;

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(transparent)]
pub struct Id(#[schemars(range(min = 1))] pub u32);

impl fmt::Display for Id {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub(crate) enum FileEffect {
    Read,
    Write,
    ReadRelative,
}

impl FileEffect {
    pub(crate) const ALL: [Self; 3] = [Self::Read, Self::Write, Self::ReadRelative];
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(crate) enum StandardStream {
    Stdout,
    Stderr,
}

impl StandardStream {
    pub(crate) const ALL: [Self; 2] = [Self::Stdout, Self::Stderr];

    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Stdout => "stdout",
            Self::Stderr => "stderr",
        }
    }

    pub(crate) fn index(self) -> usize {
        match self {
            Self::Stdout => 0,
            Self::Stderr => 1,
        }
    }
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum FilePermission {
    Any(FileEffect),
    Parameter { effect: FileEffect, parameter: Id },
    Argument { effect: FileEffect, argument: u32 },
    Role { effect: FileEffect, role: Id },
}

impl FilePermission {
    pub(crate) fn role(self) -> Option<Id> {
        match self {
            Self::Role { role, .. } => Some(role),
            _ => None,
        }
    }

    pub(crate) fn invalid_role(self, graph: &Graph) -> Option<Id> {
        self.role()
            .filter(|&role| graph.parameter_role_type(role) != Some(Type::Path))
    }

    /// Bind position and role permissions to a concrete path formal.
    /// The caller checks the scope of explicit parameter IDs.
    pub(crate) fn for_parameters(self, graph: &Graph, params: &[Id]) -> Option<Self> {
        match self {
            Self::Argument { effect, argument } => {
                let &parameter = params.get(argument as usize)?;
                matches!(
                    graph.nodes.get(&parameter),
                    Some(Node::Parameter { ty: Type::Path, .. })
                )
                .then_some(Self::Parameter { effect, parameter })
            }
            Self::Role { effect, role } => Some(Self::Parameter {
                effect,
                parameter: graph.role_parameter(params, role, Type::Path)?.1,
            }),
            permission => Some(permission),
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(crate) enum FileEffectPolicy {
    Always(BTreeSet<FilePermission>),
    Conditional(ConditionalFileEffects),
}

impl FileEffectPolicy {
    pub(crate) fn permissions(&self) -> &BTreeSet<FilePermission> {
        match self {
            Self::Always(permissions) => permissions,
            Self::Conditional(rule) => &rule.allow,
        }
    }

    pub(crate) fn roles(&self) -> impl Iterator<Item = Id> {
        let guard = match self {
            Self::Conditional(ConditionalFileEffects {
                when: BooleanCondition::Role { role, .. },
                ..
            }) => Some(*role),
            _ => None,
        };
        self.permissions()
            .iter()
            .filter_map(|permission| permission.role())
            .chain(guard)
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ConditionalFileEffects {
    pub when: BooleanCondition,
    pub allow: BTreeSet<FilePermission>,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum BooleanCondition {
    Parameter { parameter: Id, equals: bool },
    Argument { argument: u32, equals: bool },
    Role { role: Id, equals: bool },
}

impl BooleanCondition {
    pub(crate) fn invalid_role(self, graph: &Graph) -> Option<Id> {
        match self {
            Self::Role { role, .. } if graph.parameter_role_type(role) != Some(Type::Bool) => {
                Some(role)
            }
            _ => None,
        }
    }

    pub(crate) fn for_parameters(self, graph: &Graph, params: &[Id]) -> Option<(usize, Id, bool)> {
        let (position, equals) = match self {
            Self::Parameter { parameter, equals } => {
                (params.iter().position(|&id| id == parameter)?, equals)
            }
            Self::Argument { argument, equals } => (argument as usize, equals),
            Self::Role { role, equals } => {
                let (position, parameter) = graph.role_parameter(params, role, Type::Bool)?;
                return Some((position, parameter, equals));
            }
        };
        let &parameter = params.get(position)?;
        matches!(
            graph.nodes.get(&parameter),
            Some(Node::Parameter { ty: Type::Bool, .. })
        )
        .then_some((position, parameter, equals))
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct FileReadLimit {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parameter: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<Id>,
    pub max_bytes: u32,
    #[serde(default, skip_serializing_if = "ReadLimitScope::is_per_read")]
    pub scope: ReadLimitScope,
}

#[derive(Clone, Copy)]
pub(crate) struct BoundFileReadLimit {
    pub parameter: Option<Id>,
    pub max_bytes: u32,
    pub scope: ReadLimitScope,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileInputRange {
    pub input: Id,
    pub offset: Id,
    pub length: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileInputSection {
    pub range: FileInputRange,
    pub status: Id,
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct ArtifactOutcome {
    pub sum: Id,
    pub built: Id,
    pub failed: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ArtifactFailure {
    pub status: Id,
    pub body: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RelativeFileRead {
    pub directory: Id,
    pub name: Id,
    pub length: Id,
    pub status: Id,
}

#[derive(
    Clone,
    Copy,
    Debug,
    Default,
    Deserialize,
    Eq,
    Ord,
    PartialEq,
    PartialOrd,
    Serialize,
    schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ReadLimitScope {
    #[default]
    PerRead,
    PerInvocation,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct CallScope {
    #[schemars(length(min = 1), extend("uniqueItems" = true))]
    pub(crate) modules: Vec<Id>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(extend("uniqueItems" = true))]
    pub(crate) except_callers: Vec<Id>,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ParameterSource {
    pub(crate) function: Id,
    pub(crate) parameter: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ParameterFlow {
    #[schemars(length(min = 1))]
    pub(crate) sources: Vec<ParameterSource>,
    pub(crate) target_parameter: Id,
    pub(crate) previous: Literal,
}

impl ReadLimitScope {
    fn is_per_read(&self) -> bool {
        *self == Self::PerRead
    }
}

macro_rules! named_type {
    ($id:pat) => {
        Type::Record($id)
            | Type::BorrowedRecord($id)
            | Type::Choice($id)
            | Type::ArrayView($id)
            | Type::Sum($id)
    };
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum Type {
    I32,
    I64,
    F64,
    Bool,
    Path,
    Size,
    ByteView,
    ByteOutput,
    OwnedBytes,
    OwnedArtifact,
    ArtifactView,
    ArtifactOutput,
    FileView,
    ArrayView(Id),
    LineIndexView(LineIndexKind),
    Record(Id),
    BorrowedRecord(Id),
    Sum(Id),
    Choice(Id),
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum LineIndexKind {
    Flag,
    Bytes,
}

impl Type {
    pub(crate) fn is_native_scalar(self) -> bool {
        matches!(
            self,
            Self::I32 | Self::I64 | Self::F64 | Self::Bool | Self::Size | Self::Choice(_)
        )
    }

    pub(crate) fn integer_width(self) -> Option<u32> {
        match self {
            Self::I32 => Some(32),
            Self::I64 | Self::Size => Some(64),
            _ => None,
        }
    }

    pub(crate) fn signed_minimum(self) -> Option<i64> {
        match self {
            Self::I32 => Some(i32::MIN.into()),
            Self::I64 => Some(i64::MIN),
            _ => None,
        }
    }

    pub(crate) fn ownership_loan(self) -> Option<Self> {
        match self {
            Self::OwnedBytes => Some(Self::ByteView),
            Self::OwnedArtifact => Some(Self::ArtifactView),
            _ => None,
        }
    }

    pub(crate) fn is_borrowed_bytes(self) -> bool {
        matches!(self, Self::ByteView | Self::ByteOutput)
    }

    pub(crate) fn is_read_only_borrow(self) -> bool {
        matches!(self, Self::ByteView | Self::BorrowedRecord(_))
    }

    pub(crate) fn record_id(self) -> Option<Id> {
        match self {
            Self::Record(record) | Self::BorrowedRecord(record) => Some(record),
            _ => None,
        }
    }

    pub(crate) fn declaration_id(self) -> Option<Id> {
        match self {
            named_type!(id) => Some(id),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum CAbiType {
    I32,
    U32,
    I64,
    Size,
    F64,
    ConstBytes,
    MutableBytes,
    ConstU8Bytes,
    MutableU8Bytes,
    ConstCharBytes,
    MutableCharBytes,
}

impl CAbiType {
    pub(crate) const SCALARS: [Self; 5] = [Self::I32, Self::U32, Self::I64, Self::Size, Self::F64];

    pub(crate) fn is_release_status(self) -> bool {
        matches!(self, Self::I32 | Self::U32 | Self::I64 | Self::Size)
    }

    pub(crate) fn c_spelling(self) -> &'static str {
        match self {
            Self::I32 => "int32_t",
            Self::U32 => "uint32_t",
            Self::I64 => "int64_t",
            Self::Size => "size_t",
            Self::F64 => "double",
            Self::ConstBytes => "const void *",
            Self::MutableBytes => "void *",
            Self::ConstU8Bytes => "const uint8_t *",
            Self::MutableU8Bytes => "uint8_t *",
            Self::ConstCharBytes => "const char *",
            Self::MutableCharBytes => "char *",
        }
    }

    pub(crate) fn is_acquisition_parameter(self) -> bool {
        let ty = self.graph_type();
        ty.is_native_scalar() || ty == Type::ByteView
    }

    pub fn graph_type(self) -> Type {
        match self {
            Self::I32 | Self::U32 => Type::I32,
            Self::I64 => Type::I64,
            Self::Size => Type::Size,
            Self::F64 => Type::F64,
            Self::ConstBytes | Self::ConstU8Bytes | Self::ConstCharBytes => Type::ByteView,
            Self::MutableBytes | Self::MutableU8Bytes | Self::MutableCharBytes => Type::ByteOutput,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CSignature {
    pub params: Vec<CAbiType>,
    pub returns: CAbiType,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CBufferResult {
    pub record: Id,
    pub returned: Id,
    #[schemars(length(min = 1))]
    pub lengths: Vec<CLengthResult>,
}

impl CBufferResult {
    pub(crate) fn length_field(&self, parameter: usize) -> Option<Id> {
        self.lengths
            .iter()
            .find(|length| length.parameter == parameter)
            .map(|length| length.field)
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CLengthResult {
    pub parameter: usize,
    pub field: Id,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CResourceBorrow {
    pub resource: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub argument: Option<usize>,
}

impl CResourceBorrow {
    pub(crate) fn acquisition_position(self) -> usize {
        self.argument.unwrap_or(0)
    }
}

pub(crate) const C_VOID_RESOURCE_TAG: &str = "void";

pub(crate) fn c_resource_pointer(tag: &str) -> Cow<'_, str> {
    if tag == C_VOID_RESOURCE_TAG {
        Cow::Borrowed("void *")
    } else {
        Cow::Owned(format!("struct {tag} *"))
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CReleaseRetry {
    pub retained_result: Literal,
    #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
    pub fallback: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fallback_returns: Option<CAbiType>,
}

#[derive(
    Clone,
    Copy,
    Debug,
    Default,
    Deserialize,
    Eq,
    Ord,
    PartialEq,
    PartialOrd,
    Serialize,
    schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum CLengthEncoding {
    #[default]
    Size,
    I32,
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(tag = "part", rename_all = "snake_case", deny_unknown_fields)]
pub enum CArgument {
    Value {
        parameter: usize,
    },
    Address {
        parameter: usize,
    },
    Length {
        parameter: usize,
        #[serde(default)]
        encoding: CLengthEncoding,
    },
    Resource,
}

impl CArgument {
    pub(crate) fn natural(
        params: impl ExactSizeIterator<Item = CAbiType>,
        resource_position: Option<usize>,
    ) -> Vec<Self> {
        let count = params.len();
        let mut result = Vec::new();
        for (parameter, ty) in params.enumerate() {
            if resource_position == Some(parameter) {
                result.push(Self::Resource);
            }
            if ty.graph_type().is_borrowed_bytes() {
                result.push(Self::Address { parameter });
                result.push(Self::Length {
                    parameter,
                    encoding: CLengthEncoding::Size,
                });
            } else {
                result.push(Self::Value { parameter });
            }
        }
        if resource_position == Some(count) {
            result.push(Self::Resource);
        }
        result
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CArgumentLayout {
    pub arguments: Vec<CArgument>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_overflow: Option<Literal>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CExportLayout {
    pub arguments: Vec<CArgument>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_negative_length: Option<Literal>,
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
pub enum NativeTarget {
    #[serde(rename = "aarch64-apple-darwin")]
    MacArm64,
    #[serde(rename = "x86_64-apple-darwin")]
    MacX86_64,
    #[serde(rename = "aarch64-unknown-linux-gnu")]
    LinuxAarch64Gnu,
    #[serde(rename = "x86_64-unknown-linux-gnu")]
    LinuxX86_64Gnu,
}

pub(crate) type ArchiveTargets = BTreeMap<NativeTarget, String>;

pub(crate) fn archive_targets<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<ArchiveTargets>, D::Error> {
    deserialize_unique_keys(deserializer).map(Some)
}

pub(crate) enum ArchiveSource<'a> {
    Single(&'a str),
    Targets(&'a ArchiveTargets),
}

impl<'a> ArchiveSource<'a> {
    pub fn digest(self, target: NativeTarget) -> Option<&'a str> {
        match self {
            Self::Single(digest) => Some(digest),
            Self::Targets(targets) => targets.get(&target).map(String::as_str),
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub enum ArchivePin {
    Digest(
        #[schemars(regex(pattern = crate::digest::SHA256_PATTERN), length(min = crate::digest::HEX_LEN, max = crate::digest::HEX_LEN))]
         String,
    ),
    Shared {
        dependency: Id,
    },
}

#[derive(Clone, Copy)]
pub(crate) enum CSignatureRef<'a> {
    Legacy(u32),
    Typed(
        &'a CSignature,
        Option<&'a CBufferResult>,
        Option<&'a CExportLayout>,
    ),
}

impl<'a> CSignatureRef<'a> {
    pub fn typed(signature: &'a CSignature, result: Option<&'a CBufferResult>) -> Self {
        Self::Typed(signature, result, None)
    }

    pub fn declared(
        arity: Option<u32>,
        signature: Option<&'a CSignature>,
        result: Option<&'a CBufferResult>,
        layout: Option<&'a CExportLayout>,
    ) -> Option<Self> {
        match (arity, signature, result, layout) {
            (Some(count), None, None, None) => Some(Self::Legacy(count)),
            (None, Some(signature), result, layout) => Some(Self::Typed(signature, result, layout)),
            _ => None,
        }
    }

    pub fn params(self) -> impl ExactSizeIterator<Item = CAbiType> + 'a {
        let count = match self {
            Self::Legacy(count) => count as usize,
            Self::Typed(signature, ..) => signature.params.len(),
        };
        (0..count).map(move |index| match self {
            Self::Legacy(_) => CAbiType::I32,
            Self::Typed(signature, ..) => signature.params[index],
        })
    }

    pub fn returns(self) -> CAbiType {
        match self {
            Self::Legacy(_) => CAbiType::I32,
            Self::Typed(signature, ..) => signature.returns,
        }
    }

    pub fn result(self) -> Option<&'a CBufferResult> {
        match self {
            Self::Legacy(_) => None,
            Self::Typed(_, result, _) => result,
        }
    }

    pub fn graph_returns(self) -> Type {
        self.result().map_or(self.returns().graph_type(), |result| {
            Type::Record(result.record)
        })
    }

    pub fn abi_parameters(self) -> impl ExactSizeIterator<Item = (CAbiType, bool)> + 'a {
        self.params()
            .enumerate()
            .map(move |(index, ty)| (ty, self.passes_length_by_reference(index)))
    }

    pub fn public_layout(self) -> Option<&'a CExportLayout> {
        match self {
            Self::Typed(_, _, layout) => layout,
            Self::Legacy(_) => None,
        }
    }

    pub fn public_arguments(self) -> Cow<'a, [CArgument]> {
        self.c_arguments(
            None,
            self.public_layout()
                .map(|layout| layout.arguments.as_slice()),
        )
    }

    pub fn on_negative_length(self) -> Option<Literal> {
        self.public_layout()
            .and_then(|layout| layout.on_negative_length)
    }

    pub(crate) fn same_public_layout(self, other: CSignatureRef<'_>) -> bool {
        match (self.public_layout(), other.public_layout()) {
            (None, None) => true,
            (Some(before), Some(after)) => before == after,
            _ => {
                self.public_arguments() == other.public_arguments()
                    && self.on_negative_length() == other.on_negative_length()
            }
        }
    }

    pub(crate) fn same_result_mapping(self, other: CSignatureRef<'_>) -> bool {
        match (self.result(), other.result()) {
            (None, None) => true,
            (Some(source), Some(target)) => {
                source.record == target.record
                    && source.returned == target.returned
                    && source.lengths.len() == target.lengths.len()
                    && source
                        .lengths
                        .iter()
                        .all(|length| target.length_field(length.parameter) == Some(length.field))
            }
            _ => false,
        }
    }

    pub fn passes_length_by_reference(self, parameter: usize) -> bool {
        self.result()
            .and_then(|result| result.length_field(parameter))
            .is_some()
    }

    pub fn c_arguments(
        self,
        borrow: Option<CResourceBorrow>,
        explicit: Option<&'a [CArgument]>,
    ) -> Cow<'a, [CArgument]> {
        if let Some(arguments) = explicit {
            return Cow::Borrowed(arguments);
        }
        let resource_position = borrow.map(|borrow| borrow.argument.unwrap_or(self.params().len()));
        Cow::Owned(CArgument::natural(self.params(), resource_position))
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FieldValue {
    pub field: Id,
    pub value: Id,
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(untagged, deny_unknown_fields)]
pub enum Literal {
    Integer(i32),
    Boolean(bool),
    Choice(ChoiceLiteral),
    Size {
        #[serde(with = "size_value")]
        #[schemars(with = "size_value::Wire")]
        size: u64,
    },
    F64 {
        f64: Binary64,
    },
    I64 {
        #[serde(with = "signed64")]
        #[schemars(with = "signed64::Wire")]
        i64: i64,
    },
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ChoiceLiteral {
    pub choice: Id,
    pub variant: Id,
}

impl<'de> Deserialize<'de> for ChoiceLiteral {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        // Keep two-byte fixtures distinct from choice literals in untagged input.
        let mut fields = deserialize_unique_keys::<_, String, Id>(deserializer)?;
        match (fields.remove("choice"), fields.remove("variant")) {
            (Some(choice), Some(variant)) if fields.is_empty() => Ok(Self { choice, variant }),
            _ => Err(serde::de::Error::custom(
                "a choice literal needs choice and variant IDs",
            )),
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct JsonField {
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub value: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileEmission {
    pub value: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileWordPatch {
    pub offset: u32,
    pub format: WordFormat,
    pub value: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
}

impl FileWordPatch {
    pub(crate) fn end(&self) -> u64 {
        u64::from(self.offset) + self.format.width()
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileTransform {
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub candidate: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub path: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artifact: Option<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub stdout: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stdout_when: Option<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub stdout_on_dash: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stdout_used: Option<Id>,
    #[serde(with = "size_value")]
    #[schemars(with = "size_value::Wire")]
    pub max_bytes: u64,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub copy_input: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub encode_layout: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub copy_prefix: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub copy_suffix: Option<Id>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub prefix_patch: Vec<FileWordPatch>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub suffix_patch: Vec<FileWordPatch>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub on_byte: Vec<FileEmission>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub keep_line: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line_fallback: Option<LineFallback>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1, max = STDOUT_FRAME_LIMIT))]
    pub stdout_frame_max_bytes: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line_range: Option<LineRange>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line_view: Option<Id>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(length(max = LINE_PART_LIMIT))]
    pub line_parts: Vec<LinePart>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line_splice: Option<LineSplice>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line_counts: Option<LineCounts>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub count_keys: Option<Box<LineKeyCounts>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub on_end: Vec<FileEmission>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reject_when: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(
        description = "On reject_when or accept rejection, save the fold state to a distinct mutable local of that type. Requires status. Capacity, I/O and independent validation failures leave it unchanged."
    )]
    pub rejected_state: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub accept: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub validation: Option<FileValidation>,
}

impl FileTransform {
    pub(crate) fn destination(&self) -> Option<FoldDestination> {
        FoldDestination::select(
            self.path,
            self.artifact,
            self.candidate,
            self.stdout,
            self.stdout_on_dash,
        )
    }

    pub(crate) fn line_extent(&self) -> Option<&LineRange> {
        self.line_range
            .as_ref()
            .or_else(|| self.line_splice.as_ref().map(|splice| &splice.range))
    }
}

#[derive(Clone, Copy)]
pub(crate) enum FoldDestination {
    Path {
        expression: Id,
        stdout_on_dash: bool,
    },
    Artifact(Id),
    Candidate,
    Stdout,
}

impl FoldDestination {
    fn select(
        path: Option<Id>,
        artifact: Option<Id>,
        candidate: bool,
        stdout: bool,
        stdout_on_dash: bool,
    ) -> Option<Self> {
        match (path, artifact, candidate, stdout) {
            (Some(expression), None, false, false) => Some(Self::Path {
                expression,
                stdout_on_dash,
            }),
            (None, Some(artifact), false, false) if !stdout_on_dash => {
                Some(Self::Artifact(artifact))
            }
            (None, None, true, false) if !stdout_on_dash => Some(Self::Candidate),
            (None, None, false, true) if !stdout_on_dash => Some(Self::Stdout),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineFallback {
    pub prefix_lines: u32,
    pub disabled_by: Id,
    pub keep: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineRange {
    pub start: Id,
    pub end: Id,
}

pub(crate) const LINE_REPLACEMENT_LIMIT: usize = 4096;
pub(crate) const LINE_PART_LIMIT: usize = 16;
pub(crate) const STDOUT_FRAME_LIMIT: u32 = 16 * 1024;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum LinePart {
    View {
        value: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        when: Option<Id>,
    },
    Decimal {
        value: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        when: Option<Id>,
    },
    SignedDecimal {
        value: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        when: Option<Id>,
    },
    Literal {
        #[schemars(length(max = LINE_REPLACEMENT_LIMIT))]
        bytes: Vec<u8>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        when: Option<Id>,
    },
}

impl LinePart {
    pub(crate) fn condition(&self) -> Option<Id> {
        match self {
            Self::View { when, .. }
            | Self::Decimal { when, .. }
            | Self::SignedDecimal { when, .. }
            | Self::Literal { when, .. } => *when,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineSplice {
    pub range: LineRange,
    #[schemars(length(max = LINE_REPLACEMENT_LIMIT))]
    pub replacement: Vec<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineCounts {
    pub kept: Id,
    pub skipped: Id,
}

pub(crate) const LINE_KEY_LIMIT: u32 = 16_384;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineKeyCounts {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub group_by: Option<Id>,
    #[schemars(range(min = 1, max = LINE_KEY_LIMIT))]
    pub max_keys: u32,
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub max_key_bytes: u32,
    pub key: Id,
    pub count: Id,
    #[schemars(length(min = 1, max = LINE_PART_LIMIT))]
    pub parts: Vec<LinePart>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileValidation {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub enabled: Option<Id>,
    pub initial: Id,
    pub state: Id,
    pub update: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reject_when: Option<Id>,
    pub accept: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BlockInput {
    pub binding: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub width: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub prefix_bytes: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub request: Option<BlockRequest>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub layout: Option<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub decode: bool,
}

pub(crate) enum BlockShape<'a> {
    Fixed { width: u32, prefix: Option<u32> },
    Requested(&'a BlockRequest),
    Framed { layout: Id, decode: bool },
}

impl BlockInput {
    pub(crate) fn shape(&self) -> Option<BlockShape<'_>> {
        match (
            self.width,
            self.prefix_bytes,
            self.request.as_ref(),
            self.layout,
        ) {
            (Some(width), prefix, None, None) if !self.decode => {
                Some(BlockShape::Fixed { width, prefix })
            }
            (None, None, Some(request), None) if !self.decode => {
                Some(BlockShape::Requested(request))
            }
            (None, None, None, Some(layout)) => Some(BlockShape::Framed {
                layout,
                decode: self.decode,
            }),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BlockRequest {
    pub bytes: Id,
    pub complete: Id,
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub fragment_bytes: u32,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineInput {
    pub binding: Id,
    #[schemars(range(max = BYTE_LIMIT))]
    pub max_bytes: u32,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub captures: Vec<LineCapture>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub terminated: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub boundary: Option<LineBoundary>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ordinal: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub previous: Option<LinePrevious>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub projection: Option<LineProjection>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub collect_index: Option<LineIndexCollection>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub index_capture: Option<LineIndexCapture>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineIndexCapture {
    pub binding: Id,
    pub from: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub probe: Option<LineIndexProbe>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineIndexProbe {
    pub key: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
    pub present: Id,
    pub value: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineIndexPayload {
    pub value: Id,
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub max_bytes: u32,
}

pub(crate) const LINE_INDEX_LIMIT: u32 = 262_144;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineIndexCollection {
    pub key: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub flag: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload: Option<LineIndexPayload>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reject_when: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub accept: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rejected_state: Option<Id>,
    #[schemars(range(min = 1, max = LINE_INDEX_LIMIT))]
    pub max_entries: u32,
    #[schemars(range(min = 1, max = BYTE_LIMIT))]
    pub max_key_bytes: u32,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineProjection {
    pub binding: Id,
    pub value: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineInput {
    pub path: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stdin_max_bytes: Option<u32>,
    pub binding: Id,
    pub present: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub terminated: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub advance: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub previous: Option<LinePrevious>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub projection: Option<PairedLineProjection>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineProjection {
    pub binding: Id,
    pub value: Id,
    pub absent: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub previous: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LinePrevious {
    pub binding: Id,
    pub present: Id,
}

/// Both input streams are strictly increasing under one shared key function.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineOrder {
    pub row: Id,
    pub key: Id,
    pub sum: Id,
    pub success: Id,
    pub left_selected: Id,
    pub right_selected: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub selected_key: Option<Id>,
}

impl PairedLineOrder {
    pub(crate) fn key_type(&self, graph: &Graph) -> Option<Type> {
        let key = graph.sum_payload(self.sum, self.success)??;
        matches!(key, Type::I32 | Type::I64 | Type::Size).then_some(key)
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineOutcome {
    pub sum: Id,
    pub complete: Id,
    pub failed: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub key_error: Option<PairedKeyError>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedKeyError {
    pub rejected: Id,
    pub duplicate: Id,
    pub descending: Id,
    pub right: Id,
    pub ordinal: Id,
}

impl PairedKeyError {
    pub(crate) fn variants(&self) -> [Id; 3] {
        [self.rejected, self.duplicate, self.descending]
    }

    pub(crate) fn record(&self, graph: &Graph, sum: Id) -> Option<Id> {
        let Type::Record(record) = graph.sum_payload(sum, self.rejected)?? else {
            return None;
        };
        let fields = graph.record_fields(record)?;
        (fields.len() == 2
            && fields.contains(&self.right)
            && fields.contains(&self.ordinal)
            && graph.nodes[&self.right].declared_type() == Some(Type::Bool)
            && graph.nodes[&self.ordinal].declared_type() == Some(Type::Size)
            && self
                .variants()
                .into_iter()
                .all(|variant| graph.sum_payload(sum, variant) == Some(Some(Type::Record(record)))))
        .then_some(record)
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineOutput {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub path: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artifact: Option<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub candidate: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub stdout_on_dash: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stdout_used: Option<Id>,
    #[serde(with = "size_value")]
    #[schemars(with = "size_value::Wire")]
    pub max_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub keep_left: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub keep_right: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub render: Option<PairedLineRender>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reject_when: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rejected_state: Option<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub ensure_lf: bool,
}

impl PairedLineOutput {
    pub(crate) fn destination(&self) -> Option<FoldDestination> {
        FoldDestination::select(
            self.path,
            self.artifact,
            self.candidate,
            false,
            self.stdout_on_dash,
        )
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PairedLineRender {
    pub when: Id,
    #[schemars(length(max = LINE_PART_LIMIT))]
    pub parts: Vec<LinePart>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineBoundary {
    pub state: Id,
    pub initial: Id,
    pub chunk: Id,
    pub update: Id,
    pub offset: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub observed: Option<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fold_state: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LineCapture {
    pub binding: Id,
    pub from: Id,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub enum Delegation {
    Default {
        function: Id,
        default: Literal,
    },
    Bound {
        function: Id,
        argument: usize,
        value: Literal,
    },
    Projection {
        function: Id,
        project: Id,
    },
    Field {
        function: Id,
        field: Id,
    },
    Packed {
        function: Id,
        pack: ArgumentPack,
    },
    BytePipeline {
        function: Id,
        views: Vec<usize>,
    },
    FileProjection {
        function: Id,
        #[schemars(range(min = 1, max = BYTE_LIMIT))]
        max_buffer_bytes: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        output: Option<FileReportOutput>,
    },
    Dispatch {
        flag: Id,
        when_false: Id,
        when_true: Id,
    },
}

impl Delegation {
    pub(crate) fn delegates(&self) -> impl Iterator<Item = Id> {
        let (first, second) = match *self {
            Self::Default { function, .. }
            | Self::Bound { function, .. }
            | Self::Projection { function, .. }
            | Self::Field { function, .. }
            | Self::Packed { function, .. }
            | Self::BytePipeline { function, .. }
            | Self::FileProjection { function, .. } => (function, None),
            Self::Dispatch {
                when_false,
                when_true,
                ..
            } => (when_false, Some(when_true)),
        };
        std::iter::once(first).chain(second)
    }

    pub(crate) fn fixed_argument(&self, forwarded: usize) -> Option<(usize, Literal)> {
        match *self {
            Self::Default { default, .. } => Some((forwarded, default)),
            Self::Bound {
                argument, value, ..
            } if argument <= forwarded => Some((argument, value)),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileReportOutput {
    pub accept: Id,
    pub fields: Vec<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ArgumentPack {
    pub start: usize,
    pub record: Id,
    #[schemars(length(min = 2), extend("uniqueItems" = true))]
    pub fields: Vec<Id>,
}

impl ArgumentPack {
    pub(crate) fn range(&self, arity: usize) -> Option<std::ops::Range<usize>> {
        let end = self.start.checked_add(self.fields.len())?;
        (self.fields.len() >= 2 && end <= arity).then_some(self.start..end)
    }

    pub(crate) fn matches(&self, graph: &Graph, inputs: impl Iterator<Item = Type>) -> bool {
        if graph.record_value_type(self.record) != Some(Type::Record(self.record)) {
            return false;
        }
        let Some(declared) = graph.record_fields(self.record) else {
            return false;
        };
        let fields: BTreeSet<_> = self.fields.iter().copied().collect();
        fields.len() == self.fields.len()
            && declared.len() == fields.len()
            && declared.iter().all(|field| fields.contains(field))
            && inputs.map(Some).eq(self
                .fields
                .iter()
                .map(|field| match graph.nodes.get(field) {
                    Some(Node::RecordField { ty, .. }) => Some(*ty),
                    _ => None,
                }))
    }
}

/// Rebind calls to one public function while running this example.
#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(deny_unknown_fields)]
pub struct Substitution {
    pub function: Id,
    pub replacement: Id,
}

impl Literal {
    pub fn from_node(node: &Node) -> Option<Self> {
        match node {
            Node::I32 { value } => Some(Self::Integer(*value)),
            Node::I64 { value } => Some(Self::I64 { i64: *value }),
            Node::Bool { value } => Some(Self::Boolean(*value)),
            Node::Choose { choice, variant } => Some(Self::Choice(ChoiceLiteral {
                choice: *choice,
                variant: *variant,
            })),
            Node::Size { value } => Some(Self::Size { size: *value }),
            Node::F64 { value } => Some(Self::F64 { f64: *value }),
            _ => None,
        }
    }

    pub fn node(self) -> Node {
        match self {
            Self::Integer(value) => Node::I32 { value },
            Self::I64 { i64 } => Node::I64 { value: i64 },
            Self::Boolean(value) => Node::Bool { value },
            Self::Choice(ChoiceLiteral { choice, variant }) => Node::Choose { choice, variant },
            Self::Size { size } => Node::Size { value: size },
            Self::F64 { f64 } => Node::F64 { value: f64 },
        }
    }

    pub fn ty(self) -> Type {
        match self {
            Self::Integer(_) => Type::I32,
            Self::Boolean(_) => Type::Bool,
            Self::Choice(literal) => Type::Choice(literal.choice),
            Self::Size { .. } => Type::Size,
            Self::F64 { .. } => Type::F64,
            Self::I64 { .. } => Type::I64,
        }
    }

    pub fn matches(self, node: &Node) -> Option<bool> {
        Self::from_node(node)
            .filter(|actual| actual.ty() == self.ty())
            .map(|actual| actual == self)
    }
}

#[derive(
    Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(untagged, deny_unknown_fields)]
pub enum ReturnValue {
    Scalar(Literal),
    Record {
        record: Id,
        #[serde(deserialize_with = "deserialize_record_fields")]
        fields: BTreeMap<Id, ReturnValue>,
    },
    Sum(SumLiteral),
}

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct SumLiteral {
    pub sum: Id,
    pub variant: Id,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload: Option<Box<ReturnValue>>,
}

impl<'de> Deserialize<'de> for SumLiteral {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Fields {
            sum: Id,
            variant: Id,
            payload: Option<Box<ReturnValue>>,
        }

        struct SumObject;
        impl<'de> serde::de::Visitor<'de> for SumObject {
            type Value = SumLiteral;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a sum literal object with sum and variant IDs")
            }

            fn visit_map<M: serde::de::MapAccess<'de>>(
                self,
                map: M,
            ) -> Result<SumLiteral, M::Error> {
                let Fields {
                    sum,
                    variant,
                    payload,
                } = Fields::deserialize(serde::de::value::MapAccessDeserializer::new(map))?;
                Ok(SumLiteral {
                    sum,
                    variant,
                    payload,
                })
            }
        }
        // Untagged enums must keep byte arrays out of the sum's object representation.
        deserializer.deserialize_map(SumObject)
    }
}

impl SumLiteral {
    fn references(&self, visit: &mut impl FnMut(Id, Option<EdgeKind>)) {
        visit(self.sum, Some(EdgeKind::Type));
        visit(self.variant, None);
        if let Some(payload) = &self.payload {
            payload.references(visit);
        }
    }

    fn map_ids(&mut self, map: &mut impl FnMut(Id) -> Id) {
        self.sum = map(self.sum);
        self.variant = map(self.variant);
        if let Some(payload) = &mut self.payload {
            payload.map_ids(map);
        }
    }
}

fn deserialize_record_fields<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<BTreeMap<Id, ReturnValue>, D::Error> {
    let fields: BTreeMap<String, ReturnValue> = deserialize_unique_keys(deserializer)?;
    fields
        .into_iter()
        .map(|(key, value)| {
            let id = key
                .parse::<u32>()
                .ok()
                .filter(|&id| id != 0 && key == id.to_string())
                .ok_or_else(|| {
                    serde::de::Error::custom("a record field key must be a positive decimal ID")
                })?;
            Ok((Id(id), value))
        })
        .collect()
}

impl ReturnValue {
    pub fn ty(&self) -> Type {
        match self {
            Self::Scalar(value) => value.ty(),
            Self::Record { record, .. } => Type::Record(*record),
            Self::Sum(value) => Type::Sum(value.sum),
        }
    }

    pub(crate) fn scalar(&self) -> Option<Literal> {
        match self {
            Self::Scalar(value) => Some(*value),
            Self::Record { .. } | Self::Sum(_) => None,
        }
    }

    fn references(&self, visit: &mut impl FnMut(Id, Option<EdgeKind>)) {
        match self {
            Self::Scalar(Literal::Choice(literal)) => {
                visit(literal.choice, Some(EdgeKind::Type));
                visit(literal.variant, None);
            }
            Self::Scalar(_) => {}
            Self::Record { record, fields } => {
                visit(*record, None);
                Self::field_references(fields, visit);
            }
            Self::Sum(value) => value.references(visit),
        }
    }

    fn map_ids(&mut self, map: &mut impl FnMut(Id) -> Id) {
        match self {
            Self::Scalar(Literal::Choice(literal)) => {
                literal.choice = map(literal.choice);
                literal.variant = map(literal.variant);
            }
            Self::Scalar(_) => {}
            Self::Record { record, fields } => {
                *record = map(*record);
                Self::map_fields(fields, map);
            }
            Self::Sum(value) => value.map_ids(map),
        }
    }

    fn field_references(fields: &BTreeMap<Id, Self>, visit: &mut impl FnMut(Id, Option<EdgeKind>)) {
        for (&field, value) in fields {
            visit(field, None);
            value.references(visit);
        }
    }

    fn map_fields(fields: &mut BTreeMap<Id, Self>, map: &mut impl FnMut(Id) -> Id) {
        *fields = std::mem::take(fields)
            .into_iter()
            .map(|(id, mut value)| {
                value.map_ids(map);
                (map(id), value)
            })
            .collect();
    }
}

impl From<Literal> for ReturnValue {
    fn from(value: Literal) -> Self {
        Self::Scalar(value)
    }
}

#[derive(
    Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(untagged, deny_unknown_fields)]
pub enum Input {
    I32(i32),
    Bool(bool),
    Choice(ChoiceLiteral),
    Path(String),
    Bytes(#[schemars(length(max = BYTE_LIMIT))] Arc<[u8]>),
    Output {
        output: OutputFixture,
    },
    Size {
        #[serde(with = "size_value")]
        #[schemars(with = "size_value::Wire")]
        size: u64,
    },
    F64 {
        f64: Binary64,
    },
    I64 {
        #[serde(with = "signed64")]
        #[schemars(with = "signed64::Wire")]
        i64: i64,
    },
    Record {
        record: Id,
        #[serde(deserialize_with = "deserialize_record_fields")]
        fields: BTreeMap<Id, ReturnValue>,
    },
    Sum(SumLiteral),
}

impl From<ReturnValue> for Input {
    fn from(value: ReturnValue) -> Self {
        match value {
            ReturnValue::Scalar(Literal::Integer(value)) => Self::I32(value),
            ReturnValue::Scalar(Literal::Boolean(value)) => Self::Bool(value),
            ReturnValue::Scalar(Literal::Choice(value)) => Self::Choice(value),
            ReturnValue::Scalar(Literal::Size { size }) => Self::Size { size },
            ReturnValue::Scalar(Literal::F64 { f64 }) => Self::F64 { f64 },
            ReturnValue::Scalar(Literal::I64 { i64 }) => Self::I64 { i64 },
            ReturnValue::Record { record, fields } => Self::Record { record, fields },
            ReturnValue::Sum(value) => Self::Sum(value),
        }
    }
}

impl Input {
    pub(crate) fn same_value(&self, other: &Self, graph: &Graph) -> bool {
        match (self, other) {
            (
                Self::Record { record, fields },
                Self::Record {
                    record: second,
                    fields: other,
                },
            ) if record == second => graph.same_record_value(*record, fields, other),
            (Self::Sum(value), Self::Sum(other)) => graph.same_sum_value(value, other),
            _ => self == other,
        }
    }

    pub fn ty(&self) -> Type {
        match self {
            Self::I32(_) => Type::I32,
            Self::Sum(value) => Type::Sum(value.sum),
            Self::Bool(_) => Type::Bool,
            Self::Choice(literal) => Type::Choice(literal.choice),
            Self::Path(_) => Type::Path,
            Self::Bytes(_) => Type::ByteView,
            Self::Output { .. } => Type::ByteOutput,
            Self::Size { .. } => Type::Size,
            Self::F64 { .. } => Type::F64,
            Self::I64 { .. } => Type::I64,
            Self::Record { record, .. } => Type::Record(*record),
        }
    }

    pub fn cli_argument(&self) -> Option<String> {
        match self {
            Self::I32(n) => Some(n.to_string()),
            Self::I64 { i64 } => Some(i64.to_string()),
            Self::Bool(b) => Some(b.to_string()),
            Self::Path(path) => Some(path.clone()),
            Self::Bytes(_)
            | Self::Output { .. }
            | Self::Size { .. }
            | Self::F64 { .. }
            | Self::Choice(_)
            | Self::Record { .. }
            | Self::Sum(_) => None,
        }
    }
}

#[derive(
    Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(deny_unknown_fields)]
pub struct OutputFixture {
    #[schemars(length(max = BYTE_LIMIT))]
    pub initial: Arc<[u8]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(length(max = BYTE_LIMIT))]
    pub expected: Option<Arc<[u8]>>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
enum FixtureValue {
    Text(String),
    Bytes(#[schemars(length(max = BYTE_LIMIT))] Vec<u8>),
    Repeat(RepeatedByte),
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RepeatedByte {
    byte: u8,
    #[schemars(range(max = BYTE_LIMIT))]
    count: usize,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, schemars::JsonSchema)]
#[serde(from = "FixtureValue")]
pub enum FileContents {
    Literal(Vec<u8>),
    Repeat(RepeatedByte),
}

impl From<FixtureValue> for FileContents {
    fn from(value: FixtureValue) -> Self {
        match value {
            FixtureValue::Text(text) => Self::Literal(text.into_bytes()),
            FixtureValue::Bytes(bytes) => Self::Literal(bytes),
            FixtureValue::Repeat(run) => Self::Repeat(run),
        }
    }
}

// Equal initial files share a native verification run across wire encodings.
#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub enum FixtureKey<'a> {
    Literal(&'a [u8]),
    Repeat(u8, usize),
}

impl FileContents {
    pub fn len(&self) -> usize {
        match self {
            Self::Literal(bytes) => bytes.len(),
            Self::Repeat(run) => run.count,
        }
    }

    pub fn key(&self) -> FixtureKey<'_> {
        match self {
            Self::Literal(bytes) => match bytes.split_first() {
                Some((&byte, rest)) if rest.iter().all(|v| *v == byte) => {
                    FixtureKey::Repeat(byte, bytes.len())
                }
                _ => FixtureKey::Literal(bytes),
            },
            Self::Repeat(run) if run.count == 0 => FixtureKey::Literal(&[]),
            Self::Repeat(run) => FixtureKey::Repeat(run.byte, run.count),
        }
    }

    pub fn matches(&self, actual: &[u8]) -> bool {
        match self {
            Self::Literal(bytes) => bytes == actual,
            Self::Repeat(run) => {
                actual.len() == run.count && actual.iter().all(|value| *value == run.byte)
            }
        }
    }

    pub fn bytes(&self) -> std::borrow::Cow<'_, [u8]> {
        match self {
            Self::Literal(bytes) => std::borrow::Cow::Borrowed(bytes),
            Self::Repeat(run) => std::borrow::Cow::Owned(vec![run.byte; run.count]),
        }
    }
}

impl Serialize for FileContents {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            Self::Repeat(run) => run.serialize(serializer),
            Self::Literal(bytes) => match std::str::from_utf8(bytes) {
                Ok(text) => serializer.serialize_str(text),
                Err(_) => serializer.serialize_bytes(bytes),
            },
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileCheck {
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub setup: BTreeMap<String, FileContents>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub expect: BTreeMap<String, Option<FileContents>>,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum DivisionOperation {
    Quotient,
    Remainder,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum WordFormat {
    U16Le,
    U16Be,
    U32Le,
    U32Be,
}

impl WordFormat {
    pub(crate) fn width(self) -> u64 {
        match self {
            Self::U16Le | Self::U16Be => 2,
            Self::U32Le | Self::U32Be => 4,
        }
    }

    pub(crate) fn is_big_endian(self) -> bool {
        matches!(self, Self::U16Be | Self::U32Be)
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum Operator {
    Add,
    Subtract,
    Multiply,
    BitAnd,
    BitXor,
    LogicalShiftRight,
    RotateLeft,
    SizeAdd,
    SizeSubtract,
    SizeMultiply,
    SizeShiftRight,
    SizeLessThan,
    SizeEqual,
    LessThan,
    Equal,
    I64Add,
    I64Subtract,
    I64Multiply,
    I64LessThan,
    I64Equal,
    F64Add,
    F64Multiply,
    F64Equal,
    And,
    Or,
}

impl Operator {
    pub fn result(self) -> Type {
        match self {
            Self::Add
            | Self::Subtract
            | Self::Multiply
            | Self::BitAnd
            | Self::BitXor
            | Self::LogicalShiftRight
            | Self::RotateLeft => Type::I32,
            Self::SizeAdd | Self::SizeSubtract | Self::SizeMultiply | Self::SizeShiftRight => {
                Type::Size
            }
            Self::F64Add | Self::F64Multiply => Type::F64,
            Self::I64Add | Self::I64Subtract | Self::I64Multiply => Type::I64,
            Self::SizeLessThan
            | Self::SizeEqual
            | Self::LessThan
            | Self::Equal
            | Self::F64Equal
            | Self::I64LessThan
            | Self::I64Equal
            | Self::And
            | Self::Or => Type::Bool,
        }
    }

    pub fn operand(self) -> Type {
        match self {
            Self::And | Self::Or => Type::Bool,
            Self::I64Add
            | Self::I64Subtract
            | Self::I64Multiply
            | Self::I64LessThan
            | Self::I64Equal => Type::I64,
            Self::F64Add | Self::F64Multiply | Self::F64Equal => Type::F64,
            Self::SizeAdd
            | Self::SizeSubtract
            | Self::SizeMultiply
            | Self::SizeShiftRight
            | Self::SizeLessThan
            | Self::SizeEqual => Type::Size,
            _ => Type::I32,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum ApprovedResult {
    Whole(#[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))] String),
    Field {
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        commit: String,
        field: Id,
    },
    Domain {
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        commit: String,
        domain: DomainCompatibility,
    },
}

#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub(crate) enum DomainDirection {
    Extend,
    Restrict,
}

#[derive(
    Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(deny_unknown_fields)]
pub(crate) struct DomainCompatibility {
    pub(crate) accept: Id,
    pub(crate) direction: DomainDirection,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) fields: Option<Vec<Id>>,
}

impl ApprovedResult {
    pub(crate) fn commit(&self) -> &str {
        match self {
            Self::Whole(commit) | Self::Field { commit, .. } | Self::Domain { commit, .. } => {
                commit
            }
        }
    }

    pub(crate) fn field(&self) -> Option<Id> {
        match *self {
            Self::Whole(_) | Self::Domain { .. } => None,
            Self::Field { field, .. } => Some(field),
        }
    }

    pub(crate) fn domain(&self) -> Option<&DomainCompatibility> {
        match self {
            Self::Domain { domain, .. } => Some(domain),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub enum ApprovedPostcondition {
    Predicate {
        #[schemars(regex(pattern = crate::history::COMMIT_ID_PATTERN))]
        commit: String,
        // This is an allocation in the approved commit, not a current graph edge.
        predicate: Id,
    },
    Pinned {
        pinned_predicate: PredicatePin,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        observes: Vec<PredicateObservation>,
    },
    Determined(DeterminedResult),
    KeepsFields {
        keeps_fields: RecordFrame,
    },
}

impl ApprovedPostcondition {
    pub(crate) fn applies_to_exports(&self) -> bool {
        matches!(
            self,
            Self::Predicate { .. } | Self::Pinned { .. } | Self::KeepsFields { .. }
        )
    }

    pub(crate) fn is_self_contained(&self) -> bool {
        matches!(
            self,
            Self::Pinned { .. } | Self::Determined(_) | Self::KeepsFields { .. }
        )
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DeterminedResult {
    #[serde(deserialize_with = "sorted_ids")]
    #[schemars(extend("uniqueItems" = true))]
    pub determined_by: Vec<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub field: Option<Id>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RecordFrame {
    pub from: RecordFrameSource,
    #[serde(deserialize_with = "sorted_ids")]
    #[schemars(extend("uniqueItems" = true))]
    pub except: Vec<Id>,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub enum RecordFrameSource {
    Parameter(Id),
    Role { role: Id },
}

fn sorted_ids<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<Vec<Id>, D::Error> {
    let mut ids = Vec::<Id>::deserialize(deserializer)?;
    ids.sort_unstable();
    Ok(ids)
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ViewComparisonRange {
    pub left_offset: Id,
    pub right_offset: Id,
    pub length: Id,
}

pub(crate) const MAX_BYTE_RANGES: usize = 16;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum PathPolicySource {
    Requirements {
        #[schemars(length(min = 1))]
        requirements: Vec<Id>,
    },
    Definition {
        definition: Id,
    },
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum ArrayRepeat {
    Fixed(#[schemars(range(max = i32::MAX))] u32),
    Bounded {
        length: Id,
        #[schemars(range(max = i32::MAX))]
        max: u32,
    },
}

impl ArrayRepeat {
    pub(crate) fn capacity(self) -> u32 {
        match self {
            Self::Fixed(count) => count,
            Self::Bounded { max, .. } => max,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Node {
    NativeArchive {
        name: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        sha256: Option<String>,
        #[serde(
            default,
            deserialize_with = "archive_targets",
            skip_serializing_if = "Option::is_none"
        )]
        targets: Option<ArchiveTargets>,
    },
    CResource {
        /// Opaque C struct tag, or void for a handle represented by void *.
        /// Borrowing still requires the graph resource ID.
        #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
        c_tag: String,
        #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
        acquire: String,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        acquire_params: Vec<CAbiType>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        acquire_borrow: Option<CResourceBorrow>,
        #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
        release: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        release_returns: Option<CAbiType>,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        require_release_result: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        release_retry: Option<CReleaseRetry>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        archive: Option<ArchivePin>,
    },
    CImport {
        #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
        symbol: String,
        signature: CSignature,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        archive: Option<ArchivePin>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        result: Option<CBufferResult>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(extend("uniqueItems" = true))]
        non_null_empty: Vec<usize>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        borrow: Option<CResourceBorrow>,
        /// Declared foreign effects on active scopes, independent of the C signature.
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(extend("uniqueItems" = true))]
        invalidates: Vec<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        layout: Option<CArgumentLayout>,
    },
    CExport {
        #[schemars(regex(pattern = c_abi::C_SYMBOL_PATTERN))]
        symbol: String,
        function: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        arity: Option<u32>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        signature: Option<CSignature>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        result: Option<CBufferResult>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        layout: Option<CExportLayout>,
    },
    CommandLine {
        entry: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        output: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        choice: Option<CliChoice>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        parsers: Vec<CliArgumentParser>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        positionals: Option<Vec<Id>>,
        help: String,
    },
    Module {
        name: String,
        functions: Vec<Id>,
        exports: Vec<Id>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(extend("uniqueItems" = true))]
        records: Vec<Id>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        opaque_records: Vec<Id>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(extend("uniqueItems" = true))]
        contracts: Vec<Id>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(extend("uniqueItems" = true))]
        formats: Vec<Id>,
    },
    ChoiceType {
        name: String,
        variants: Vec<Id>,
    },
    ChoiceVariant {
        name: String,
        code: i32,
    },
    ArrayViewType {
        name: String,
        element: Type,
    },
    SumType {
        name: String,
        #[schemars(length(min = 1, max = MAX_SUM_VARIANTS), extend("uniqueItems" = true))]
        variants: Vec<Id>,
    },
    SumVariant {
        name: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        payload: Option<Type>,
    },
    RecordType {
        name: String,
        fields: Vec<Id>,
    },
    RecordProjection {
        name: String,
        source: Id,
        view: Id,
        axes: [Id; 2],
        rows: [ProjectionRow; 2],
    },
    BinaryRecordLayout {
        name: String,
        record: Id,
        width: u32,
        stamp: [u8; 4],
        fields: Vec<BinaryField>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        observations: Vec<BinaryObservation>,
    },
    BinaryLayoutFamily {
        name: String,
        #[schemars(length(min = 1))]
        members: Vec<BinaryLayoutMember>,
    },
    RecordField {
        name: String,
        ty: Type,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        default: Option<Literal>,
    },
    Function {
        name: String,
        params: Vec<Id>,
        body: Id,
        returns: Type,
        result: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        borrows_from: Option<Id>,
    },
    ParameterRole {
        key: String,
        name: String,
        ty: Type,
    },
    Parameter {
        name: String,
        ty: Type,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        role: Option<Id>,
    },
    Block {
        statements: Vec<Id>,
    },
    Let {
        name: String,
        ty: Type,
        value: Id,
    },
    Discard {
        value: Id,
    },
    Set {
        binding: Id,
        value: Id,
    },
    Array {
        name: String,
        ty: Type,
        elements: Vec<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        repeat: Option<ArrayRepeat>,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        inline: bool,
    },
    StoreElement {
        array: Id,
        index: Id,
        value: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        status: Option<Id>,
    },
    ByteBuffer {
        name: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        source: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[schemars(
            description = "Node ID of a byte_view expression. Requires a whole-file source. If the read bytes differ, exit with code 65."
        )]
        expected_contents: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        range: Option<FileInputRange>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        relative: Option<Box<RelativeFileRead>>,
    },
    AppendByte {
        buffer: Id,
        value: Id,
    },
    AppendView {
        buffer: Id,
        view: Id,
    },
    AppendArtifact {
        artifact: Id,
        view: Id,
    },
    AppendArtifactRange {
        artifact: Id,
        source: Id,
        offset: Id,
        length: Id,
    },
    SubmitArtifact {
        artifact: Id,
    },
    AppendRepeatedByte {
        buffer: Id,
        value: Id,
        count: Id,
    },
    AppendI32 {
        buffer: Id,
        value: Id,
    },
    AppendChoiceJson {
        buffer: Id,
        value: Id,
        choice: Id,
    },
    AppendJsonLine {
        buffer: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        fields: Option<Vec<JsonField>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        record: Option<Id>,
    },
    AppendText {
        buffer: Id,
        #[schemars(length(max = BYTE_LIMIT))]
        text: String,
    },
    AppendSize {
        buffer: Id,
        value: Id,
    },
    TruncateBytes {
        buffer: Id,
        length: Id,
    },
    WriteStream {
        buffer: Id,
        stream: StandardStream,
    },
    SaveBytes {
        buffer: Id,
        path: Id,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        #[schemars(length(max = MAX_PROTECTED_INPUTS))]
        protect_inputs: Vec<Id>,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        regular_destination: bool,
    },
    If {
        condition: Id,
        then_block: Id,
        else_block: Id,
    },
    While {
        condition: Id,
        body: Id,
    },
    ForRange {
        index: Id,
        start: Id,
        end: Id,
        body: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        next: Option<Id>,
    },
    WithBytes {
        value: Id,
        body: Id,
    },
    WithFileBytes {
        path: Id,
        body: Id,
        on_missing: Id,
        on_unavailable: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        on_limit: Option<Id>,
    },
    WithFileInput {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        path: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        artifact: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        view: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        section: Option<FileInputSection>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        relative: Option<Box<RelativeFileRead>>,
        extent: Id,
        body: Id,
    },
    WithArtifact {
        #[serde(with = "size_value")]
        #[schemars(with = "size_value::Wire")]
        max_bytes: u64,
        build: Id,
        extent: Id,
        body: Id,
        status: Id,
        on_failure: Id,
    },
    BuildArtifact {
        #[serde(with = "size_value")]
        #[schemars(with = "size_value::Wire")]
        max_bytes: u64,
        build: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[schemars(
            description = "Sum type with one owned_artifact payload and one i32 failure payload. The Kernel selects both variants by type."
        )]
        outcome: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[schemars(
            description = "Optional i32 expression evaluated after build in its local scope. Requires outcome. Zero accepts the artifact. Storage failure takes precedence over this status."
        )]
        finish_status: Option<Id>,
    },
    WithArtifactValue {
        value: Id,
        extent: Id,
        body: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[schemars(
            description = "For a typed artifact outcome, execute this body with the i32 status bound when construction fails."
        )]
        failure: Option<ArtifactFailure>,
    },
    WithDirectoryInput {
        path: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        max_read_bytes: Option<Id>,
        body: Id,
        on_unavailable: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        close_status: Option<Id>,
    },
    WithLineIndex {
        binding: Id,
        build: Id,
        body: Id,
        on_failure: Id,
    },
    LineIndexBinding {
        name: String,
    },
    LineIndexFlag {
        index: Id,
        key: Id,
    },
    WithCResource {
        resource: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        acquire_scope: Option<Id>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        args: Vec<Id>,
        body: Id,
        on_unavailable: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        release_result: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        on_release_retained: Option<Id>,
    },
    Size {
        #[serde(with = "size_value")]
        #[schemars(with = "size_value::Wire")]
        value: u64,
    },
    F64 {
        value: Binary64,
    },
    SizeLowI32 {
        value: Id,
    },
    SizeFromU32 {
        value: Id,
    },
    I64FromSizeBits {
        value: Id,
    },
    SizeFromI64Bits {
        value: Id,
    },
    ByteViewLiteral {
        #[schemars(length(max = BYTE_LIMIT))]
        bytes: Arc<[u8]>,
    },
    ViewLen {
        view: Id,
    },
    ViewSlice {
        view: Id,
        start: Id,
        end: Id,
    },
    BufferView {
        buffer: Id,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        writable: bool,
    },
    SealBytes {
        buffer: Id,
    },
    ViewByte {
        view: Id,
        index: Id,
    },
    ViewU32Le {
        view: Id,
        index: Id,
        on_short: i32,
    },
    ViewWord {
        view: Id,
        index: Id,
        format: WordFormat,
        on_short: i32,
    },
    ViewFind {
        view: Id,
        start: Id,
        #[schemars(length(min = 1, max = MAX_BYTE_RANGES))]
        ranges: Vec<[u8; 2]>,
    },
    ViewTrimWhere {
        view: Id,
        byte: Id,
        predicate: Id,
    },
    ViewFindWhere {
        view: Id,
        start: Id,
        byte: Id,
        predicate: Id,
    },
    ViewEqual {
        left: Id,
        right: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        range: Option<ViewComparisonRange>,
    },
    ViewCompare {
        left: Id,
        right: Id,
    },
    ViewWriteByte {
        view: Id,
        index: Id,
        value: Id,
    },
    ViewCopy {
        source: Id,
        output: Id,
        offset: Id,
    },
    SumValue {
        sum: Id,
        variant: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        payload: Option<Id>,
    },
    MatchSum {
        sum: Id,
        value: Id,
        returns: Type,
        #[schemars(length(min = 1, max = MAX_SUM_VARIANTS))]
        arms: Vec<SumArm>,
    },
    RecordValue {
        record: Id,
        fields: Vec<FieldValue>,
    },
    RecordUpdate {
        record: Id,
        base: Id,
        #[schemars(length(min = 1))]
        fields: Vec<FieldValue>,
    },
    RecordGet {
        value: Id,
        field: Id,
    },
    ProjectRecord {
        projection: Id,
        source: Id,
    },
    AmendRecordProjection {
        projection: Id,
        source: Id,
        #[schemars(length(min = 1, max = 2))]
        fields: Vec<FieldValue>,
        outcome: ProjectionOutcome,
    },
    ReadBinaryRecord {
        layout: Id,
        source: Id,
        offset: Id,
        outcome: BinaryReadOutcome,
    },
    PatchBinaryRecord {
        layout: Id,
        output: Id,
        offset: Id,
        value: Id,
    },
    EncodeBinaryRecord {
        layout: Id,
        output: Id,
        offset: Id,
        value: Id,
    },
    BinaryRecordWidth {
        layout: Id,
    },
    I32 {
        value: i32,
    },
    I64 {
        #[serde(with = "signed64")]
        #[schemars(with = "signed64::Wire")]
        value: i64,
    },
    Choose {
        choice: Id,
        variant: Id,
    },
    ChoiceIs {
        value: Id,
        choice: Id,
        variant: Id,
    },
    ChoiceFromCode {
        value: Id,
        choice: Id,
        fallback: Id,
    },
    ChoiceCode {
        value: Id,
    },
    I32Table {
        index: Id,
        values: Vec<i32>,
        default: i32,
    },
    Bool {
        value: bool,
    },
    Read {
        binding: Id,
    },
    LoadElement {
        array: Id,
        index: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        otherwise: Option<Id>,
    },
    ArrayLen {
        array: Id,
    },
    ArrayBorrow {
        array: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        view: Option<Id>,
    },
    ArtifactBorrow {
        artifact: Id,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        writable: bool,
    },
    FileBorrow {
        input: Id,
    },
    ByteAt {
        buffer: Id,
        index: Id,
    },
    ByteLen {
        buffer: Id,
    },
    FoldView {
        view: Id,
        initial: Id,
        state: Id,
        byte: Id,
        update: Id,
    },
    FoldFile {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        path: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        range: Option<FileInputRange>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        stdin_max_bytes: Option<u32>,
        initial: Id,
        state: Id,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        byte: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        line: Option<LineInput>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        block: Option<BlockInput>,
        update: Id,
        #[schemars(range(min = 1, max = BYTE_LIMIT))]
        max_buffer_bytes: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        status: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        until: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        output: Option<Box<FileTransform>>,
    },
    FoldLinePair {
        left: PairedLineInput,
        right: PairedLineInput,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        order: Option<PairedLineOrder>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        captures: Vec<LineCapture>,
        initial: Id,
        state: Id,
        update: Id,
        #[schemars(range(min = 1, max = BYTE_LIMIT))]
        max_buffer_bytes: u32,
        #[schemars(range(max = BYTE_LIMIT))]
        max_line_bytes: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        status: Option<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        outcome: Option<PairedLineOutcome>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        output: Option<PairedLineOutput>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        until: Option<Id>,
    },
    PolicyPath(PathPolicySource),
    IfValue {
        condition: Id,
        when_true: Id,
        when_false: Id,
        returns: Type,
    },
    Binary {
        op: Operator,
        left: Id,
        right: Id,
    },
    IntegerDivision {
        operation: DivisionOperation,
        dividend: Id,
        divisor: Id,
        otherwise: Id,
        ty: Type,
    },
    Call {
        function: Id,
        args: CallArguments,
    },
    UnsafeCCall {
        import: Id,
        args: Vec<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        scope: Option<Id>,
    },
    Hole {
        ty: Type,
    },
    PolicyPathDefinition {
        #[schemars(length(min = 1))]
        requirements: Vec<Id>,
    },
    Requirement {
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        retained: bool,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        preserve_reference: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        preserve_result_from: Option<Box<ApprovedResult>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        postcondition: Option<Box<ApprovedPostcondition>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        delegation: Option<Delegation>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        allowed_file_effects: Option<FileEffectPolicy>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        file_read_limits: Option<Vec<FileReadLimit>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        publish_output_on_success: Option<Box<OutputPublication>>,
        // Sparse requirements keep their larger fields out of line. The
        // largest inline variant determines the allocation size of every Node.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        forbid_calls: Option<Box<CallScope>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        parameter_flow: Option<Box<ParameterFlow>>,
        statement: String,
        targets: Vec<Id>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        expected_result: Option<ReturnValue>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        substitute: Option<Substitution>,
        exit_code: Option<u8>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        inputs: Vec<Input>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        files: Option<Arc<FileCheck>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        streams: Option<Arc<StreamCheck>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        argv: Option<Arc<[String]>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        arguments: Option<Box<BoundArguments>>,
    },
}

mod size_value {
    use super::MAX_EXACT_JSON_INTEGER;
    use serde::{Deserialize, Deserializer, Serializer, de::Error};

    pub(super) fn serialize<S: Serializer>(value: &u64, serializer: S) -> Result<S::Ok, S::Error> {
        if *value <= MAX_EXACT_JSON_INTEGER {
            serializer.serialize_u64(*value)
        } else {
            serializer.serialize_str(&value.to_string())
        }
    }

    #[derive(Deserialize, schemars::JsonSchema)]
    #[serde(untagged)]
    pub(super) enum Wire {
        Integer(#[schemars(range(max = MAX_EXACT_JSON_INTEGER))] u64),
        Decimal(#[schemars(regex(pattern = "^(0|[1-9][0-9]{0,19})$"))] String),
    }

    pub(super) fn deserialize<'de, D: Deserializer<'de>>(deserializer: D) -> Result<u64, D::Error> {
        match Wire::deserialize(deserializer)? {
            Wire::Integer(value) => Ok(value),
            Wire::Decimal(text)
                if !text.is_empty()
                    && (text == "0" || !text.starts_with('0'))
                    && text.bytes().all(|byte| byte.is_ascii_digit()) =>
            {
                text.parse()
                    .map_err(|_| D::Error::custom("size must fit u64"))
            }
            Wire::Decimal(_) => Err(D::Error::custom("size needs unsigned decimal digits")),
        }
    }
}

pub(crate) const MAX_SUM_VARIANTS: usize = 16;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct SumArm {
    pub variant: Id,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(length(max = MAX_SUM_VARIANTS), extend("uniqueItems" = true))]
    pub alternatives: Vec<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub binding: Option<Id>,
    pub result: Id,
}

impl SumArm {
    pub(crate) fn variants(&self) -> impl Iterator<Item = Id> + '_ {
        std::iter::once(self.variant).chain(self.alternatives.iter().copied())
    }
}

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
                        for call::CallBinding { parameter, value } in bindings {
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

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct RequirementChecks {
    exit: bool,
    pub(crate) returns: bool,
    delegation: bool,
    file_effects: bool,
    pub(crate) read_limit: bool,
    pub(crate) publish_output: bool,
    call_scope: bool,
    parameter_flow: bool,
    pub(crate) reference_policy: bool,
    pub(crate) result_equivalence: bool,
    pub(crate) postcondition: Option<PostconditionKind>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum PostconditionKind {
    Predicate,
    Determined,
    KeepsFields,
}

impl RequirementChecks {
    pub(crate) fn native(self) -> bool {
        self.exit || self.returns
    }

    pub(crate) fn static_rules(self) -> bool {
        self.delegation
            || self.file_effects
            || self.call_scope
            || self.parameter_flow
            || self.publish_output
    }

    pub(crate) fn structural(self) -> bool {
        self.static_rules() || self.read_limit || self.reference_policy
    }

    pub(crate) fn has_saved_condition(self) -> bool {
        self.structural() || self.result_equivalence || self.postcondition.is_some()
    }
}

impl Node {
    pub(crate) fn call(function: Id, args: Vec<Id>) -> Self {
        Self::Call {
            function,
            args: CallArguments::Positional(args),
        }
    }

    pub(crate) fn requirement_targets<'a>(&'a self, graph: &'a Graph) -> Option<&'a [Id]> {
        let Self::Requirement {
            targets,
            postcondition,
            ..
        } = self
        else {
            return None;
        };
        if postcondition
            .as_deref()
            .is_some_and(ApprovedPostcondition::applies_to_exports)
            && let [scope] = targets.as_slice()
            && let Some(Self::Module { exports, .. }) = graph.nodes.get(scope)
        {
            return Some(exports);
        }
        Some(targets)
    }

    pub(crate) fn requirement_checks(&self) -> Option<RequirementChecks> {
        let Self::Requirement {
            exit_code,
            expected_result,
            delegation,
            allowed_file_effects,
            file_read_limits,
            publish_output_on_success,
            forbid_calls,
            parameter_flow,
            preserve_reference,
            preserve_result_from,
            postcondition,
            retained: _,
            statement: _,
            targets: _,
            substitute: _,
            inputs: _,
            files: _,
            streams: _,
            argv: _,
            arguments: _,
        } = self
        else {
            return None;
        };
        Some(RequirementChecks {
            exit: exit_code.is_some(),
            returns: expected_result.is_some(),
            delegation: delegation.is_some(),
            file_effects: allowed_file_effects.is_some(),
            read_limit: file_read_limits.is_some(),
            publish_output: publish_output_on_success.is_some(),
            call_scope: forbid_calls.is_some(),
            parameter_flow: parameter_flow.is_some(),
            reference_policy: *preserve_reference,
            result_equivalence: preserve_result_from.is_some(),
            postcondition: postcondition.as_deref().map(|condition| match condition {
                ApprovedPostcondition::Predicate { .. } | ApprovedPostcondition::Pinned { .. } => {
                    PostconditionKind::Predicate
                }
                ApprovedPostcondition::Determined(_) => PostconditionKind::Determined,
                ApprovedPostcondition::KeepsFields { .. } => PostconditionKind::KeepsFields,
            }),
        })
    }

    pub(crate) fn parameter(name: String, ty: Type) -> Self {
        Self::Parameter {
            name,
            ty,
            role: None,
        }
    }

    pub(crate) fn return_example(
        statement: String,
        targets: Vec<Id>,
        inputs: Vec<Input>,
        expected: ReturnValue,
        substitute: Option<Substitution>,
        retained: bool,
    ) -> Self {
        Self::Requirement {
            retained,
            preserve_reference: false,
            preserve_result_from: None,
            postcondition: None,
            delegation: None,
            allowed_file_effects: None,
            file_read_limits: None,
            publish_output_on_success: None,
            forbid_calls: None,
            parameter_flow: None,
            statement,
            targets,
            expected_result: Some(expected),
            substitute,
            exit_code: None,
            inputs,
            files: None,
            streams: None,
            argv: None,
            arguments: None,
        }
    }

    pub(crate) fn retained_return_example(
        target: Id,
        statement: String,
        inputs: Vec<Input>,
        expected: ReturnValue,
    ) -> Self {
        Self::return_example(statement, vec![target], inputs, expected, None, true)
    }

    pub(crate) fn native_symbols(&self) -> impl Iterator<Item = &str> {
        match self {
            Self::CResource {
                acquire,
                release,
                release_retry,
                ..
            } => [
                Some(acquire.as_str()),
                Some(release.as_str()),
                release_retry.as_ref().map(|retry| retry.fallback.as_str()),
            ],
            Self::CImport { symbol, .. } => [Some(symbol.as_str()), None, None],
            _ => [None, None, None],
        }
        .into_iter()
        .flatten()
    }

    pub(crate) fn is_fixed_inline_array(&self) -> bool {
        matches!(
            self,
            Self::Array {
                inline: true,
                repeat: None | Some(ArrayRepeat::Fixed(_)),
                ..
            }
        )
    }

    pub(crate) fn declared_type(&self) -> Option<Type> {
        match self {
            Self::Function { returns, .. } => Some(*returns),
            Self::MatchSum { returns, .. } | Self::IfValue { returns, .. } => Some(*returns),
            Self::IntegerDivision { ty, .. } => Some(*ty),
            Self::PolicyPath(_) => Some(Type::Path),
            Self::SumVariant { payload, .. } => *payload,
            Self::Parameter { ty, .. }
            | Self::RecordField { ty, .. }
            | Self::Let { ty, .. }
            | Self::Array { ty, .. }
            | Self::Hole { ty } => Some(*ty),
            _ => None,
        }
    }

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

    fn edges(&self, mut visit: impl FnMut(Id, EdgeKind, bool)) {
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

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Graph {
    pub format: u32,
    pub revision: u32,
    pub next_id: u32,
    pub entry: Option<Id>,
    pub(crate) nodes: NodeTable,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tracked_ids: Option<crate::identity::TrackedIds>,
}

#[derive(Debug, Eq, PartialEq)]
struct StructuralInputs {
    format: u32,
    next_id: u32,
    entry: Option<Id>,
}

impl Graph {
    pub(crate) fn parameter_role_type(&self, id: Id) -> Option<Type> {
        match self.nodes.get(&id) {
            Some(Node::ParameterRole { ty, .. }) => Some(*ty),
            _ => None,
        }
    }

    pub(crate) fn role_parameter(&self, params: &[Id], role: Id, ty: Type) -> Option<(usize, Id)> {
        if self.parameter_role_type(role) != Some(ty) {
            return None;
        }
        params.iter().enumerate().find_map(|(position, &id)| {
            matches!(self.nodes.get(&id), Some(Node::Parameter { ty: actual, role: Some(binding), .. })
                if *actual == ty && *binding == role).then_some((position, id))
        })
    }

    pub(crate) fn command_line(&self) -> Option<CommandLineRef<'_>> {
        self.nodes.iter().find_map(|(&id, node)| match node {
            Node::CommandLine {
                choice,
                parsers,
                output,
                positionals,
                help,
                ..
            } => Some(CommandLineRef {
                id,
                output: *output,
                choice: choice.as_ref(),
                parsers,
                positionals: positionals.as_deref(),
                help,
            }),
            _ => None,
        })
    }

    pub(crate) fn incoming(&self) -> &incoming::Incoming {
        self.nodes.incoming()
    }

    fn structural_inputs(&self) -> StructuralInputs {
        // Revision and allocation identity do not change structural checks.
        let Self {
            format,
            revision: _,
            next_id,
            entry,
            nodes: _,
            tracked_ids: _,
        } = self;
        StructuralInputs {
            format: *format,
            next_id: *next_id,
            entry: *entry,
        }
    }

    pub(crate) fn cached_analysis(&self) -> Option<Arc<Analysis>> {
        self.nodes.cached_analysis(&self.structural_inputs())
    }

    pub(crate) fn cache_analysis(&self, analysis: &Arc<Analysis>) {
        self.nodes
            .cache_analysis(self.structural_inputs(), analysis);
    }

    pub(crate) fn has_native_imports(&self) -> bool {
        self.nodes
            .values()
            .any(|node| matches!(node, Node::CImport { .. } | Node::CResource { .. }))
    }

    pub(crate) fn native_archive_pin(&self, id: Id) -> Option<&ArchivePin> {
        let declaration = match self.nodes.get(&id)? {
            Node::CImport {
                borrow: Some(borrow),
                ..
            } => self.nodes.get(&borrow.resource)?,
            node => node,
        };
        match declaration {
            Node::CImport { archive, .. } | Node::CResource { archive, .. } => archive.as_ref(),
            _ => None,
        }
    }

    pub(crate) fn native_archive(&self, id: Id) -> Option<ArchiveSource<'_>> {
        match self.native_archive_pin(id)? {
            ArchivePin::Digest(digest) => Some(ArchiveSource::Single(digest)),
            ArchivePin::Shared { dependency } => self.archive_dependency(*dependency),
        }
    }

    pub(crate) fn archive_dependency(&self, id: Id) -> Option<ArchiveSource<'_>> {
        match self.nodes.get(&id)? {
            Node::NativeArchive {
                sha256: Some(sha256),
                ..
            } => Some(ArchiveSource::Single(sha256)),
            Node::NativeArchive {
                targets: Some(targets),
                ..
            } => Some(ArchiveSource::Targets(targets)),
            _ => None,
        }
    }

    pub(crate) fn record_fields(&self, record: Id) -> Option<&[Id]> {
        match self.nodes.get(&record) {
            Some(Node::RecordType { fields, .. }) => Some(fields),
            _ => None,
        }
    }

    pub(crate) fn record_default(&self, field: Id) -> Option<Literal> {
        match self.nodes.get(&field) {
            Some(Node::RecordField { default, .. }) => *default,
            _ => None,
        }
    }

    pub(crate) fn omitted_record_defaults(
        &self,
        record: Id,
        explicit: &[FieldValue],
    ) -> impl Iterator<Item = (Id, Literal)> + '_ {
        let fields = self.record_fields(record).expect("checked record type");
        let (candidates, present) = if fields.len() > explicit.len() {
            (
                fields,
                explicit
                    .iter()
                    .map(|entry| entry.field)
                    .collect::<BTreeSet<_>>(),
            )
        } else {
            (&[][..], BTreeSet::new())
        };
        candidates.iter().copied().filter_map(move |field| {
            if present.contains(&field) {
                return None;
            }
            Some((
                field,
                self.record_default(field).expect("checked record default"),
            ))
        })
    }

    pub(crate) fn record_field_value<'a>(
        &self,
        fields: &'a BTreeMap<Id, ReturnValue>,
        field: Id,
    ) -> Option<Cow<'a, ReturnValue>> {
        fields.get(&field).map(Cow::Borrowed).or_else(|| {
            self.record_default(field)
                .map(|value| Cow::Owned(ReturnValue::Scalar(value)))
        })
    }

    fn same_record_value(
        &self,
        record: Id,
        before: &BTreeMap<Id, ReturnValue>,
        after: &BTreeMap<Id, ReturnValue>,
    ) -> bool {
        self.record_fields(record).is_some_and(|fields| {
            fields.iter().all(|&field| {
                self.record_field_value(before, field)
                    .zip(self.record_field_value(after, field))
                    .is_some_and(|(before, after)| self.same_returned_value(&before, &after))
            })
        })
    }

    fn same_sum_value(&self, before: &SumLiteral, after: &SumLiteral) -> bool {
        before.sum == after.sum
            && before.variant == after.variant
            && match (before.payload.as_deref(), after.payload.as_deref()) {
                (None, None) => true,
                (Some(before), Some(after)) => self.same_returned_value(before, after),
                _ => false,
            }
    }

    fn same_returned_value(&self, before: &ReturnValue, after: &ReturnValue) -> bool {
        match (before, after) {
            (
                ReturnValue::Record { record, fields },
                ReturnValue::Record {
                    record: next,
                    fields: new_fields,
                },
            ) if record == next => self.same_record_value(*record, fields, new_fields),
            (ReturnValue::Sum(before), ReturnValue::Sum(after)) => {
                self.same_sum_value(before, after)
            }
            _ => before == after,
        }
    }

    pub(crate) fn record_value_type(&self, record: Id) -> Option<Type> {
        let fields = self.record_fields(record)?;
        let borrowed = fields.iter().any(|field| {
            matches!(self.nodes.get(field), Some(Node::RecordField { ty, .. }) if ty.is_read_only_borrow())
        });
        Some(if borrowed {
            Type::BorrowedRecord(record)
        } else {
            Type::Record(record)
        })
    }

    pub(crate) fn invocation<'a>(
        &self,
        function: Id,
        args: &'a CallArguments,
    ) -> Option<CallInvocation<'a>> {
        let Node::Function { params, .. } = self.nodes.get(&function)? else {
            return None;
        };
        args.invocation(params)
    }

    pub(crate) fn call_arguments(&self, call: Id) -> Option<&[Id]> {
        let Node::Call { function, args } = self.nodes.get(&call)? else {
            return None;
        };
        if !matches!(self.nodes.get(function), Some(Node::Function { .. })) {
            return None;
        }
        match args {
            CallArguments::Positional(args) => Some(args),
            CallArguments::Bound(_) => Some(&self.nodes.bound_invocation(call)?.arguments),
        }
    }

    /// Enumerate direct calls in a structurally validated graph, keyed by call ID.
    pub fn call_sites(&self, target: Id) -> BTreeMap<Id, Id> {
        self.call_sites_matching(|function| function == target)
            .remove(&target)
            .unwrap_or_default()
    }

    pub(crate) fn call_sites_matching(
        &self,
        mut select: impl FnMut(Id) -> bool,
    ) -> BTreeMap<Id, BTreeMap<Id, Id>> {
        let mut sites = BTreeMap::<Id, BTreeMap<Id, Id>>::new();
        let mut pending = Vec::new();
        for (&caller, node) in &self.nodes {
            if let Node::Function { body, result, .. } = node {
                pending.extend([*body, *result]);
                while let Some(id) = pending.pop() {
                    let node = &self.nodes[&id];
                    if let Node::Call { function, .. } = *node
                        && select(function)
                    {
                        sites.entry(function).or_default().insert(id, caller);
                    }
                    node.children(|child, _| pending.push(child));
                }
            }
        }
        sites
    }

    pub(crate) fn sum_variants(&self, id: Id) -> Option<&[Id]> {
        match self.nodes.get(&id)? {
            Node::SumType { variants, .. } => Some(variants),
            _ => None,
        }
    }

    pub(crate) fn owned_variant(&self, sum: Id) -> Option<(Id, Type)> {
        self.sum_payloads(sum)
            .find(|(_, ty)| ty.ownership_loan().is_some())
    }

    pub(crate) fn artifact_outcome(&self, sum: Id) -> Option<ArtifactOutcome> {
        if self.sum_variants(sum)?.len() != 2 {
            return None;
        }
        let (built, Type::OwnedArtifact) = self.owned_variant(sum)? else {
            return None;
        };
        let (failed, _) = self.sum_payloads(sum).find(|(_, ty)| *ty == Type::I32)?;
        Some(ArtifactOutcome { sum, built, failed })
    }

    pub(crate) fn result_owns_storage(&self, ty: Type) -> bool {
        match ty {
            Type::Sum(sum) => self.owned_variant(sum).is_some(),
            _ => ty.ownership_loan().is_some(),
        }
    }

    pub(crate) fn sum_payload(&self, sum: Id, variant: Id) -> Option<Option<Type>> {
        if self.incoming().parent(variant)? != sum
            || !matches!(self.nodes.get(&sum), Some(Node::SumType { .. }))
        {
            return None;
        }
        match self.nodes.get(&variant)? {
            Node::SumVariant { payload, .. } => Some(*payload),
            _ => None,
        }
    }

    pub(crate) fn has_value_or_empty_outcome(
        &self,
        sum: Id,
        value: Id,
        empty: Id,
        ty: Type,
    ) -> bool {
        self.sum_variants(sum)
            .is_some_and(|variants| variants.len() == 2)
            && self.sum_payload(sum, value) == Some(Some(ty))
            && self.sum_payload(sum, empty) == Some(None)
    }

    /// Iterate over the alternatives that declare a payload.
    pub(crate) fn sum_payloads(&self, sum: Id) -> impl Iterator<Item = (Id, Type)> + '_ {
        self.sum_variants(sum)
            .into_iter()
            .flatten()
            .filter_map(|&variant| {
                let Node::SumVariant {
                    payload: Some(ty), ..
                } = self.nodes.get(&variant)?
                else {
                    return None;
                };
                Some((variant, *ty))
            })
    }

    /// Iterate over storage components of a validated record or sum declaration.
    pub(crate) fn owned_children(&self, id: Id) -> impl Iterator<Item = Type> + '_ {
        let fields = self.record_fields(id).into_iter().flatten().map(|field| {
            let Node::RecordField { ty, .. } = self.nodes[field] else {
                unreachable!("validated record field")
            };
            ty
        });
        fields.chain(self.sum_payloads(id).map(|(_, ty)| ty))
    }

    pub(crate) fn array_view_element(&self, id: Id) -> Option<Type> {
        match self.nodes.get(&id)? {
            Node::ArrayViewType { element, .. } => Some(*element),
            _ => None,
        }
    }

    pub(crate) fn choice_variants(&self, id: Id) -> Option<&[Id]> {
        match self.nodes.get(&id)? {
            Node::ChoiceType { variants, .. } => Some(variants),
            _ => None,
        }
    }

    pub(crate) fn choice_variant(&self, id: Id) -> Option<(Id, &str, i32)> {
        let Node::ChoiceVariant { name, code } = self.nodes.get(&id)? else {
            return None;
        };
        let owner = self.incoming().parent(id)?;
        self.choice_variants(owner)?;
        Some((owner, name, *code))
    }

    pub(crate) fn code_for_choice(&self, value: ChoiceLiteral) -> Option<i32> {
        let (choice, _, code) = self.choice_variant(value.variant)?;
        (choice == value.choice).then_some(code)
    }

    pub(crate) fn choice_for_code(&self, choice: Id, code: i32) -> Option<ChoiceLiteral> {
        self.choice_variants(choice)?
            .iter()
            .copied()
            .find(|variant| matches!(self.nodes.get(variant), Some(Node::ChoiceVariant { code: actual, .. }) if *actual == code))
            .map(|variant| ChoiceLiteral { choice, variant })
    }

    pub(crate) fn opaque_record_owner(&self, record: Id) -> Option<Id> {
        self.nodes.opaque_record_owner(record)
    }

    pub(crate) fn record_owner(&self, record: Id) -> Option<Id> {
        self.nodes.record_owner(record)
    }

    pub(crate) fn result_borrow_parameter(&self, function: Id) -> Option<usize> {
        let Node::Function {
            params,
            returns: Type::ByteView | Type::BorrowedRecord(_),
            borrows_from: Some(source),
            ..
        } = self.nodes.get(&function)?
        else {
            return None;
        };
        params.iter().position(|id| id == source)
    }

    pub fn function_memberships(&self) -> Arc<BTreeMap<Id, Membership>> {
        self.nodes.function_memberships()
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct Membership {
    pub module: Id,
    pub exported: bool,
}

impl Default for Graph {
    fn default() -> Self {
        Self {
            format: FORMAT,
            revision: 0,
            next_id: 1,
            entry: None,
            nodes: NodeTable::default(),
            tracked_ids: None,
        }
    }
}

pub(crate) fn deserialize_unique_keys<'de, D, K, V>(
    deserializer: D,
) -> Result<BTreeMap<K, V>, D::Error>
where
    D: serde::Deserializer<'de>,
    K: Deserialize<'de> + Ord,
    V: Deserialize<'de>,
{
    struct UniqueKeys<K, V>(std::marker::PhantomData<(K, V)>);

    impl<'de, K, V> serde::de::Visitor<'de> for UniqueKeys<K, V>
    where
        K: Deserialize<'de> + Ord,
        V: Deserialize<'de>,
    {
        type Value = BTreeMap<K, V>;

        fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("an object with unique keys")
        }

        fn visit_map<M: serde::de::MapAccess<'de>>(
            self,
            mut map: M,
        ) -> Result<Self::Value, M::Error> {
            let mut entries = BTreeMap::new();
            while let Some((key, value)) = map.next_entry::<K, V>()? {
                match entries.entry(key) {
                    std::collections::btree_map::Entry::Vacant(slot) => {
                        slot.insert(value);
                    }
                    std::collections::btree_map::Entry::Occupied(_) => {
                        return Err(serde::de::Error::custom("duplicate object key"));
                    }
                }
            }
            Ok(entries)
        }
    }

    deserializer.deserialize_map(UniqueKeys(std::marker::PhantomData))
}
