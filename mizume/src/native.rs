pub(crate) mod affine_fold;
mod archives;
mod c_codegen;
pub(crate) mod c_interface;
pub(crate) mod crc32;
mod entry;
pub(crate) mod equivalence;
mod executable;
mod external_library;
mod fold_lookup;
mod fold_parallel;
pub(crate) mod history_repair;
mod host;
mod literal_repair;
mod lower;
pub(crate) mod pipeline_reference;
mod process;
pub(crate) mod release_probe;
mod returns;
pub(crate) mod sha256;
pub(crate) mod snapshot_repair;
pub(crate) use c_interface::link::check as check_header_link;
pub(crate) use executable::Criterion as ExecutableExample;
pub(crate) use external_library::{LibraryFingerprint, Source as ExternalLibrary};
pub(crate) use fold_parallel::MAX_LANES as MAX_FOLD_LANES;
pub(crate) use literal_repair::{Applied, invert_odd_u32, repair_literal};
pub(crate) use returns::{
    Check as FunctionCheck, Example as FunctionExample, MAX_HISTORY_EXPORTS,
    history::Receipt as HistoryReceipt, run_group as run_function_examples, verified_output_checks,
};

// Compile the private file runtime as one translation unit.
const FILE_RUNTIME_SOURCE: &str = concat!(
    "#line 1 \"mizume/src/native/file_runtime/common.inc\"\n",
    include_str!("native/file_runtime/common.inc"),
    "#line 1 \"mizume/src/native/file_runtime/publication.inc\"\n",
    include_str!("native/file_runtime/publication.inc"),
    "#line 1 \"mizume/src/native/file_runtime/inputs.inc\"\n",
    include_str!("native/file_runtime/inputs.inc"),
    "#line 1 \"mizume/src/native/file_runtime/folds.inc\"\n",
    include_str!("native/file_runtime/folds.inc"),
    "#line 1 \"mizume/src/native/file_runtime/lines.inc\"\n",
    include_str!("native/file_runtime/lines.inc"),
    "#line 1 \"mizume/src/native/file_runtime/values.inc\"\n",
    include_str!("native/file_runtime/values.inc"),
);

use self::host::Host;
use self::process::execute_captured;
use self::process::execute_native;
use crate::{
    check::{Buildable, CheckedGraph, PendingDelegation},
    diagnostic::{AcceptanceFailure, CandidateExecution, Diagnostic, Execution, PendingCondition},
    digest::read_sha256,
    effects::PendingFileEffects,
    kernel::{Outcome, failure},
    model::{BYTE_LIMIT, FileContents, Graph, Id, Input, MAX_PROTECTED_INPUTS, Node},
    store::parent,
};
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsStr,
    fs, io,
    path::{Path, PathBuf},
    process::Command,
    sync::Arc,
};

const OBJECT_SUFFIX: &str = ".o";
const STATIC_ARCHIVE_SUFFIX: &str = ".a";
const C_HEADER_SUFFIX: &str = ".h";

#[derive(Clone, Copy, Default, serde::Deserialize, schemars::JsonSchema)]
#[schemars(inline)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Artifact {
    #[default]
    Executable,
    Dylib,
    Object,
    StaticArchive,
    CHeader,
    CImportHeader,
}

impl Artifact {
    pub(crate) fn output_name_pattern(self) -> Option<String> {
        let (suffix, version) = match self {
            Self::Executable => return None,
            Self::Object => (OBJECT_SUFFIX, ""),
            Self::StaticArchive => (STATIC_ARCHIVE_SUFFIX, ""),
            Self::CHeader | Self::CImportHeader => (C_HEADER_SUFFIX, ""),
            Self::Dylib => {
                let host = Host::current()?;
                let version = if host.is_linux() {
                    r"(?:\.[0-9]+)*"
                } else {
                    ""
                };
                (host.library_suffix(), version)
            }
        };
        Some(format!(r"\{suffix}{version}$"))
    }
}

#[derive(Clone, Copy, Default, serde::Deserialize, schemars::JsonSchema, PartialEq)]
#[schemars(inline)]
#[serde(rename_all = "snake_case")]
pub(crate) enum DeliveryArtifact {
    #[default]
    Executable,
    Dylib,
    StaticArchive,
}

impl DeliveryArtifact {
    pub(crate) fn is_library(self) -> bool {
        matches!(self, Self::Dylib | Self::StaticArchive)
    }

    pub(crate) fn fold_limit_error(self, cap: Option<u32>, options: FoldOptions) -> Option<String> {
        let executable = self == Self::Executable;
        if cap.is_some_and(|bytes| !executable || bytes == 0 || bytes as usize > BYTE_LIMIT) {
            return Some(format!(
                "max_fold_buffer_bytes requires an executable and 1 to {BYTE_LIMIT} bytes"
            ));
        }
        if options.lookup_budget.is_some() && !executable {
            return Some("fold_lookup_budget_bytes requires an executable".to_owned());
        }
        if options
            .max_lanes
            .is_some_and(|lanes| !executable || !(1..=fold_parallel::MAX_LANES).contains(&lanes))
        {
            return Some(format!(
                "fold_parallel_lanes requires an executable and 1 to {} lanes",
                fold_parallel::MAX_LANES
            ));
        }
        None
    }
}

enum BackendArtifact<'a> {
    Executable,
    TestExecutable {
        imports: &'a [&'a str],
    },
    Dylib {
        filename: &'a str,
        exports: &'a Path,
    },
    Object {
        pic: bool,
    },
}

#[derive(Clone, Copy)]
enum LibraryOutput<'a> {
    Shared(&'a str),
    Object,
    StaticArchive,
}

#[derive(Clone, Copy, Eq, PartialEq)]
struct FileRuntime {
    parallel: bool,
    line_index: bool,
    report_broken_pipe: bool,
    report_file_limit: bool,
    check_output_paths: bool,
    directory_input: bool,
    checked_input_diagnostics: bool,
}

struct FileRuntimeFeature {
    flags: &'static [&'static str],
    reserved_symbols: &'static [&'static str],
}

impl FileRuntime {
    fn configure(self, command: &mut Command) {
        command.arg(format!("-DMIZUME_BYTE_LIMIT={BYTE_LIMIT}"));
        if self.check_output_paths {
            command.arg(format!(
                "-DMIZUME_PROTECTED_INPUT_LIMIT={MAX_PROTECTED_INPUTS}"
            ));
        }
        for feature in self.features() {
            command.args(feature.flags);
        }
    }

    fn features(self) -> impl Iterator<Item = FileRuntimeFeature> {
        [
            (
                self.report_broken_pipe,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_HANDLE_SIGPIPE"],
                    reserved_symbols: &["mizume_report_broken_pipe", "signal"],
                },
            ),
            (
                self.report_file_limit,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_HANDLE_SIGXFSZ"],
                    reserved_symbols: &["mizume_report_file_limit", "sigaction", "sigemptyset"],
                },
            ),
            (
                self.checked_input_diagnostics,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_CHECKED_INPUT_DIAGNOSTICS"],
                    reserved_symbols: &["sigaction", "sigemptyset"],
                },
            ),
            (
                self.line_index,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_FILE_INDEX"],
                    reserved_symbols: &[
                        "mizume_line_index_drop",
                        "mizume_line_index_new",
                        "mizume_line_index_insert",
                        "mizume_line_index_insert_payload",
                        "mizume_line_index_seal",
                        "mizume_line_index_find",
                        "mizume_line_index_payload",
                    ],
                },
            ),
            (
                self.parallel,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_FILE_PARALLEL", "-pthread"],
                    reserved_symbols: &[
                        "pthread_create",
                        "pthread_join",
                        "mizume_fold_linear",
                        "mizume_fold_copy_summary",
                    ],
                },
            ),
            (
                self.directory_input,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_DIRECTORY_INPUT"],
                    reserved_symbols: &[
                        "mizume_directory_open",
                        "mizume_directory_close",
                        "mizume_bytes_relative",
                        "mizume_relative_range_open",
                        "mizume_relative_range_close",
                        "openat",
                        "openat64",
                        "openat$NOCANCEL",
                        "syscall",
                    ],
                },
            ),
            (
                self.check_output_paths,
                FileRuntimeFeature {
                    flags: &["-DMIZUME_CHECK_OUTPUT_PATHS"],
                    reserved_symbols: &[
                        "mizume_bytes_save_checked",
                        "stat",
                        "stat64",
                        "stat$INODE64",
                        "lstat",
                        "lstat64",
                        "lstat$INODE64",
                    ],
                },
            ),
        ]
        .into_iter()
        .filter_map(|(enabled, feature)| enabled.then_some(feature))
    }
}

#[derive(Clone, Copy, Default)]
pub(crate) struct FoldOptions {
    pub(crate) lookup_budget: Option<u32>,
    pub(crate) max_lanes: Option<u8>,
}

struct FoldPlan {
    lookup: Option<fold_lookup::Plan>,
    parallel: Option<fold_parallel::Plan>,
}

impl FoldPlan {
    fn derive(program: &Buildable<'_>, options: FoldOptions) -> Self {
        let lookup = options
            .lookup_budget
            .map(|budget| fold_lookup::Plan::derive(program, budget));
        let parallel = options
            .max_lanes
            .map(|lanes| fold_parallel::Plan::derive(program, lanes, lookup.as_ref()));
        Self { lookup, parallel }
    }

    fn uses_parallel(&self) -> bool {
        self.parallel
            .as_ref()
            .is_some_and(|plan| !plan.folds.is_empty())
    }
}

fn clang_command() -> Command {
    let mut command = Command::new("clang");
    if let Some(host) = Host::current() {
        host.configure_clang(&mut command);
    }
    command
}

pub(crate) fn shared_library_name(name: &OsStr) -> Outcome<&str> {
    let host = Host::required()?;
    name.to_str()
        .filter(|name| host.accepts_library_name(name))
        .ok_or_else(|| {
            let allowed = match host {
                Host::MacArm64 | Host::MacX86_64 => ".dylib",
                Host::LinuxAarch64Gnu | Host::LinuxX86_64Gnu => ".so or versioned .so",
            };
            failure(
                "invalid_output",
                None,
                format!("use a UTF-8 {allowed} filename"),
            )
        })
}

#[derive(Serialize)]
pub(crate) struct Compiled {
    status: &'static str,
    revision: u32,
    output: PathBuf,
    #[serde(skip_serializing_if = "Option::is_none")]
    archive_sha256: Option<String>,
}

pub(crate) fn compile(graph: &Graph, output: &Path, artifact: Artifact) -> Outcome<Compiled> {
    let directory = parent(output).canonicalize().map_err(output_failure)?;
    let name = output
        .file_name()
        .ok_or_else(|| failure("invalid_output", None, "output needs a file name"))?;
    let destination = directory.join(name);
    let mut result = Compiled {
        status: "built",
        revision: graph.revision,
        output: output.to_owned(),
        archive_sha256: None,
    };
    let staged = match artifact {
        Artifact::Executable => StagedBinary::build(&Buildable::new(graph)?, Some(&directory))?,
        Artifact::CHeader | Artifact::CImportHeader => {
            publish_c_header(
                graph,
                &directory,
                &destination,
                matches!(artifact, Artifact::CImportHeader),
            )?;
            return Ok(result);
        }
        Artifact::Dylib => {
            let filename = shared_library_name(name)?;
            stage_library(
                &CheckedGraph::new(graph)?,
                &directory,
                LibraryOutput::Shared(filename),
            )?
            .artifact
        }
        Artifact::Object => {
            require_suffix(name, OBJECT_SUFFIX)?;
            stage_library(
                &CheckedGraph::new(graph)?,
                &directory,
                LibraryOutput::Object,
            )?
            .artifact
        }
        Artifact::StaticArchive => {
            require_suffix(name, STATIC_ARCHIVE_SUFFIX)?;
            let staged = stage_library(
                &CheckedGraph::new(graph)?,
                &directory,
                LibraryOutput::StaticArchive,
            )?
            .artifact;
            let file = fs::File::open(&staged.binary).map_err(output_failure)?;
            result.archive_sha256 = Some(read_sha256(file).map_err(output_failure)?);
            staged
        }
    };
    staged.publish(&destination)?;
    Ok(result)
}

fn require_suffix(name: &OsStr, suffix: &str) -> Outcome<()> {
    if name
        .to_str()
        .is_some_and(|filename| filename.ends_with(suffix))
    {
        Ok(())
    } else {
        Err(failure(
            "invalid_output",
            None,
            format!("use a UTF-8 {suffix} filename"),
        ))
    }
}

pub(crate) struct StagedLibrary {
    artifact: StagedBinary,
    linked_archive: Option<LinkedArchive>,
    has_external: bool,
}

struct LinkedArchive {
    image: PathBuf,
    image_sha256: String,
    archive_sha256: String,
}

impl StagedLibrary {
    fn loadable_path(&self) -> &Path {
        self.linked_archive
            .as_ref()
            .map_or(&self.artifact.binary, |linked| linked.image.as_path())
    }

    fn require_checked_image(&self) -> Outcome<()> {
        if let Some(linked) = &self.linked_archive {
            require_artifact_digest(&linked.image, &linked.image_sha256)?;
        }
        Ok(())
    }
}

// LLVM can lower a comparison against zero to bcmp.
pub(crate) const VIEW_COMPARISON_SYMBOLS: [&str; 2] = ["memcmp", "bcmp"];

// LLVM can turn copies of uniform constants into a fill on the native target.
const VIEW_COPY_SYMBOLS: [&str; 4] = ["memmove", "memcpy", "memset", "bzero"];
const BYTE_FILL_SYMBOLS: [&str; 2] = ["memset", "bzero"];

pub(crate) fn byte_memory_symbols(node: &Node) -> &'static [&'static str] {
    match node {
        Node::ViewCopy { .. } => &VIEW_COPY_SYMBOLS,
        Node::EncodeBinaryRecord { .. } => &BYTE_FILL_SYMBOLS,
        Node::FoldFile {
            output: Some(output),
            ..
        } if output.encode_layout.is_some() => &BYTE_FILL_SYMBOLS,
        _ => &[],
    }
}

fn byte_memory_reservations(graph: &Graph) -> BTreeSet<&'static str> {
    graph
        .nodes
        .values()
        .flat_map(byte_memory_symbols)
        .copied()
        .collect()
}

fn stage_library(
    checked: &CheckedGraph<'_>,
    parent: &Path,
    output: LibraryOutput<'_>,
) -> Outcome<StagedLibrary> {
    let graph = checked.graph();
    let (ir, imports, compares_views) =
        c_codegen::llvm(checked, !matches!(output, LibraryOutput::Shared(_)))?;
    let archive = matches!(output, LibraryOutput::StaticArchive);
    if archive && !imports.is_empty() {
        return Err(failure(
            "static_archive_requires_self_contained_library",
            None,
            "use an object and link its external dependencies in the consuming build",
        ));
    }
    let directory = tempfile::tempdir_in(parent).map_err(output_failure)?;
    let exports = directory.path().join("exports.txt");
    let (backend, libraries) = if let LibraryOutput::Shared(filename) = output {
        let names = Host::required()?
            .export_list(crate::model::c_abi::exports(graph).map(|(_, symbol, _, _)| symbol));
        fs::write(&exports, names).map_err(output_failure)?;
        let mut reserved: Vec<_> = byte_memory_reservations(graph).into_iter().collect();
        if compares_views {
            reserved.extend(VIEW_COMPARISON_SYMBOLS);
        }
        (
            BackendArtifact::Dylib {
                filename,
                exports: &exports,
            },
            archives::stage(graph, &imports, None, directory.path(), &reserved)?,
        )
    } else {
        (BackendArtifact::Object { pic: archive }, Vec::new())
    };
    let mut binary = generate(ir, None, backend, directory.path(), &libraries)?;
    if archive {
        binary = archives::pack_object(&binary, directory.path())?;
    }
    Ok(StagedLibrary {
        artifact: StagedBinary { binary, directory },
        linked_archive: None,
        has_external: !imports.is_empty(),
    })
}

fn link_staged_archive(graph: &Graph, archive: &StagedBinary) -> Outcome<LinkedArchive> {
    let archive_sha256 = file_digest(&archive.binary)?;
    let directory = archive
        .directory
        .path()
        .canonicalize()
        .map_err(output_failure)?;
    let host = Host::required()?;
    let filename = format!("archive-check{}", host.library_suffix());
    let image = directory.join(&filename);
    let exports = directory.join("exports.txt");
    let names =
        host.export_list(crate::model::c_abi::exports(graph).map(|(_, symbol, _, _)| symbol));
    fs::write(&exports, names).map_err(output_failure)?;
    let mut command = clang_command();
    host.shared_library(&mut command, &filename, &exports);
    let name = archive.binary.file_name().expect("staged archive filename");
    host.include_archive(&mut command, &directory.join(name));
    run_backend(command.arg("-o").arg(&image))?;
    require_artifact_digest(&archive.binary, &archive_sha256)?;
    let image_sha256 = file_digest(&image)?;
    Ok(LinkedArchive {
        image,
        image_sha256,
        archive_sha256,
    })
}

fn publish_c_header(
    graph: &Graph,
    directory: &Path,
    destination: &Path,
    imports: bool,
) -> Outcome<()> {
    if destination
        .extension()
        .and_then(|extension| extension.to_str())
        != C_HEADER_SUFFIX.strip_prefix('.')
    {
        return Err(failure(
            "invalid_output",
            None,
            format!("use a {C_HEADER_SUFFIX} filename"),
        ));
    }
    let text = c_codegen::c_header(graph, imports)?;
    let stage = tempfile::tempdir_in(directory).map_err(output_failure)?;
    let header = stage.path().join("interface.h");
    fs::write(&header, text).map_err(output_failure)?;
    for (standard, language) in [("c17", "c-header"), ("c++17", "c++-header")] {
        let validation = clang_command()
            .arg(format!("-std={standard}"))
            .args([
                "-x",
                language,
                "-fsyntax-only",
                "-pedantic-errors",
                "-Werror",
                "-ferror-limit=2",
            ])
            .arg(&header)
            .output()
            .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
        if !validation.status.success() {
            return Err(failure(
                "invalid_c_header",
                None,
                String::from_utf8_lossy(&validation.stderr),
            ));
        }
    }
    fs::hard_link(header, destination).map_err(output_failure)
}

pub struct StagedBinary {
    binary: PathBuf,
    directory: tempfile::TempDir,
}

impl StagedBinary {
    fn build(program: &Buildable<'_>, parent: Option<&Path>) -> Outcome<Self> {
        Self::from_code(
            &executable::Code::new(program, None)?,
            program.graph(),
            parent,
        )
    }

    fn from_code(code: &executable::Code, graph: &Graph, parent: Option<&Path>) -> Outcome<Self> {
        let directory = match parent {
            Some(path) => tempfile::tempdir_in(path),
            None => tempfile::tempdir(),
        }
        .map_err(output_failure)?;
        let location = directory.path().canonicalize().map_err(output_failure)?;
        let mut reserved = executable_reserved_symbols(code.file_runtime, code.compares_views);
        reserved.extend(byte_memory_reservations(graph));
        if code.loads_arm_hwcap {
            reserved.push("getauxval");
        }
        let checksum = code.crc32.as_ref().map(|plan| archives::Import {
            origin: *plan.folds.first().expect("a selected CRC plan has folds"),
            digest: &plan.archive_sha256,
            symbol: crc32::SYMBOL,
        });
        let libraries = archives::stage(graph, &code.imports, checksum, &location, &reserved)?;
        let binary = generate(
            &code.llvm,
            code.file_runtime,
            BackendArtifact::Executable,
            &location,
            &libraries,
        )?;
        Ok(Self { binary, directory })
    }

    pub fn publish(&self, destination: &Path) -> Outcome<()> {
        fs::hard_link(&self.binary, destination).map_err(output_failure)
    }
}

fn executable_reserved_symbols(
    file_runtime: Option<FileRuntime>,
    compares_views: bool,
) -> Vec<&'static str> {
    let mut reserved = vec![
        "main",
        "malloc",
        "free",
        "_Exit",
        "calloc",
        "realloc",
        "open",
        "fstat",
        "fstat$INODE64",
        "read",
        "write",
        "close",
        "unlink",
        "mkstemp",
        "rename",
        "mizume_bytes_new",
        "mizume_file_bytes",
        "mizume_file_fold",
        "mizume_bytes_drop",
        "mizume_bytes_len",
        "mizume_bytes_data",
        "mizume_bytes_truncate",
        "mizume_bytes_at",
        "mizume_bytes_append",
        "mizume_bytes_append_view",
        "mizume_bytes_repeat",
        "mizume_bytes_append_i32",
        "mizume_bytes_save",
        "mizume_output_begin",
        "mizume_output_candidate",
        "mizume_output_view",
        "mizume_output_finish",
        "mizume_abort",
    ];
    reserved.extend(VIEW_COPY_SYMBOLS);
    if compares_views || file_runtime.is_some() {
        reserved.extend(VIEW_COMPARISON_SYMBOLS);
    }
    if let Some(runtime) = file_runtime {
        reserved.extend([
            "fwrite",
            "fflush",
            "strlen",
            "strcmp",
            "dup",
            "getenv",
            "fileno",
            "fdopen",
            "fclose",
            "fcntl",
            "lseek",
            "ftruncate",
            "ftruncate64",
            "pread",
            "pread64",
            "mizume_range_open",
            "mizume_range_close",
            "mizume_artifact_new",
            "mizume_artifact_append",
            "mizume_artifact_append_range",
            "mizume_artifact_finish",
            "mizume_artifact_drop",
            "mizume_artifact_submit",
            "mizume_bytes_range",
            "mizume_path_is_dash",
            "memchr",
            "strrchr",
            "mizume_file_fold_status",
            "mizume_file_lines",
            "mizume_file_blocks",
            "mizume_file_line_pair",
            "mizume_file_select_lines",
            "mizume_file_count_line_keys",
            "mizume_line_append_bytes",
            "mizume_line_append_size",
            "mizume_line_append_i64",
            "mizume_line_fallback",
            "mizume_file_transform",
            "mizume_cli_parse",
            "mizume_cli_usage",
            "mizume_bytes_append_text",
            "mizume_bytes_append_i64",
            "mizume_bytes_append_size",
            "mizume_bytes_write_stream",
        ]);
        reserved.extend(
            runtime
                .features()
                .flat_map(|feature| feature.reserved_symbols.iter().copied()),
        );
    }
    reserved
}

fn output_failure(error: io::Error) -> Vec<Diagnostic> {
    let code = if error.kind() == io::ErrorKind::AlreadyExists {
        "output_exists"
    } else {
        "output_failed"
    };
    failure(code, None, error.to_string())
}

pub fn verify(graph: &Graph) -> Outcome<Verification<'_>> {
    verify_with_evidence(graph, None)
}

#[derive(Clone, Serialize)]
pub(crate) struct ExecutableObservation {
    #[serde(skip)]
    pub requirement: Id,
    #[serde(skip)]
    pub passed: bool,
    pub execution: Execution,
    expected_exit_code: u8,
    failed_file_count: usize,
    failed_files: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    failed_streams: Vec<crate::model::StandardStream>,
}

pub(crate) fn run_executable_examples<'a>(
    graph: &'a Graph,
    criteria: &[ExecutableExample<'a>],
    verified: Option<&VerifiedExecutable>,
) -> Outcome<Vec<ExecutableObservation>> {
    let target = verified.map_or(
        executable::VerificationTarget::Temporary,
        executable::VerificationTarget::Verified,
    );
    let report = executable::verify(Buildable::new(graph)?, criteria.to_vec(), target)?;
    Ok(report
        .checks
        .into_iter()
        .map(|check| {
            let execution = check.run.map_or_else(
                || {
                    report
                        .execution
                        .expect("zero-argument example has a shared execution")
                },
                |index| report.runs[index].execution,
            );
            let failed = check.files.iter().filter(|file| !file.passed);
            let failed_file_count = failed.clone().count();
            let failed_files = failed.take(4).map(|file| file.name.to_owned()).collect();
            ExecutableObservation {
                requirement: check.requirement,
                passed: check.passed,
                execution,
                expected_exit_code: check.expected,
                failed_file_count,
                failed_files,
                failed_streams: check.failed_streams(),
            }
        })
        .collect())
}

pub(crate) fn verify_with_evidence<'a>(
    graph: &'a Graph,
    previous: Option<&FunctionEvidence>,
) -> Outcome<Verification<'a>> {
    Ok(verify_native(
        CheckedGraph::new(graph)?,
        VerificationTarget::Examples {
            functions: previous,
            executable: None,
            retargeted: None,
        },
    )?
    .0)
}

/// Recheck saved examples through a new C symbol within the same verification run.
pub(crate) struct RetargetedCExamples {
    pub export: Id,
    pub sources: Vec<Id>,
}

impl RetargetedCExamples {
    fn cases<'a>(&'a self, graph: &'a Graph) -> Outcome<Vec<FunctionExample<'a>>> {
        let memberships = graph.function_memberships();
        self.sources
            .iter()
            .map(|&id| {
                if let Some(Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(expected),
                    substitute: None,
                    ..
                }) = graph.nodes.get(&id)
                    && let [source] = targets.as_slice()
                    && *source != self.export
                    && matches!(graph.nodes.get(source), Some(Node::CExport { .. }))
                    && matches!(graph.nodes.get(&self.export), Some(Node::CExport { .. }))
                    && crate::check::example_target_matches(
                        graph,
                        &memberships,
                        self.export,
                        expected.ty(),
                        inputs,
                    )
                {
                    return Ok(FunctionExample {
                        requirement: id,
                        target: self.export,
                        inputs,
                        expected,
                    });
                }
                Err(failure(
                    "invalid_c_case_source",
                    id,
                    "use a compatible direct saved C example for the new export",
                ))
            })
            .collect()
    }

    fn includes(&self, result: &FunctionCheck) -> bool {
        result.result.c_export == Some(self.export) && self.sources.contains(&result.requirement)
    }
}

pub(crate) fn verify_in_session<'a>(
    graph: &'a Graph,
    previous: Option<&SessionEvidence>,
    retargeted: Option<&RetargetedCExamples>,
) -> Outcome<Verification<'a>> {
    let functions = previous.and_then(|evidence| evidence.functions.as_ref());
    let executable = previous.and_then(|evidence| {
        evidence
            .executable
            .as_ref()
            .map(|exec| (evidence.graph.as_ref(), exec))
    });
    Ok(verify_native(
        CheckedGraph::new(graph)?,
        VerificationTarget::Examples {
            functions,
            executable,
            retargeted,
        },
    )?
    .0)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum CheckRun {
    Full,
    Candidate,
    ObserveRecord,
    ObserveReference,
    CaptureLibrary,
}

const INCONCLUSIVE_CANDIDATE: &str = "incomplete_candidate_execution";

fn incomplete_candidate(
    node: impl Into<Option<Id>>,
    message: &'static str,
    execution: CandidateExecution,
) -> crate::kernel::Failure {
    let mut diagnostic = Diagnostic::new(INCONCLUSIVE_CANDIDATE, node, message);
    diagnostic.candidate_execution = Some(execution);
    vec![diagnostic]
}

pub(crate) use returns::{observe_records, observe_reference_records};

pub(crate) fn probe_return_examples(
    graph: &Graph,
    examples: &[FunctionExample<'_>],
) -> Outcome<Option<Vec<FunctionCheck>>> {
    match returns::probe_group(graph, examples) {
        Ok(checks) => Ok(Some(checks)),
        Err(diagnostics)
            if diagnostics
                .iter()
                .any(|diagnostic| diagnostic.code == INCONCLUSIVE_CANDIDATE) =>
        {
            Ok(None)
        }
        Err(diagnostics) => Err(diagnostics),
    }
}

pub(crate) fn verify_candidate<'a>(
    checked: CheckedGraph<'a>,
    previous: Option<&FunctionEvidence>,
) -> Outcome<Result<Verification<'a>, CandidateExecution>> {
    match verify_native(checked, VerificationTarget::Trial(previous)) {
        Ok((report, _)) => Ok(Ok(report)),
        Err(diagnostics) => {
            match diagnostics
                .first()
                .and_then(|item| item.candidate_execution)
            {
                Some(execution) => Ok(Err(execution)),
                None => Err(diagnostics),
            }
        }
    }
}

pub(crate) struct FunctionEvidence {
    graph: Arc<Graph>,
    checks: BTreeMap<Id, FunctionCheck>,
}

impl FunctionEvidence {
    pub(crate) fn new(graph: Arc<Graph>, checks: Vec<FunctionCheck>) -> Option<Self> {
        let checks: BTreeMap<_, _> = checks
            .into_iter()
            .filter(FunctionCheck::reusable_observation)
            .map(|check| (check.requirement, check))
            .collect();
        (!checks.is_empty()).then_some(Self { graph, checks })
    }
}

pub(crate) struct Observations {
    functions: Vec<FunctionCheck>,
    executable: Option<executable::Evidence>,
}

pub(crate) struct SessionEvidence {
    graph: Arc<Graph>,
    functions: Option<FunctionEvidence>,
    executable: Option<executable::Evidence>,
}

impl SessionEvidence {
    pub(crate) fn new(graph: Arc<Graph>, observed: Observations) -> Option<Self> {
        let functions = FunctionEvidence::new(Arc::clone(&graph), observed.functions);
        (functions.is_some() || observed.executable.is_some()).then_some(Self {
            graph,
            functions,
            executable: observed.executable,
        })
    }
}

pub(crate) struct VerifiedExecutable {
    binary: StagedBinary,
    sha256: String,
    evidence: executable::Evidence,
    max_fold_buffer_bytes: Option<u32>,
}

pub(crate) struct VerifiedLibrary {
    pub(crate) library: StagedLibrary,
    checks: BTreeMap<Id, FunctionCheck>,
    sha256: String,
}

impl VerifiedLibrary {
    pub(crate) fn matching_example(
        &self,
        graph: &Graph,
        example: FunctionExample<'_>,
    ) -> Option<FunctionCheck> {
        let observed = self.checks.get(&example.requirement)?;
        let (None, current) = FunctionExample::from_requirement(
            example.requirement,
            graph.nodes.get(&example.requirement)?,
        )?
        else {
            return None;
        };
        (current == example).then(|| observed.clone())
    }
}

pub(crate) enum VerifiedArtifact {
    Executable(VerifiedExecutable),
    Library(VerifiedLibrary),
}

pub(crate) struct VerifiedRequirements {
    pub(crate) native: Vec<Id>,
    pub(crate) structural: Vec<Id>,
    pending_retained: Option<(Id, PendingCondition)>,
}

impl VerifiedRequirements {
    pub(crate) fn require_resolved(&self) -> Outcome<()> {
        require_resolved(self.pending_retained)
    }
}

fn require_resolved(pending: Option<(Id, PendingCondition)>) -> Outcome<()> {
    if let Some((requirement, reason)) = pending {
        let mut diagnostic = Diagnostic::new(
            "pending_verification_conditions",
            requirement,
            "a required structural condition is unresolved",
        );
        diagnostic.pending_condition = Some(reason);
        return Err(vec![diagnostic]);
    }
    Ok(())
}

impl VerifiedArtifact {
    pub(crate) fn optimization_receipt(&self) -> impl Serialize + '_ {
        #[derive(Serialize, Default)]
        struct Receipt<'a> {
            #[serde(skip_serializing_if = "Option::is_none")]
            fold_lookup: Option<&'a fold_lookup::Receipt>,
            #[serde(skip_serializing_if = "Option::is_none")]
            fold_parallel: Option<&'a fold_parallel::Receipt>,
            #[serde(skip_serializing_if = "Option::is_none")]
            crc32: Option<&'a crc32::Plan>,
            #[serde(skip_serializing_if = "Option::is_none")]
            crc32_builtin: Option<&'a crc32::BuiltinPlan>,
        }
        let Self::Executable(executable) = self else {
            return Receipt::default();
        };
        let folds = executable.evidence.folds.as_ref();
        Receipt {
            fold_lookup: folds
                .and_then(|folds| folds.lookup.as_ref())
                .map(|plan| &plan.receipt),
            fold_parallel: folds
                .and_then(|folds| folds.parallel.as_ref())
                .map(|plan| &plan.receipt),
            crc32: executable.evidence.crc32(),
            crc32_builtin: executable.evidence.crc32_builtin(),
        }
    }

    pub(crate) fn check_call_history(
        &self,
        graph: &Graph,
        approved: &Graph,
        exports: &[Id],
    ) -> Outcome<Vec<HistoryReceipt>> {
        let Self::Library(artifact) = self else {
            return Err(failure(
                "invalid_release_policy",
                None,
                "call history requires a library",
            ));
        };
        let receipts = returns::history::verify(graph, approved, exports, &artifact.library)?;
        self.require_unchanged()?;
        Ok(receipts)
    }

    fn staged(&self) -> &StagedBinary {
        match self {
            Self::Executable(executable) => &executable.binary,
            Self::Library(verified) => &verified.library.artifact,
        }
    }

    pub(crate) fn check_release_probe(
        &self,
        approval: &release_probe::Approval,
        prepared: release_probe::Prepared,
    ) -> Outcome<release_probe::Receipt> {
        approval.check(&self.staged().binary, self.sha256(), prepared)
    }

    pub(crate) fn sha256(&self) -> &str {
        match self {
            Self::Executable(executable) => &executable.sha256,
            Self::Library(verified) => &verified.sha256,
        }
    }

    pub(crate) fn is_unchanged(&self) -> Outcome<bool> {
        matches_file_digest(&self.staged().binary, self.sha256())
    }

    pub(crate) fn require_unchanged(&self) -> Outcome<()> {
        require_artifact_digest(&self.staged().binary, self.sha256())?;
        if let Self::Library(verified) = self {
            verified.library.require_checked_image()?;
        }
        Ok(())
    }

    pub(crate) fn library_observations(
        &self,
    ) -> Option<(&str, impl Iterator<Item = &FunctionCheck> + Clone)> {
        let Self::Library(artifact) = self else {
            return None;
        };
        Some((&artifact.sha256, artifact.checks.values()))
    }

    pub(crate) fn publish(
        &self,
        path: &Path,
        before_publish: impl FnOnce() -> Outcome<()>,
    ) -> Outcome<()> {
        self.require_unchanged()?;
        before_publish()?;
        self.staged().publish(path)
    }
}

fn require_c_examples(graph: &Graph) -> Outcome<()> {
    if !graph.nodes.values().any(|node| {
        matches!(node, Node::Requirement { targets, expected_result: Some(_), .. }
            if matches!(targets.as_slice(), [id] if matches!(graph.nodes.get(id), Some(Node::CExport { .. }))))
    }) {
        return Err(failure(
            "no_c_boundary_requirements",
            None,
            "library verification needs at least one C export example",
        ));
    }
    Ok(())
}

pub(crate) fn verify_library_for_evidence(graph: &Graph) -> Outcome<(Verification<'_>, String)> {
    let directory = tempfile::tempdir().map_err(output_failure)?;
    let filename = format!("mizume-evidence{}", Host::required()?.library_suffix());
    require_c_examples(graph)?;
    let checked = CheckedGraph::new(graph)?;
    let library = stage_library(&checked, directory.path(), LibraryOutput::Shared(&filename))?;
    run_staged_library(checked, &library)
}

pub(crate) fn verify_external_library(
    graph: &Graph,
    image: ExternalLibrary<'_>,
    examples: &[FunctionExample<'_>],
) -> Outcome<(Vec<FunctionCheck>, LibraryFingerprint)> {
    let (checks, digest) = run_external_library(graph, image, examples, CheckRun::Full, None)?;
    let mut diagnostics: Vec<_> = checks
        .iter()
        .filter_map(FunctionCheck::diagnostic)
        .collect();
    if !diagnostics.is_empty() {
        crate::diagnostic::summarize_native_failures(&mut diagnostics);
        return Err(diagnostics);
    }
    Ok((checks, digest))
}

pub(crate) fn capture_external_library(
    graph: &Graph,
    image: ExternalLibrary<'_>,
    examples: &[FunctionExample<'_>],
) -> Outcome<(Vec<FunctionCheck>, LibraryFingerprint)> {
    run_external_library(graph, image, examples, CheckRun::CaptureLibrary, None)
}

pub(crate) fn capture_approved_library(
    graph: &Graph,
    image: &Path,
    sha256: &str,
    examples: &[FunctionExample<'_>],
) -> Outcome<Vec<FunctionCheck>> {
    run_external_library(
        graph,
        ExternalLibrary::File(image),
        examples,
        CheckRun::CaptureLibrary,
        Some(sha256),
    )
    .map(|(checks, _)| checks)
}

fn run_external_library(
    graph: &Graph,
    image: ExternalLibrary<'_>,
    examples: &[FunctionExample<'_>],
    mode: CheckRun,
    approved_sha256: Option<&str>,
) -> Outcome<(Vec<FunctionCheck>, LibraryFingerprint)> {
    let staged = external_library::stage(image)?;
    if approved_sha256.is_some_and(|expected| expected != staged.fingerprint.sha256) {
        return Err(failure(
            "external_library_approval_mismatch",
            None,
            "the staged library differs from the approved SHA-256",
        ));
    }
    let checks =
        returns::run_group_with_mode(graph, None, examples, mode, None, Some(&staged.library))?;
    staged.require_match()?;
    Ok((checks, staged.fingerprint))
}

fn run_staged_library<'a>(
    checked: CheckedGraph<'a>,
    library: &StagedLibrary,
) -> Outcome<(Verification<'a>, String)> {
    let path = &library.artifact.binary;
    let digest = match &library.linked_archive {
        Some(linked) => linked.archive_sha256.clone(),
        None => file_digest(path)?,
    };
    let (report, _) = verify_native(checked, VerificationTarget::Library(library))?;
    require_artifact_digest(path, &digest)?;
    library.require_checked_image()?;
    Ok((report, digest))
}

fn require_artifact_digest(path: &Path, expected: &str) -> Outcome<()> {
    if !matches_file_digest(path, expected)? {
        return Err(failure(
            "verified_artifact_changed",
            None,
            "the staged bytes of the verified artifact changed",
        ));
    }
    Ok(())
}

fn matches_file_digest(path: &Path, expected: &str) -> Outcome<bool> {
    Ok(
        fs::symlink_metadata(path).is_ok_and(|metadata| metadata.is_file())
            && file_digest(path)? == expected,
    )
}

fn file_digest(path: &Path) -> Outcome<String> {
    read_sha256(fs::File::open(path).map_err(output_failure)?).map_err(output_failure)
}

pub(crate) fn verified_artifact(
    checked: CheckedGraph<'_>,
    output: &Path,
    artifact: DeliveryArtifact,
    max_fold_buffer_bytes: Option<u32>,
    fold_options: FoldOptions,
) -> Outcome<(VerifiedRequirements, VerifiedArtifact)> {
    let graph = checked.graph();
    let directory = parent(output);
    if artifact.is_library() {
        let name = output
            .file_name()
            .ok_or_else(|| failure("invalid_output", None, "output needs a file name"))?;
        let output = if artifact == DeliveryArtifact::StaticArchive {
            require_suffix(name, STATIC_ARCHIVE_SUFFIX)?;
            LibraryOutput::StaticArchive
        } else {
            LibraryOutput::Shared(shared_library_name(name)?)
        };
        require_c_examples(graph)?;
        let mut library = stage_library(&checked, directory, output)?;
        if artifact == DeliveryArtifact::StaticArchive {
            library.linked_archive = Some(link_staged_archive(graph, &library.artifact)?);
        }
        let (mut report, sha256) = run_staged_library(checked, &library)?;
        let passed = report.for_delivery(graph)?;
        let checks = report
            .function_checks
            .into_iter()
            .filter(|check| check.result.c_export.is_some())
            .map(|check| (check.requirement, check))
            .collect();
        return Ok((
            passed,
            VerifiedArtifact::Library(VerifiedLibrary {
                library,
                checks,
                sha256,
            }),
        ));
    }
    let (mut report, binary) = verify_native(
        checked,
        VerificationTarget::Executable(executable::ReleaseTarget {
            directory,
            max_fold_buffer_bytes,
            fold_options,
        }),
    )?;
    let passed = report.for_delivery(graph)?;
    let (binary, sha256) = binary.ok_or_else(|| {
        failure(
            "no_executable_requirements",
            None,
            "deliver needs an exit-code requirement that exercises the emitted executable",
        )
    })?;
    let evidence = report
        .executable_observations
        .expect("a verified executable has observations");
    Ok((
        passed,
        VerifiedArtifact::Executable(VerifiedExecutable {
            binary,
            sha256,
            evidence,
            max_fold_buffer_bytes,
        }),
    ))
}

#[derive(Clone, Copy)]
enum VerificationTarget<'a> {
    Examples {
        functions: Option<&'a FunctionEvidence>,
        executable: Option<(&'a Graph, &'a executable::Evidence)>,
        retargeted: Option<&'a RetargetedCExamples>,
    },
    Trial(Option<&'a FunctionEvidence>),
    Library(&'a StagedLibrary),
    Executable(executable::ReleaseTarget<'a>),
}

fn verify_native<'a>(
    checked: CheckedGraph<'a>,
    target: VerificationTarget<'_>,
) -> Outcome<(Verification<'a>, Option<(StagedBinary, String)>)> {
    let retargeted = match target {
        VerificationTarget::Examples { retargeted, .. } => retargeted,
        _ => None,
    };
    let graph = checked.graph();
    let analysis = checked.analysis();
    let interface = graph.entry_interface();
    let pending_file_effects = analysis.pending_file_effects.clone();
    let pending_delegations = analysis.pending_delegations.clone();
    let mut criteria = Vec::new();
    let mut manual = Vec::new();
    let mut structural = Vec::new();
    let mut examples = BTreeMap::new();
    for (&id, node) in &graph.nodes {
        let Some(checks) = node.requirement_checks() else {
            continue;
        };
        if checks.structural()
            && pending_file_effects
                .binary_search_by_key(&id, |pending| pending.requirement)
                .is_err()
            && pending_delegations
                .binary_search_by_key(&id, |pending| pending.requirement)
                .is_err()
        {
            structural.push(id);
        }
        if let Some(criterion) = ExecutableExample::from_requirement(interface, id, node)
            .map_err(|message| failure("invalid_executable_arguments", id, message))?
        {
            criteria.push(criterion);
            continue;
        }
        if let Some((substitute, example)) = FunctionExample::from_requirement(id, node) {
            examples
                .entry(substitute)
                .or_insert_with(Vec::new)
                .push(example);
        } else if !checks.has_saved_condition() {
            manual.push(id);
        }
    }

    if let Some(retargeted) = retargeted {
        examples
            .entry(None)
            .or_default()
            .extend(retargeted.cases(graph)?);
    }
    let (previous, mode, library) = match target {
        VerificationTarget::Examples { functions, .. } => (functions, CheckRun::Full, None),
        VerificationTarget::Trial(previous) => (previous, CheckRun::Candidate, None),
        VerificationTarget::Library(library) => (None, CheckRun::Full, Some(library)),
        VerificationTarget::Executable(_) => (None, CheckRun::Full, None),
    };
    let (function_checks, reused_function_checks) =
        returns::verify(graph, &examples, previous, mode, library)?;
    let (retargeted_checks, function_checks) = match retargeted {
        Some(retargeted) => function_checks
            .into_iter()
            .partition(|check| retargeted.includes(check)),
        None => (Vec::new(), function_checks),
    };
    if let Some(retargeted) = retargeted
        && retargeted_checks.len() != retargeted.sources.len()
    {
        return Err(failure(
            "missing_alias_checks",
            retargeted.export,
            "expected one verification through the new C symbol for each matched example",
        ));
    }
    let mut report = Verification {
        revision: graph.revision,
        execution: None,
        runs: Vec::new(),
        checks: Vec::new(),
        manual,
        structural,
        pending_file_effects,
        pending_delegations,
        literal_repairs: literal_repair::suggest(graph, &function_checks),
        function_checks,
        retargeted_checks,
        reuse_counts: ReuseCounts {
            reused_function_checks,
            reused_executable_checks: 0,
        },
        executable_observations: None,
    };
    if criteria.is_empty() {
        return Ok((report, None));
    }
    let execution = match target {
        VerificationTarget::Examples {
            executable: Some((graph, evidence)),
            ..
        } => executable::VerificationTarget::Session(graph, evidence),
        VerificationTarget::Trial(_) => executable::VerificationTarget::Trial,
        VerificationTarget::Executable(target) => executable::VerificationTarget::Release(target),
        VerificationTarget::Examples { .. } | VerificationTarget::Library(_) => {
            executable::VerificationTarget::Temporary
        }
    };
    let executable = executable::verify(Buildable::from_checked(&checked)?, criteria, execution)?;
    report.execution = executable.execution;
    report.runs = executable.runs;
    report.checks = executable.checks;
    report.reuse_counts.reused_executable_checks = executable.reused;
    report.executable_observations = Some(executable.evidence);
    Ok((report, executable.release))
}

fn file_matches(path: &Path, expected: Option<&FileContents>) -> io::Result<bool> {
    let metadata = match fs::symlink_metadata(path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(expected.is_none()),
        Err(error) => return Err(error),
    };
    let Some(bytes) = expected else {
        return Ok(false);
    };
    if !metadata.is_file() || metadata.len() != bytes.len() as u64 {
        return Ok(false);
    }
    Ok(bytes.matches(&fs::read(path)?))
}

fn generate(
    module: impl AsRef<[u8]>,
    files: Option<FileRuntime>,
    artifact: BackendArtifact<'_>,
    directory: &Path,
    archives: &[PathBuf],
) -> Outcome<PathBuf> {
    let host = Host::required()?;
    let ir = directory.join("program.ll");
    let binary = directory.join("program");
    fs::write(&ir, module).map_err(output_failure)?;
    let mut command = clang_command();
    command
        .args(["-x", "ir", "-O2", "-Wno-override-module"])
        .arg(&ir)
        .arg("-o")
        .arg(&binary);
    match artifact {
        BackendArtifact::Executable => {}
        BackendArtifact::TestExecutable { imports } => {
            for symbol in imports {
                command
                    .args(["-Xlinker", "-u", "-Xlinker"])
                    .arg(format!("{}{symbol}", host.symbol_prefix()));
            }
            if host.is_linux() {
                command.arg("-ldl");
            }
        }
        BackendArtifact::Object { pic } => {
            command.arg("-c");
            if pic {
                command.arg("-fPIC");
            }
        }
        BackendArtifact::Dylib { filename, exports } => {
            host.shared_library(&mut command, filename, exports);
        }
    }
    if let Some(files) = files {
        let runtime = directory.join("file_runtime.c");
        fs::write(&runtime, FILE_RUNTIME_SOURCE).map_err(output_failure)?;
        command.args(["-x", "c"]).arg(runtime);
        files.configure(&mut command);
    }
    if !archives.is_empty() {
        command
            .args(["-x", "none"])
            .args(archives)
            .args(host.archive_runtime_libraries());
    }
    run_backend(&mut command)?;
    Ok(binary)
}

fn run_backend(command: &mut Command) -> Outcome<()> {
    let compilation = command
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if compilation.status.success() {
        Ok(())
    } else {
        Err(failure(
            "backend_failed",
            None,
            String::from_utf8_lossy(&compilation.stderr),
        ))
    }
}

fn run(
    binary: &Path,
    inputs: &[Input],
    argv: Option<&[String]>,
    directory: &Path,
    stdin: Option<&FileContents>,
    limits: [Option<usize>; 2],
) -> io::Result<(Execution, [Vec<u8>; 2])> {
    let args = if let Some(argv) = argv {
        argv.to_vec()
    } else {
        inputs
            .iter()
            .map(Input::cli_argument)
            .collect::<Option<Vec<_>>>()
            .ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidInput, "expected command-line inputs")
            })?
    };
    let input = stdin
        .map(|contents| {
            use io::{Seek, Write};
            let mut fixture = tempfile::tempfile_in(directory)?;
            fixture.write_all(&contents.bytes())?;
            fixture.rewind()?;
            io::Result::Ok(fixture)
        })
        .transpose()?;
    execute_captured(binary, args, directory, input, limits)
}

#[derive(Clone, Copy, Serialize)]
pub(crate) struct ReuseCounts {
    reused_function_checks: usize,
    reused_executable_checks: usize,
}

#[derive(Serialize)]
pub struct Verification<'a> {
    revision: u32,
    execution: Option<Execution>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    runs: Vec<Run<'a>>,
    checks: Vec<Acceptance<'a>>,
    manual: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    structural: Vec<Id>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_file_effects: Vec<PendingFileEffects>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub(crate) pending_delegations: Vec<PendingDelegation>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    function_checks: Vec<returns::Check>,
    #[serde(skip)]
    retargeted_checks: Vec<returns::Check>,
    #[serde(skip)]
    reuse_counts: ReuseCounts,
    #[serde(skip)]
    executable_observations: Option<executable::Evidence>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    literal_repairs: Vec<literal_repair::Suggestion>,
}

impl Verification<'_> {
    pub(crate) fn retargeted_check_count(&self) -> usize {
        self.retargeted_checks.len()
    }

    pub(crate) fn reuse_counts(&self) -> ReuseCounts {
        self.reuse_counts
    }

    pub(crate) fn add_reuse_counts(&self, response: &mut serde_json::Value) {
        let serde_json::Value::Object(counts) = serde_json::json!(self.reuse_counts) else {
            unreachable!("reuse counts serialize as an object");
        };
        response
            .as_object_mut()
            .expect("verification response is an object")
            .extend(counts);
    }

    pub(crate) fn into_observations(self) -> Observations {
        Observations {
            functions: self.function_checks,
            executable: self.executable_observations,
        }
    }

    pub(crate) fn function_observations(&self) -> Vec<FunctionCheck> {
        self.function_checks.clone()
    }

    pub(crate) fn function_checks(&self) -> &[FunctionCheck] {
        &self.function_checks
    }

    fn exited_normally(&self) -> bool {
        self.function_checks
            .iter()
            .all(|check| matches!(check.result.execution, Execution::Exited { .. }))
            && self
                .runs
                .iter()
                .all(|run| matches!(run.execution, Execution::Exited { .. }))
            && self
                .execution
                .is_none_or(|e| matches!(e, Execution::Exited { .. }))
    }

    pub(crate) fn summary(&self, has_proofs: bool) -> serde_json::Value {
        let total = self.checks.len() + self.function_checks.len();
        let diagnostics = self
            .passed_requirements_with_proofs(has_proofs)
            .err()
            .unwrap_or_default();
        let mut summary = serde_json::json!({
            "revision":self.revision, "native_checks":total,
            "failed":if total == 0 { 0 } else { diagnostics.len() },
            "structural_checks":self.structural.len(),
            "manual_checks":self.manual.len(),
            "diagnostics":diagnostics.into_iter().take(4).collect::<Vec<_>>(),
        });
        if !self.pending_file_effects.is_empty() {
            summary["pending_file_effect_count"] =
                serde_json::json!(self.pending_file_effects.len());
            summary["pending_file_effects"] =
                serde_json::json!(self.pending_file_effects.iter().take(4).collect::<Vec<_>>());
        }
        if !self.pending_delegations.is_empty() {
            summary["pending_delegation_count"] = serde_json::json!(self.pending_delegations.len());
            summary["pending_delegations"] =
                serde_json::json!(self.pending_delegations.iter().take(4).collect::<Vec<_>>());
        }
        summary
    }

    pub fn has_unique_literal_repair(&self) -> bool {
        !self.literal_repairs.is_empty() && literal_repair::select(self).is_ok()
    }

    pub(crate) fn require_resolved(&self, applies: impl Fn(Id) -> bool) -> Outcome<()> {
        require_resolved(self.pending_condition(applies))
    }

    fn pending_condition(&self, applies: impl Fn(Id) -> bool) -> Option<(Id, PendingCondition)> {
        self.pending_file_effects
            .iter()
            .find(|item| applies(item.requirement))
            .map(|item| {
                (
                    item.requirement,
                    PendingCondition::FileEffect {
                        target: item.target,
                        witness: item.witness,
                        effect: item.effect,
                    },
                )
            })
            .or_else(|| {
                self.pending_delegations
                    .iter()
                    .find(|item| applies(item.requirement))
                    .map(|item| {
                        (
                            item.requirement,
                            PendingCondition::Delegation {
                                wrapper: item.wrapper,
                                hole: item.hole,
                            },
                        )
                    })
            })
    }

    fn for_delivery(&mut self, graph: &Graph) -> Outcome<VerifiedRequirements> {
        let pending_retained = self.pending_condition(|id| {
            matches!(
                graph.nodes.get(&id),
                Some(Node::Requirement { retained: true, .. })
            )
        });
        Ok(VerifiedRequirements {
            native: self.passed_requirements()?,
            structural: std::mem::take(&mut self.structural),
            pending_retained,
        })
    }

    pub fn passed_requirements(&self) -> Outcome<Vec<Id>> {
        self.passed_requirements_with_proofs(false)
    }

    pub(crate) fn passed_requirements_with_proofs(&self, has_proofs: bool) -> Outcome<Vec<Id>> {
        if self.checks.is_empty() && self.function_checks.is_empty() && !has_proofs {
            return Err(failure(
                "no_executable_requirements",
                None,
                "add a requirement with an expected exit code or function result",
            ));
        }
        let mut diagnostics: Vec<_> = self
            .checks
            .iter()
            .filter(|check| !check.passed)
            .map(|check| {
                let mut diagnostic = Diagnostic::new(
                    "acceptance_failed",
                    check.requirement,
                    "the native run did not satisfy this requirement",
                );
                let actual = match check.run {
                    Some(index) => self.runs[index].execution,
                    None => self
                        .execution
                        .expect("a check without a run index uses the shared execution"),
                };
                diagnostic.acceptance = Some(AcceptanceFailure {
                    expected_exit_code: check.expected,
                    actual,
                    failed_files: check
                        .files
                        .iter()
                        .filter(|file| !file.passed)
                        .map(|file| file.name.to_owned())
                        .collect(),
                    failed_streams: check.failed_streams(),
                });
                diagnostic
            })
            .collect();
        diagnostics.extend(
            self.function_checks
                .iter()
                .chain(&self.retargeted_checks)
                .filter_map(FunctionCheck::diagnostic),
        );
        if diagnostics.is_empty() {
            let mut ids: Vec<_> = self
                .checks
                .iter()
                .map(|check| check.requirement)
                .chain(self.function_checks.iter().map(|check| check.requirement))
                .collect();
            ids.sort_unstable();
            Ok(ids)
        } else {
            Err(diagnostics)
        }
    }
}

#[derive(Serialize)]
struct Run<'a> {
    inputs: &'a [Input],
    #[serde(skip_serializing_if = "Option::is_none")]
    argv: Option<Arc<[String]>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    stdin_bytes: Option<usize>,
    execution: Execution,
}

#[derive(Serialize)]
struct Acceptance<'a> {
    requirement: Id,
    expected: u8,
    passed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    run: Option<usize>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    files: Vec<VerifiedFile<'a>>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    streams: Vec<VerifiedStream>,
}

impl Acceptance<'_> {
    fn failed_streams(&self) -> Vec<crate::model::StandardStream> {
        self.streams
            .iter()
            .filter(|check| !check.passed)
            .map(|check| check.stream)
            .collect()
    }
}

#[derive(Serialize)]
struct VerifiedStream {
    stream: crate::model::StandardStream,
    passed: bool,
}

#[derive(Serialize)]
struct VerifiedFile<'a> {
    name: &'a str,
    passed: bool,
}

#[cfg(test)]
mod runtime_reservation_tests {
    use super::*;

    #[test]
    fn executable_reservations_cover_each_file_runtime_configuration() {
        let host = Host::required().expect("native tests require a supported host");
        let work = tempfile::tempdir().unwrap();
        let runtime = work.path().join("file_runtime.c");
        let object = work.path().join("file_runtime.o");
        fs::write(&runtime, FILE_RUNTIME_SOURCE).unwrap();

        // Exercise directory reads and checked-input diagnostics in isolation and together.
        for mask in (0..32).chain([32, 63, 64, 127]) {
            let configuration = FileRuntime {
                report_broken_pipe: mask & 1 != 0,
                line_index: mask & 2 != 0,
                parallel: mask & 4 != 0,
                check_output_paths: mask & 8 != 0,
                report_file_limit: mask & 16 != 0,
                directory_input: mask & 32 != 0,
                checked_input_diagnostics: mask & 64 != 0,
            };
            let mut command = clang_command();
            command
                .args(["-c", "-O2"])
                .arg(&runtime)
                .arg("-o")
                .arg(&object);
            configuration.configure(&mut command);
            run_backend(&mut command).unwrap();

            let symbols = host.archive_nm().arg(&object).output().unwrap();
            assert!(symbols.status.success(), "{symbols:?}");
            let actual = String::from_utf8(symbols.stdout).unwrap();
            let runtime_exports: Vec<_> = actual
                .lines()
                .filter_map(|symbol| symbol.strip_prefix(host.symbol_prefix()))
                .filter(|symbol| symbol.starts_with("mizume_"))
                .collect();
            assert!(runtime_exports.contains(&"mizume_bytes_new"));
            for (name, enabled) in [
                (
                    "mizume_report_broken_pipe",
                    configuration.report_broken_pipe,
                ),
                ("mizume_report_file_limit", configuration.report_file_limit),
                ("mizume_line_index_seal", configuration.line_index),
                ("mizume_bytes_relative", configuration.directory_input),
                ("mizume_fold_linear", configuration.parallel),
                (
                    "mizume_bytes_save_checked",
                    configuration.check_output_paths,
                ),
            ] {
                assert_eq!(runtime_exports.contains(&name), enabled, "{name} in {mask}");
            }
            let reserved = executable_reserved_symbols(Some(configuration), false);
            for symbol in runtime_exports {
                assert!(
                    reserved.contains(&symbol),
                    "unreserved runtime definition {symbol} in configuration {mask}"
                );
            }
        }
    }
}
