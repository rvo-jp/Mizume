//! Read external C prototypes with the same compiler used for native output.
pub(crate) mod approval;
pub(crate) mod contract;
pub(super) mod link;
use super::host::Host;
use crate::{
    check::byte_chain::MAX_VIEWS,
    kernel::{Outcome, failure},
    model::c_abi::valid_symbol,
    model::{
        ArchivePin, CAbiType, CArgument, CArgumentLayout, CBufferResult, CLengthEncoding,
        CResourceBorrow, CSignature, Graph, Id, Literal, Node, Type, c_resource_pointer,
    },
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Write,
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
};

pub(crate) const MAX_SYMBOLS: usize = 32;

#[derive(Serialize)]
pub(crate) struct Prototype {
    pub(crate) symbol: String,
    result: CType,
    parameters: Vec<CType>,
}

impl Prototype {
    pub(crate) fn byte_view_count(&self, state: Type) -> Option<usize> {
        let (seed, views) = self.parameters.split_first()?;
        if seed.scalar()?.graph_type() != state || self.result.scalar()?.graph_type() != state {
            return None;
        }
        let mut pairs = views.chunks_exact(2);
        let count = pairs.len();
        ((1..=MAX_VIEWS).contains(&count)
            && pairs.remainder().is_empty()
            && pairs.all(|pair| {
                pair[0]
                    .bytes()
                    .is_some_and(|ty| ty.graph_type() == Type::ByteView)
                    && pair[1].scalar() == Some(CAbiType::Size)
            }))
        .then_some(count)
    }
}

#[derive(Serialize)]
struct CType {
    #[serde(skip_serializing_if = "Option::is_none")]
    spelling: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    canonical: Option<String>,
    #[serde(skip)]
    scalar: Option<CAbiType>,
    #[serde(skip)]
    scalar_pointee: Option<CAbiType>,
}

impl CType {
    fn from_ast(
        node: &Value,
        canonical: Option<String>,
        scalars: &BTreeMap<String, CAbiType>,
    ) -> Option<Self> {
        let spelling = node["type"]["qualType"].as_str()?;
        let scalar = |name: &str| scalars.get(name).copied();
        Some(Self {
            spelling: (canonical.as_deref() != Some(spelling)).then(|| spelling.to_owned()),
            scalar: canonical.as_deref().and_then(scalar),
            scalar_pointee: canonical
                .as_deref()
                .and_then(|name| name.strip_suffix(" *"))
                .and_then(scalar),
            canonical,
        })
    }

    fn scalar(&self) -> Option<CAbiType> {
        self.scalar
    }

    fn bytes(&self) -> Option<CAbiType> {
        Some(match self.canonical.as_deref()? {
            "void *" => CAbiType::MutableBytes,
            "const void *" => CAbiType::ConstBytes,
            "unsigned char *" => CAbiType::MutableU8Bytes,
            "const unsigned char *" => CAbiType::ConstU8Bytes,
            "char *" => CAbiType::MutableCharBytes,
            "const char *" => CAbiType::ConstCharBytes,
            _ => return None,
        })
    }
}

pub(crate) fn inspect(
    directory: &Path,
    header: &str,
    symbols: &[String],
) -> Outcome<Vec<Prototype>> {
    if Host::current().is_none() {
        return Err(failure(
            "unsupported_target",
            None,
            "C prototypes are inspected for macOS arm64 and x86_64, and GNU/Linux aarch64 and x86_64",
        ));
    }
    let source = project_header(directory, header)?;
    let mut distinct = BTreeSet::new();
    if symbols.is_empty()
        || symbols.len() > MAX_SYMBOLS
        || !symbols
            .iter()
            .all(|symbol| valid_symbol(symbol) && distinct.insert(symbol))
    {
        return Err(failure(
            "invalid_c_symbols",
            None,
            format!("give 1 to {MAX_SYMBOLS} distinct C symbol names"),
        ));
    }
    inspect_prototypes(directory, &source, symbols)
}

fn project_header(directory: &Path, header: &str) -> Outcome<PathBuf> {
    let path = Path::new(header);
    let header_error = || {
        failure(
            "invalid_c_header_path",
            None,
            "select a regular .h file in the project",
        )
    };
    if path.extension().and_then(|extension| extension.to_str()) != Some("h")
        || !path
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
    {
        return Err(header_error());
    }
    let source = directory
        .join(path)
        .canonicalize()
        .map_err(|_| header_error())?;
    if !source.starts_with(directory) || !source.is_file() {
        return Err(header_error());
    }
    Ok(source)
}

fn temporary_probe() -> Outcome<(tempfile::NamedTempFile, String)> {
    // Keep synthetic names out of the namespace of the supplied header.
    let file = tempfile::Builder::new()
        .prefix("mizume_abi_probe_")
        .rand_bytes(16)
        .tempfile()
        .map_err(probe_io)?;
    let name = file
        .path()
        .file_name()
        .and_then(|name| name.to_str())
        .expect("the probe basename uses an ASCII prefix and suffix");
    let prefix = format!("{name}_");
    Ok((file, prefix))
}

fn standard_scalars(directory: &Path) -> Outcome<BTreeMap<String, CAbiType>> {
    let (mut probe, prefix) = temporary_probe()?;
    writeln!(probe, "#include <stddef.h>\n#include <stdint.h>").map_err(probe_io)?;
    for (index, kind) in CAbiType::SCALARS.into_iter().enumerate() {
        writeln!(probe, "typedef {} {prefix}{index};", kind.c_spelling()).map_err(probe_io)?;
    }
    probe.flush().map_err(probe_io)?;

    // A separate translation unit keeps the project's macros and includes
    // from changing the standard types, or vice versa.
    let mut clang = super::clang_command();
    dump_probe_ast(&mut clang, &prefix);
    let result = clang
        .current_dir(directory)
        .args(["-std=c17", "-x", "c", "-fsyntax-only", "-ferror-limit=2"])
        .arg(probe.path())
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if !result.status.success() {
        return Err(failure(
            "c_header_probe_failed",
            None,
            String::from_utf8_lossy(&result.stderr),
        ));
    }
    let ast = read_typedefs(&result.stdout, &prefix, CAbiType::SCALARS.len())?;
    let mut scalars = BTreeMap::new();
    for (ty, node) in CAbiType::SCALARS.into_iter().zip(ast) {
        if let Some(canonical) = ast_child(&node).and_then(canonical_type) {
            scalars.insert(canonical, ty);
        }
    }
    if scalars.len() != CAbiType::SCALARS.len() {
        return Err(failure(
            "invalid_c_header_probe",
            None,
            "the compiler did not resolve the native scalar types",
        ));
    }
    Ok(scalars)
}

fn write_prototypes(
    probe: &mut impl Write,
    prefix: &str,
    symbols: &[impl AsRef<str>],
    external_prefix: Option<&str>,
) -> Outcome<()> {
    for (index, symbol) in symbols.iter().enumerate() {
        let symbol = symbol.as_ref();
        writeln!(probe, "#ifdef {symbol}\n#error \"Mizume C symbol {symbol} conflicts with a macro\"\n#endif\ntypedef __typeof__({symbol}) {prefix}{index};").map_err(probe_io)?;
        if let Some(external_prefix) = external_prefix {
            writeln!(probe, "extern {prefix}{index} {symbol} __asm__(\"{external_prefix}{symbol}\");\nstatic {prefix}{index} *const {prefix}address_{index} __attribute__((used)) = &{symbol};").map_err(probe_io)?;
        }
    }
    Ok(())
}

fn dump_probe_ast(clang: &mut Command, prefix: &str) {
    clang
        .args(["-Xclang", "-ast-dump=json", "-Xclang"])
        .arg(format!("-ast-dump-filter={prefix}"));
}

fn inspect_prototypes(
    directory: &Path,
    source: &Path,
    symbols: &[String],
) -> Outcome<Vec<Prototype>> {
    // The declarations are short but may exceed a pipe buffer in a large
    // library. A temporary source keeps compiler input separate from its output.
    let (mut probe, prefix) = temporary_probe()?;
    write_prototypes(&mut probe, &prefix, symbols, None)?;
    probe.flush().map_err(probe_io)?;
    let mut clang = super::clang_command();
    dump_probe_ast(&mut clang, &prefix);
    let result = clang
        .current_dir(directory)
        .args([
            "-std=c17",
            "-x",
            "c",
            "-fsyntax-only",
            "-ferror-limit=2",
            "-include",
        ])
        .arg(source)
        .arg(probe.path())
        .stdin(Stdio::null())
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if !result.status.success() {
        return Err(failure(
            "c_header_probe_failed",
            None,
            String::from_utf8_lossy(&result.stderr),
        ));
    }
    let scalars = standard_scalars(directory)?;
    read_prototypes(&result.stdout, &prefix, symbols, &scalars)
}

fn read_typedefs(output: &[u8], prefix: &str, count: usize) -> Outcome<Vec<Value>> {
    let mut nodes = vec![Value::Null; count];
    for ast in serde_json::Deserializer::from_slice(output).into_iter::<Value>() {
        let ast =
            ast.map_err(|error| failure("invalid_c_header_probe", None, error.to_string()))?;
        let Some(index) = ast["name"]
            .as_str()
            .and_then(|name| name.strip_prefix(prefix))
            .and_then(|name| name.parse::<usize>().ok())
            .filter(|_| ast["kind"] == "TypedefDecl")
        else {
            continue;
        };
        if let Some(slot) = nodes.get_mut(index) {
            if !slot.is_null() {
                return Err(failure(
                    "invalid_c_header_probe",
                    None,
                    "the compiler returned duplicate type declarations",
                ));
            }
            *slot = ast;
        }
    }
    Ok(nodes)
}

fn read_prototypes(
    output: &[u8],
    prefix: &str,
    symbols: &[impl AsRef<str>],
    scalars: &BTreeMap<String, CAbiType>,
) -> Outcome<Vec<Prototype>> {
    let nodes = read_typedefs(output, prefix, symbols.len())?;
    symbols
        .iter()
        .zip(&nodes)
        .map(|(symbol, node)| prototype(symbol.as_ref(), node, scalars))
        .collect()
}

pub(crate) fn confirm(
    directory: &Path,
    header: &str,
    graph: &Graph,
    imports: bool,
    ids: impl IntoIterator<Item = Id>,
) -> Outcome<()> {
    let ids: Vec<_> = ids.into_iter().collect();
    let declaration = super::c_codegen::selected_c_header(graph, imports, ids.iter().copied())?;
    let exports = if imports {
        Vec::new()
    } else {
        ids.into_iter()
            .map(|id| {
                let Node::CExport { symbol, .. } = &graph.nodes[&id] else {
                    unreachable!("only confirmed C exports are selected");
                };
                symbol.as_str()
            })
            .collect()
    };
    confirm_declarations(directory, header, &declaration, &exports, false)
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ImportInvalidation {
    import: Id,
    #[schemars(extend("uniqueItems" = true))]
    invalidates: Vec<Id>,
}

fn annotated_imports(graph: &Graph) -> impl Iterator<Item = (Id, Option<Id>)> + '_ {
    graph.nodes.iter().filter_map(|(&id, node)| match node {
        Node::CImport {
            invalidates,
            borrow,
            ..
        } if !invalidates.is_empty() => Some((id, borrow.map(|binding| binding.resource))),
        _ => None,
    })
}

pub(crate) fn require_unchanged_invalidation(
    graph: &Graph,
    id: Id,
    previous: &Node,
    replacement: &Node,
) -> Outcome<()> {
    let missing = match (previous, replacement) {
        (
            Node::CImport {
                symbol,
                archive,
                borrow,
                invalidates,
                ..
            },
            Node::CImport {
                symbol: next_symbol,
                archive: next_archive,
                borrow: next_borrow,
                invalidates: next_invalidates,
                ..
            },
        ) if !invalidates.is_empty()
            && (invalidates != next_invalidates
                || symbol != next_symbol
                || archive != next_archive
                || borrow.map(|binding| binding.resource)
                    != next_borrow.map(|binding| binding.resource)) =>
        {
            Some((
                id,
                "use import_c_header with explicit invalidates to change this import's resource contract",
            ))
        }
        (
            Node::NativeArchive {
                sha256, targets, ..
            },
            Node::NativeArchive {
                sha256: next_sha256,
                targets: next_targets,
                ..
            },
        ) if sha256 != next_sha256 || targets != next_targets => {
            let pin = ArchivePin::Shared { dependency: id };
            annotated_imports(graph)
                .find(|(import, _)| graph.native_archive_pin(*import) == Some(&pin))
                .map(|(import, _)| (import, "use update_native_archive with import_invalidations to change this dependency"))
        }
        (
            Node::CResource { archive, .. },
            Node::CResource {
                archive: next_archive,
                ..
            },
        ) if archive != next_archive => annotated_imports(graph)
            .find(|(_, resource)| *resource == Some(id))
            .map(|(import, _)| {
                (
                    import,
                    "use import_c_header with invalidates:[] before rebinding this resource",
                )
            }),
        _ => None,
    };
    match missing {
        Some((import, message)) => Err(failure(
            "c_import_invalidation_unconfirmed",
            import,
            message,
        )),
        None => Ok(()),
    }
}

pub(crate) fn refresh_invalidations(
    graph: &mut Graph,
    archive: Id,
    changed_version: bool,
    updates: Vec<ImportInvalidation>,
) -> Outcome<()> {
    let pin = ArchivePin::Shared {
        dependency: archive,
    };
    let mut explicit = BTreeSet::new();
    for update in updates {
        let invalid = || {
            failure(
                "invalid_native_archive_invalidation",
                update.import,
                "select a distinct C import of this archive",
            )
        };
        if !explicit.insert(update.import) || graph.native_archive_pin(update.import) != Some(&pin)
        {
            return Err(invalid());
        }
        let Some(Node::CImport { invalidates, .. }) = graph.nodes.get_mut(&update.import) else {
            return Err(invalid());
        };
        *invalidates = update.invalidates;
    }
    if changed_version
        && let Some((import, _)) = annotated_imports(graph)
            .find(|(id, _)| !explicit.contains(id) && graph.native_archive_pin(*id) == Some(&pin))
    {
        return Err(failure(
            "c_import_invalidation_unconfirmed",
            import,
            "include this import in import_invalidations to confirm its resource effects for the new archive",
        ));
    }
    Ok(())
}

pub(crate) fn confirm_archive_imports(
    directory: &Path,
    header: &str,
    graph: &Graph,
    archive: Id,
    pinned: bool,
) -> Outcome<usize> {
    let ids: Vec<_> = graph.nodes.keys().copied().filter(|&id| {
        matches!(graph.native_archive_pin(id), Some(ArchivePin::Shared { dependency }) if *dependency == archive)
    }).collect();
    if ids.is_empty() {
        return Err(failure(
            "no_native_archive_imports",
            archive,
            "select an archive referenced by at least one C import or resource",
        ));
    }
    let symbols: BTreeSet<_> = ids
        .iter()
        .flat_map(|id| graph.nodes[id].native_symbols())
        .collect();
    let symbols: Vec<_> = symbols.into_iter().collect();
    let declaration = super::c_codegen::selected_c_header(graph, true, ids)?;
    confirm_declarations(directory, header, &declaration, &symbols, pinned)?;
    Ok(symbols.len())
}

fn confirm_declarations(
    directory: &Path,
    header: &str,
    declaration: &str,
    symbols: &[&str],
    pinned: bool,
) -> Outcome<()> {
    let source = project_header(directory, header)?;
    let (mut generated, prefix) = temporary_probe()?;
    if !symbols.is_empty() {
        // Resolve each name before adding our declarations. A compatible
        // C type can still name a different object-file symbol.
        write_prototypes(
            &mut generated,
            &prefix,
            symbols,
            Some(Host::required()?.symbol_prefix()),
        )?;
    }
    generated
        .write_all(declaration.as_bytes())
        .map_err(probe_io)?;
    generated.flush().map_err(probe_io)?;
    let mut clang = super::clang_command();
    if pinned {
        clang.env_remove("CPATH").env_remove("C_INCLUDE_PATH");
    }
    if !symbols.is_empty() {
        clang.args(["-Werror=undefined-internal", "-Werror=ignored-attributes"]);
        dump_probe_ast(&mut clang, &prefix);
    }
    let result = clang
        .current_dir(directory)
        .args([
            "-std=c17",
            "-x",
            "c",
            "-fsyntax-only",
            "-ferror-limit=2",
            "-include",
        ])
        .arg(source)
        .arg("-include")
        .arg(generated.path())
        .arg("-")
        .stdin(Stdio::null())
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if !result.status.success() {
        return Err(failure(
            "c_header_binding_mismatch",
            None,
            String::from_utf8_lossy(&result.stderr),
        ));
    }
    if !symbols.is_empty() {
        read_prototypes(&result.stdout, &prefix, symbols, &BTreeMap::new())?;
    }
    Ok(())
}

fn probe_io(error: std::io::Error) -> Vec<crate::diagnostic::Diagnostic> {
    failure("c_header_probe_failed", None, error.to_string())
}

fn prototype(
    symbol: &str,
    node: &Value,
    scalars: &BTreeMap<String, CAbiType>,
) -> Outcome<Prototype> {
    let unsupported = || {
        failure(
            "unsupported_c_prototype",
            None,
            format!("{symbol} needs a direct, non-variadic C prototype"),
        )
    };
    let outer = ast_child(node).ok_or_else(unsupported)?;
    let function = outer["inner"]
        .as_array()
        .and_then(|children| {
            children.iter().find(|child| {
                child["kind"] == "FunctionProtoType"
                    && child["cc"] == "cdecl"
                    && child["variadic"] != true
            })
        })
        .ok_or_else(unsupported)?;
    let types = function["inner"].as_array().ok_or_else(unsupported)?;
    let (result, parameters) = types.split_first().ok_or_else(unsupported)?;
    let result =
        CType::from_ast(result, canonical_type(result), scalars).ok_or_else(unsupported)?;
    let parameters = parameters
        .iter()
        .map(|node| CType::from_ast(node, parameter_type(node), scalars))
        .collect::<Option<Vec<_>>>()
        .ok_or_else(unsupported)?;
    Ok(Prototype {
        symbol: symbol.to_owned(),
        result,
        parameters,
    })
}

fn ast_child(node: &Value) -> Option<&Value> {
    node["inner"].as_array()?.first()
}

fn parameter_type(node: &Value) -> Option<String> {
    match node["kind"].as_str()? {
        "ElaboratedType" | "TypedefType" | "ParenType" => parameter_type(ast_child(node)?),
        "QualType"
            if node["qualifiers"]
                .as_str()?
                .split_whitespace()
                .all(|qualifier| {
                    matches!(qualifier, "const" | "volatile" | "restrict" | "__restrict")
                }) =>
        {
            canonical_type(ast_child(node)?)
        }
        _ => canonical_type(node),
    }
}

fn canonical_type(node: &Value) -> Option<String> {
    let child = || ast_child(node).and_then(canonical_type);
    match node["kind"].as_str()? {
        "BuiltinType" | "RecordType" => node["type"]["qualType"].as_str().map(str::to_owned),
        "ElaboratedType" | "TypedefType" | "ParenType" => child(),
        "QualType" if node["qualifiers"] == "const" => child().map(|ty| {
            if ty.ends_with(" *") {
                format!("{ty} const")
            } else {
                format!("const {ty}")
            }
        }),
        "PointerType" => child().map(|ty| format!("{ty} *")),
        _ => None,
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ImportSpec {
    #[schemars(regex(pattern = crate::model::c_abi::C_SYMBOL_PATTERN))]
    pub(crate) symbol: String,
    pub(crate) id: Option<Id>,
    arguments: Vec<ParameterBinding>,
    archive: Option<ArchivePin>,
    result: Option<CBufferResult>,
    on_overflow: Option<Literal>,
    #[serde(default)]
    #[schemars(extend("uniqueItems" = true))]
    non_null_empty: Vec<usize>,
    /// Declared resource effects. Omission preserves effects when refreshing this import.
    #[schemars(extend("uniqueItems" = true))]
    invalidates: Option<Vec<Id>>,
    pub(crate) wrapper: Option<contract::ImportWrapper>,
}

#[derive(Serialize)]
pub(crate) struct DeclaredImport {
    pub symbol: String,
    pub id: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub wrapper: Option<Id>,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum ParameterBinding {
    Value { parameter: usize },
    Bytes { address: usize, length: usize },
    Resource { parameter: usize, resource: Id },
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct ExportSpec {
    #[schemars(regex(pattern = crate::model::c_abi::C_SYMBOL_PATTERN))]
    pub(crate) symbol: String,
    pub(crate) function: Id,
    pub(crate) id: Option<Id>,
}

pub(crate) fn bind_export(graph: &Graph, prototype: &Prototype, function: Id) -> Outcome<Node> {
    let invalid = |message: &str| {
        failure(
            "invalid_c_export_binding",
            function,
            format!("{}: {message}", prototype.symbol),
        )
    };
    let Some(Node::Function {
        params, returns, ..
    }) = graph.nodes.get(&function)
    else {
        return Err(invalid("select an SPG function for this public symbol"));
    };
    let result = prototype
        .result
        .scalar()
        .filter(|result| result.graph_type() == *returns)
        .ok_or_else(|| invalid("the C result must match the function's scalar result type"))?;
    let mut physical = prototype.parameters.iter();
    let mut logical = Vec::with_capacity(params.len());
    for parameter in params {
        let Some(Node::Parameter { ty, .. }) = graph.nodes.get(parameter) else {
            return Err(invalid("the function needs valid SPG parameters"));
        };
        let c_type = physical
            .next()
            .and_then(|ty| ty.scalar().or_else(|| ty.bytes()))
            .filter(|c_type| c_type.graph_type() == *ty)
            .ok_or_else(|| invalid("the C argument order and types must match the SPG function"))?;
        if ty.is_borrowed_bytes() && physical.next().and_then(CType::scalar) != Some(CAbiType::Size)
        {
            return Err(invalid(
                "a byte pointer for an export needs an immediately following size_t",
            ));
        }
        logical.push(c_type);
    }
    if physical.next().is_some() {
        return Err(invalid(
            "extra C arguments remain after matching the SPG parameters",
        ));
    }
    Ok(Node::CExport {
        symbol: prototype.symbol.clone(),
        function,
        arity: None,
        signature: Some(CSignature {
            params: logical,
            returns: result,
        }),
        result: None,
        layout: None,
    })
}

pub(crate) fn bind(graph: &Graph, prototype: &Prototype, spec: ImportSpec) -> Outcome<Node> {
    let invalid = |message| {
        failure(
            "invalid_c_binding",
            None,
            format!("{}: {message}", prototype.symbol),
        )
    };
    let returns = prototype
        .result
        .scalar()
        .ok_or_else(|| invalid("the result needs a supported scalar C type"))?;
    let mut params = Vec::new();
    let mut order = vec![None; prototype.parameters.len()];
    let mut borrow = None;
    let mut place = |position: usize, argument: CArgument| -> Outcome<()> {
        let slot = order
            .get_mut(position)
            .ok_or_else(|| invalid("a C argument position is out of range"))?;
        if slot.replace(argument).is_some() {
            return Err(invalid("a C argument position was used more than once"));
        }
        Ok(())
    };
    for binding in spec.arguments {
        let logical = params.len();
        match binding {
            ParameterBinding::Value { parameter } => {
                let ty = prototype
                    .parameters
                    .get(parameter)
                    .and_then(CType::scalar)
                    .ok_or_else(|| {
                        invalid("the selected argument needs a supported scalar C type")
                    })?;
                place(parameter, CArgument::Value { parameter: logical })?;
                params.push(ty);
            }
            ParameterBinding::Bytes { address, length } => {
                let ty = prototype
                    .parameters
                    .get(address)
                    .and_then(CType::bytes)
                    .ok_or_else(|| {
                        invalid("the selected address needs a supported byte pointer")
                    })?;
                let captured = spec
                    .result
                    .as_ref()
                    .and_then(|result| result.length_field(logical))
                    .is_some();
                let length_type = prototype.parameters.get(length).and_then(|ty| {
                    if captured {
                        ty.scalar_pointee
                    } else {
                        ty.scalar()
                    }
                });
                let encoding = match (length_type, captured) {
                    (Some(CAbiType::Size), _) => CLengthEncoding::Size,
                    (Some(CAbiType::I32), false) => CLengthEncoding::I32,
                    _ => {
                        return Err(invalid(
                            "the selected length must match its value or in/out contract",
                        ));
                    }
                };
                place(address, CArgument::Address { parameter: logical })?;
                place(
                    length,
                    CArgument::Length {
                        parameter: logical,
                        encoding,
                    },
                )?;
                params.push(ty);
            }
            ParameterBinding::Resource {
                parameter,
                resource,
            } => {
                let Some(Node::CResource { c_tag, .. }) = graph.nodes.get(&resource) else {
                    return Err(invalid("select a declared C resource"));
                };
                if borrow.is_some()
                    || !prototype.parameters.get(parameter).is_some_and(|ty| {
                        ty.canonical.as_deref() == Some(c_resource_pointer(c_tag).as_ref())
                    })
                {
                    return Err(invalid(
                        "one matching opaque resource pointer is supported per call",
                    ));
                }
                place(parameter, CArgument::Resource)?;
                borrow = Some(CResourceBorrow {
                    resource,
                    argument: None,
                });
            }
        }
    }
    let arguments = order
        .into_iter()
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| invalid("each declared C argument needs a binding"))?;
    let invalidates = match (spec.invalidates, spec.id) {
        (Some(resources), _) => resources,
        (None, Some(id)) => match graph.nodes.get(&id) {
            Some(Node::CImport {
                symbol,
                invalidates,
                ..
            }) if !invalidates.is_empty() => {
                let archive = spec.archive.as_ref().or_else(|| {
                    borrow.and_then(|binding| graph.native_archive_pin(binding.resource))
                });
                if symbol != &spec.symbol || graph.native_archive_pin(id) != archive {
                    return Err(failure(
                        "c_import_invalidation_unconfirmed",
                        id,
                        "declare invalidates for the new C symbol or dependency, or use [] to clear it",
                    ));
                }
                invalidates.clone()
            }
            _ => Vec::new(),
        },
        (None, None) => Vec::new(),
    };
    Ok(Node::CImport {
        symbol: spec.symbol,
        signature: CSignature { params, returns },
        archive: spec.archive,
        result: spec.result,
        non_null_empty: spec.non_null_empty,
        borrow,
        invalidates,
        layout: Some(CArgumentLayout {
            arguments,
            on_overflow: spec.on_overflow,
        }),
    })
}
