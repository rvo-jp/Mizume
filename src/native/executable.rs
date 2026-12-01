//! Native executable checks and reusable observations within one Kernel session.
use super::{
    Acceptance, CheckRun, FileRuntime, FoldOptions, FoldPlan, Run, StagedBinary,
    VerifiedExecutable, VerifiedFile, VerifiedStream, crc32, file_matches, host::Host, run,
};
use crate::{
    check::Buildable,
    diagnostic::{CandidateExecution, Execution},
    kernel::{Outcome, failure},
    lower,
    model::{FileCheck, FileContents, Graph, Id, Input, Node, StandardStream, StreamCheck},
};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::Path,
    sync::Arc,
};

#[derive(Eq, PartialEq)]
pub(super) struct Code {
    pub(super) llvm: String,
    pub(super) file_runtime: Option<FileRuntime>,
    pub(super) compares_views: bool,
    pub(super) imports: BTreeSet<Id>,
    pub(super) crc32: Option<crc32::Plan>,
    pub(super) zip_line_archive: Option<(Id, String)>,
    archive_pins: Vec<Option<String>>,
}

impl Code {
    pub(super) fn new(program: &Buildable<'_>, folds: Option<&FoldPlan>) -> Outcome<Self> {
        let crc32 = crc32::Plan::select(program)?;
        let target = Host::current();
        let archive_pins = program
            .imports()
            .iter()
            .map(|&id| {
                target
                    .and_then(|target| program.graph().native_archive(id)?.digest(target))
                    .map(str::to_owned)
            })
            .collect();
        let mut zip_line_archive: Option<(Id, String)> = None;
        for (id, node) in program.nodes() {
            for input in node.zip_line_inputs() {
                let digest = target
                    .and_then(|target| {
                        program
                            .graph()
                            .archive_dependency(input.archive)?
                            .digest(target)
                    })
                    .ok_or_else(|| {
                        failure(
                            "native_archive_target_unavailable",
                            *id,
                            "provide a pinned ZIP decoder archive for the current target",
                        )
                    })?;
                if zip_line_archive
                    .as_ref()
                    .is_some_and(|(_, prior)| prior != digest)
                {
                    return Err(failure(
                        "conflicting_zip_line_archives",
                        *id,
                        "use one pinned ZIP decoder implementation per executable",
                    ));
                }
                if zip_line_archive.is_none() {
                    zip_line_archive = Some((*id, digest.to_owned()));
                }
            }
        }
        if let Some((id, digest)) = zip_line_archive.as_ref()
            && std::env::var("MIZUME_APPROVED_ZIP_LINE_ARCHIVE")
                .ok()
                .as_deref()
                != Some(digest)
        {
            return Err(failure(
                "zip_line_decoder_unapproved",
                *id,
                "the host must approve the pinned ZIP decoder for the line-input ABI",
            ));
        }
        if let Some((id, _)) = zip_line_archive.as_ref()
            && program
                .imports()
                .iter()
                .flat_map(|import| program.graph().nodes[import].native_symbols())
                .any(|symbol| super::ZIP_LINE_SYMBOLS.contains(&symbol))
        {
            return Err(failure(
                "native_runtime_symbol_conflict",
                *id,
                "the ZIP decoder ABI is reserved by the paired line input",
            ));
        }
        let parallel = folds.is_some_and(FoldPlan::uses_parallel);
        let report_broken_pipe = program.reports_broken_pipe();
        let line_index = program
            .nodes()
            .any(|(_, node)| matches!(node, Node::WithLineIndex { .. }));
        let file_runtime = (parallel
            || report_broken_pipe
            || program.graph().command_line().is_some()
            || program.nodes().any(|(_, node)| {
                matches!(
                    node,
                    Node::ByteBuffer { .. }
                        | Node::WithFileInput { .. }
                        | Node::FoldFile { .. }
                        | Node::FoldLinePair { .. }
                )
            }))
        .then_some(FileRuntime {
            parallel,
            line_index,
            report_broken_pipe,
        });
        let (llvm, compares_views) = lower::llvm(program, folds, crc32.as_ref());
        Ok(Self {
            llvm,
            compares_views,
            imports: program.imports().clone(),
            crc32,
            zip_line_archive,
            archive_pins,
            file_runtime,
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct Criterion<'a> {
    pub(crate) id: Id,
    pub(crate) inputs: &'a [Input],
    pub(crate) argv: Option<&'a [String]>,
    pub(crate) expected: u8,
    files: Option<&'a FileCheck>,
    streams: Option<&'a StreamCheck>,
}

impl<'a> Criterion<'a> {
    pub(crate) fn from_requirement(id: Id, node: &'a Node) -> Option<Self> {
        let Node::Requirement {
            inputs,
            exit_code: Some(expected),
            files,
            streams,
            argv,
            ..
        } = node
        else {
            return None;
        };
        Some(Self {
            id,
            inputs,
            argv: argv.as_deref(),
            expected: *expected,
            files: files.as_deref(),
            streams: streams.as_deref(),
        })
    }
}

pub(super) struct Evidence {
    code: Code,
    passed: BTreeMap<Id, Execution>,
    pub(super) folds: Option<Arc<FoldPlan>>,
}

impl Evidence {
    pub(super) fn crc32(&self) -> Option<&crc32::Plan> {
        self.code.crc32.as_ref()
    }

    pub(super) fn zip_line_archive(&self) -> Option<&str> {
        self.code
            .zip_line_archive
            .as_ref()
            .map(|(_, digest)| digest.as_str())
    }
}

pub(super) struct Report<'a> {
    pub(super) execution: Option<Execution>,
    pub(super) runs: Vec<Run<'a>>,
    pub(super) checks: Vec<Acceptance<'a>>,
    pub(super) evidence: Evidence,
    pub(super) reused: usize,
    pub(super) release: Option<(StagedBinary, String)>,
}

pub(super) enum Reuse<'a> {
    Session(&'a Graph, &'a Evidence),
    Publication(&'a VerifiedExecutable),
}

pub(super) fn verify<'a>(
    program: &Buildable<'a>,
    directory: Option<&Path>,
    criteria: Vec<Criterion<'a>>,
    reuse: Option<Reuse<'_>>,
    mode: CheckRun,
    fold_options: FoldOptions,
) -> Outcome<Report<'a>> {
    let folds = match &reuse {
        Some(Reuse::Publication(verified)) => verified.evidence.folds.clone(),
        _ if fold_options.lookup_budget.is_some() || fold_options.max_lanes.is_some() => {
            Some(Arc::new(FoldPlan::derive(program, fold_options)))
        }
        _ => None,
    };
    let code = Code::new(program, folds.as_deref())?;
    let (previous, publication) = match reuse {
        Some(Reuse::Session(graph, evidence))
            if code.imports.is_empty()
                && code.crc32.is_none()
                && code.zip_line_archive.is_none()
                && evidence.code == code =>
        {
            (Some((graph, evidence)), None)
        }
        Some(Reuse::Publication(verified)) if verified.evidence.code == code => {
            (None, Some(verified))
        }
        Some(Reuse::Publication(_)) => {
            return Err(failure(
                "release_artifact_mismatch",
                None,
                "the staged executable must match the reviewed candidate and native dependencies",
            ));
        }
        _ => (None, None),
    };
    let legacy = program.entry_types().is_empty()
        && criteria.iter().all(|criterion| {
            criterion.files.is_none() && criterion.streams.is_none() && criterion.argv.is_none()
        });
    let mut by_fixture = BTreeMap::new();
    let mut groups = Vec::<Vec<Criterion<'_>>>::new();
    for criterion @ Criterion {
        inputs,
        argv,
        files,
        streams,
        ..
    } in criteria
    {
        let initial: Vec<_> = files
            .into_iter()
            .flat_map(|files| &files.setup)
            .map(|(name, value)| (name, value.key()))
            .collect();
        let stdin = streams
            .and_then(|streams| streams.stdin.as_ref())
            .map(FileContents::key);
        let index = *by_fixture
            .entry((inputs, argv, initial, stdin))
            .or_insert_with(|| {
                groups.push(Vec::new());
                groups.len() - 1
            });
        groups[index].push(criterion);
    }
    let mut runs = Vec::new();
    let mut checks = Vec::new();
    let mut passed_evidence = BTreeMap::new();
    let mut binary = None;
    let mut release_sha256 = None;
    let mut reused = 0;
    for (index, group) in groups.into_iter().enumerate() {
        let Criterion {
            id: first,
            inputs,
            argv,
            files: first_files,
            streams: first_streams,
            ..
        } = group[0];
        let stdin = first_streams.and_then(|streams| streams.stdin.as_ref());
        let cached = if let Some(verified) = publication {
            let matches_current = |criterion: &Criterion<'_>| {
                program
                    .graph()
                    .nodes
                    .get(&criterion.id)
                    .and_then(|node| Criterion::from_requirement(criterion.id, node))
                    == Some(*criterion)
            };
            let passed = &verified.evidence.passed;
            passed.get(&first).copied().filter(|execution| {
                group.iter().all(|criterion| {
                    matches_current(criterion) && passed.get(&criterion.id) == Some(execution)
                })
            })
        } else {
            previous.and_then(|(graph, evidence)| {
                let execution = *evidence.passed.get(&first)?;
                group
                    .iter()
                    .all(|criterion| {
                        graph.nodes.get(&criterion.id) == program.graph().nodes.get(&criterion.id)
                            && evidence.passed.get(&criterion.id) == Some(&execution)
                    })
                    .then_some(execution)
            })
        };
        let (execution, observation) = if let Some(cached) = cached {
            reused += group.len();
            (cached, None)
        } else {
            let staged = if let Some(verified) = publication {
                &verified.binary
            } else {
                if binary.is_none() {
                    let staged = StagedBinary::from_code(&code, program.graph(), directory)?;
                    if directory.is_some() {
                        release_sha256 = Some(super::file_digest(&staged.binary)?);
                    }
                    binary = Some(staged);
                }
                binary.as_ref().expect("native binary is staged")
            };
            let failed = |error: io::Error| failure("run_failed", first, error.to_string());
            let work = tempfile::tempdir_in(staged.directory.path()).map_err(failed)?;
            for (name, contents) in first_files.into_iter().flat_map(|files| &files.setup) {
                fs::write(work.path().join(name), contents.bytes()).map_err(failed)?;
            }
            let limits = StandardStream::ALL.map(|stream| {
                group
                    .iter()
                    .filter_map(|criterion| criterion.streams?.expected(stream))
                    .map(|expected| expected.len())
                    .max()
            });
            let (execution, captured) =
                run(&staged.binary, inputs, argv, work.path(), stdin, limits).map_err(failed)?;
            if mode == CheckRun::Candidate && !matches!(execution, Execution::Exited { .. }) {
                return Err(super::incomplete_candidate(
                    first,
                    "candidate did not finish a native run",
                    CandidateExecution::Executable {
                        requirement: first,
                        execution,
                    },
                ));
            }
            (execution, Some((work, captured)))
        };
        runs.push(Run {
            inputs,
            argv,
            stdin_bytes: stdin.map(FileContents::len),
            execution,
        });
        for Criterion {
            id: requirement,
            expected,
            files,
            streams,
            ..
        } in group
        {
            let mut results = Vec::new();
            for (name, contents) in files.into_iter().flat_map(|files| &files.expect) {
                let matched = match &observation {
                    Some((work, _)) => file_matches(&work.path().join(name), contents.as_ref())
                        .map_err(|error| failure("run_failed", requirement, error.to_string()))?,
                    None => true,
                };
                results.push(VerifiedFile {
                    name,
                    passed: matched,
                });
            }
            let streams: Vec<_> = streams
                .into_iter()
                .flat_map(StreamCheck::channels)
                .map(|(stream, expected)| VerifiedStream {
                    stream,
                    passed: observation
                        .as_ref()
                        .is_none_or(|(_, captured)| expected.matches(&captured[stream.index()])),
                })
                .collect();
            let passed = matches!(execution, Execution::Exited { code } if code == i32::from(expected))
                && results.iter().all(|file| file.passed)
                && streams.iter().all(|stream| stream.passed);
            if passed {
                passed_evidence.insert(requirement, execution);
            }
            checks.push(Acceptance {
                requirement,
                expected,
                passed,
                run: (!legacy).then_some(index),
                files: results,
                streams,
            });
        }
    }
    checks.sort_by_key(|check| check.requirement);
    let execution = if legacy
        && let [only] = runs.as_slice()
        && only.inputs.is_empty()
    {
        let execution = only.execution;
        runs.clear();
        Some(execution)
    } else {
        None
    };
    Ok(Report {
        execution,
        runs,
        checks,
        reused,
        release: binary.zip(release_sha256),
        evidence: Evidence {
            code,
            passed: passed_evidence,
            folds,
        },
    })
}
