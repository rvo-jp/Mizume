//! Native executable checks and reusable observations within one Kernel session.
use super::{
    Acceptance, FileRuntime, FoldOptions, FoldPlan, Run, StagedBinary, VerifiedExecutable,
    VerifiedFile, VerifiedStream, crc32, file_matches, host::Host, run,
};
use crate::{
    check::Buildable,
    diagnostic::{CandidateExecution, Execution},
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{
        EntryInterface, FileCheck, FileContents, Graph, Id, Input, Node, StandardStream,
        StreamCheck,
    },
    native::lower,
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
    pub(super) crc32_builtin: Option<crc32::BuiltinPlan>,
    pub(super) loads_arm_hwcap: bool,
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
        let parallel = folds.is_some_and(FoldPlan::uses_parallel);
        let effects = EffectIndex::of(program.graph(), false);
        let (report_broken_pipe, report_file_limit) = program.output_signals(&effects);
        let line_index = program
            .nodes()
            .any(|(_, node)| matches!(node, Node::WithLineIndex { .. }));
        let check_output_paths = effects.checked_save(program.entry()).is_some();
        let directory_input = program
            .nodes()
            .any(|(_, node)| matches!(node, Node::WithDirectoryInput { .. }));
        let checked_input_diagnostics = program.nodes().any(|(_, node)| {
            matches!(
                node,
                Node::ByteBuffer {
                    expected_contents: Some(_),
                    ..
                }
            )
        });
        let file_runtime = (parallel
            || directory_input
            || report_broken_pipe
            || report_file_limit
            || program.graph().command_line().is_some()
            || program.nodes().any(|(_, node)| {
                lower::uses_byte_storage(program.graph(), node)
                    || lower::uses_artifact_storage(program.graph(), node)
                    || matches!(
                        node,
                        Node::WithFileInput { .. }
                            | Node::FoldFile { .. }
                            | Node::FoldLinePair { .. }
                    )
            }))
        .then_some(FileRuntime {
            parallel,
            line_index,
            report_broken_pipe,
            report_file_limit,
            check_output_paths,
            directory_input,
            checked_input_diagnostics,
        });
        let builtin_kind = match (target, crc32.is_none()) {
            (Some(Host::MacArm64), true) => Some(crc32::Builtin::Aarch64Ieee),
            (Some(Host::LinuxAarch64Gnu), true) => Some(crc32::Builtin::Aarch64Dispatch),
            (Some(Host::MacX86_64 | Host::LinuxX86_64Gnu), true) => {
                Some(crc32::Builtin::SlicingBy8)
            }
            _ => None,
        };
        let crc32_builtin = builtin_kind.and_then(|implementation| {
            let folds = crc32::canonical_folds(program);
            (!folds.is_empty()).then_some(crc32::BuiltinPlan {
                implementation,
                folds,
            })
        });
        let sha256 = match target {
            Some(Host::MacArm64) => {
                super::sha256::Plan::select(program.graph(), program.nodes(), false)
            }
            Some(Host::LinuxAarch64Gnu) => {
                super::sha256::Plan::select(program.graph(), program.nodes(), true)
            }
            _ => None,
        };
        let loads_arm_hwcap = sha256.as_ref().is_some_and(|plan| plan.linux_dispatch)
            || crc32_builtin
                .as_ref()
                .is_some_and(|plan| plan.implementation == crc32::Builtin::Aarch64Dispatch);
        let (llvm, compares_views) = lower::llvm(
            program,
            folds,
            crc32.as_ref(),
            crc32_builtin.as_ref(),
            sha256.as_ref(),
            loads_arm_hwcap,
        );
        Ok(Self {
            llvm,
            compares_views,
            imports: program.imports().clone(),
            crc32,
            crc32_builtin,
            loads_arm_hwcap,
            archive_pins,
            file_runtime,
        })
    }
}

#[derive(Clone, PartialEq, Eq)]
pub(crate) struct Criterion<'a> {
    pub(crate) id: Id,
    pub(crate) inputs: &'a [Input],
    pub(crate) argv: Option<Arc<[String]>>,
    pub(crate) expected: u8,
    files: Option<&'a FileCheck>,
    streams: Option<&'a StreamCheck>,
}

impl<'a> Criterion<'a> {
    pub(crate) fn from_requirement(
        interface: Option<EntryInterface<'_>>,
        id: Id,
        node: &'a Node,
    ) -> Result<Option<Self>, &'static str> {
        let Node::Requirement {
            inputs,
            exit_code: Some(expected),
            files,
            streams,
            argv,
            arguments,
            ..
        } = node
        else {
            return Ok(None);
        };
        let argv = match arguments {
            Some(arguments) => Some(
                interface
                    .ok_or("select an executable entry for bound arguments")?
                    .bound_argv(arguments)?
                    .into_iter()
                    .map(str::to_owned)
                    .collect(),
            ),
            None => argv.clone(),
        };
        Ok(Some(Self {
            id,
            inputs,
            argv,
            expected: *expected,
            files: files.as_deref(),
            streams: streams.as_deref(),
        }))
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

    pub(super) fn crc32_builtin(&self) -> Option<&crc32::BuiltinPlan> {
        self.code.crc32_builtin.as_ref()
    }
}

pub(super) struct SessionEvidence {
    graph: Arc<Graph>,
    observed: Evidence,
}

impl SessionEvidence {
    pub(super) fn new(graph: Arc<Graph>, observed: Evidence) -> Self {
        Self { graph, observed }
    }
}

pub(super) struct StagedObservation {
    pub(super) binary: StagedBinary,
    pub(super) sha256: String,
    pub(super) evidence: Evidence,
    max_fold_buffer_bytes: Option<u32>,
}

pub(super) enum Observation {
    Temporary(Evidence),
    Staged(StagedObservation),
}

pub(super) struct Report<'a> {
    pub(super) execution: Option<Execution>,
    pub(super) runs: Vec<Run<'a>>,
    pub(super) checks: Vec<Acceptance<'a>>,
    pub(super) observation: Observation,
    pub(super) reused: usize,
}

#[derive(Clone, Copy)]
pub(super) struct ReleaseTarget<'a> {
    pub(super) directory: &'a Path,
    pub(super) max_fold_buffer_bytes: Option<u32>,
    pub(super) fold_options: FoldOptions,
}

#[derive(Clone, Copy)]
pub(super) enum VerificationTarget<'a> {
    Temporary,
    Session(&'a SessionEvidence),
    Trial,
    Release(ReleaseTarget<'a>),
    Verified(&'a VerifiedExecutable),
}

pub(super) fn verify<'a>(
    program: Buildable<'a>,
    criteria: Vec<Criterion<'a>>,
    target: VerificationTarget<'_>,
) -> Outcome<Report<'a>> {
    let (directory, program, folds) = match target {
        VerificationTarget::Verified(verified) => (
            None,
            program.with_fold_buffer_cap(verified.0.max_fold_buffer_bytes),
            verified.0.evidence.folds.clone(),
        ),
        VerificationTarget::Release(release) => {
            let program = program.with_fold_buffer_cap(release.max_fold_buffer_bytes);
            let options = release.fold_options;
            let folds = (options.lookup_budget.is_some() || options.max_lanes.is_some())
                .then(|| Arc::new(FoldPlan::derive(&program, options)));
            (Some(release.directory), program, folds)
        }
        VerificationTarget::Temporary
        | VerificationTarget::Session(..)
        | VerificationTarget::Trial => (None, program, None),
    };
    let code = Code::new(&program, folds.as_deref())?;
    let interface = program.graph().entry_interface();
    let (previous, publication) = match target {
        VerificationTarget::Session(session)
            if code.imports.is_empty() && code.crc32.is_none() && session.observed.code == code =>
        {
            (Some(session), None)
        }
        VerificationTarget::Verified(verified) if verified.0.evidence.code == code => {
            (None, Some(verified))
        }
        VerificationTarget::Verified(_) => {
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
    for criterion in criteria {
        let initial: Vec<_> = criterion
            .files
            .into_iter()
            .flat_map(|files| &files.setup)
            .map(|(name, value)| (name, value.key()))
            .collect();
        let stdin = criterion
            .streams
            .and_then(|streams| streams.stdin.as_ref())
            .map(FileContents::key);
        let index = *by_fixture
            .entry((criterion.inputs, criterion.argv.clone(), initial, stdin))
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
    let mut reused = 0;
    for (index, group) in groups.into_iter().enumerate() {
        let Criterion {
            id: first,
            inputs,
            argv,
            files: first_files,
            streams: first_streams,
            ..
        } = group[0].clone();
        let stdin = first_streams.and_then(|streams| streams.stdin.as_ref());
        let cached = if let Some(verified) = publication {
            let matches_current = |criterion: &Criterion<'_>| {
                program
                    .graph()
                    .nodes
                    .get(&criterion.id)
                    .is_some_and(|node| {
                        Criterion::from_requirement(interface, criterion.id, node)
                            .is_ok_and(|current| current.as_ref() == Some(criterion))
                    })
            };
            let passed = &verified.0.evidence.passed;
            passed.get(&first).copied().filter(|execution| {
                group.iter().all(|criterion| {
                    matches_current(criterion) && passed.get(&criterion.id) == Some(execution)
                })
            })
        } else {
            previous.and_then(|session| {
                let execution = *session.observed.passed.get(&first)?;
                group
                    .iter()
                    .all(|criterion| {
                        session.graph.nodes.get(&criterion.id)
                            == program.graph().nodes.get(&criterion.id)
                            && session.observed.passed.get(&criterion.id) == Some(&execution)
                    })
                    .then_some(execution)
            })
        };
        let (execution, observation) = if let Some(cached) = cached {
            reused += group.len();
            (cached, None)
        } else {
            let staged = if let Some(verified) = publication {
                &verified.0.binary
            } else {
                if binary.is_none() {
                    let staged = StagedBinary::from_code(&code, program.graph(), directory)?;
                    let digest = directory
                        .map(|_| super::file_digest(&staged.binary))
                        .transpose()?;
                    binary = Some((staged, digest));
                }
                &binary.as_ref().expect("native binary is staged").0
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
                    .map(|expected| expected.capture_limit())
                    .max()
            });
            let (execution, captured) = run(
                &staged.binary,
                inputs,
                argv.as_deref(),
                work.path(),
                stdin,
                limits,
            )
            .map_err(failed)?;
            if matches!(target, VerificationTarget::Trial)
                && !matches!(execution, Execution::Exited { .. })
            {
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
    let evidence = Evidence {
        code,
        passed: passed_evidence,
        folds,
    };
    let observation = match binary {
        Some((binary, Some(sha256))) => Observation::Staged(StagedObservation {
            binary,
            sha256,
            evidence,
            max_fold_buffer_bytes: program.fold_buffer_cap(),
        }),
        _ => Observation::Temporary(evidence),
    };
    Ok(Report {
        execution,
        runs,
        checks,
        observation,
        reused,
    })
}
