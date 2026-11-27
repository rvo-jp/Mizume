//! Native executable checks and reusable observations within one Kernel session.
use super::{
    Acceptance, CheckRun, Run, StagedBinary, VerifiedExecutable, VerifiedFile, file_matches,
    fold_lookup, host::Host, run,
};
use crate::{
    check::Buildable,
    diagnostic::Execution,
    kernel::{Outcome, failure},
    lower,
    model::{FileCheck, Graph, Id, Input, Node},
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
    pub(super) file_runtime: bool,
    pub(super) imports: BTreeSet<Id>,
    archive_pins: Vec<Option<String>>,
}

impl Code {
    pub(super) fn new(program: &Buildable<'_>, lookups: Option<&fold_lookup::Plan>) -> Self {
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
        Self {
            llvm: lower::llvm(program, lookups),
            imports: program.imports().clone(),
            archive_pins,
            file_runtime: program
                .nodes()
                .any(|(_, node)| matches!(node, Node::ByteBuffer { .. } | Node::FoldFile { .. })),
        }
    }
}

pub(crate) type Criterion<'a> = (Id, &'a [Input], u8, Option<&'a FileCheck>);

pub(super) struct Evidence {
    code: Code,
    passed: BTreeMap<Id, Execution>,
    pub(super) lookups: Option<Arc<fold_lookup::Plan>>,
}

pub(super) struct Report<'a> {
    pub(super) execution: Option<Execution>,
    pub(super) runs: Vec<Run<'a>>,
    pub(super) checks: Vec<Acceptance<'a>>,
    pub(super) evidence: Evidence,
    pub(super) reused: usize,
    pub(super) binary: Option<StagedBinary>,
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
    lookup_budget: Option<u32>,
) -> Outcome<Report<'a>> {
    let lookups = match &reuse {
        Some(Reuse::Publication(verified)) => verified.evidence.lookups.clone(),
        _ => lookup_budget.map(|budget| Arc::new(fold_lookup::Plan::derive(program, budget))),
    };
    let code = Code::new(program, lookups.as_deref());
    let (previous, publication) = match reuse {
        Some(Reuse::Session(graph, evidence))
            if code.imports.is_empty() && evidence.code == code =>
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
    let legacy =
        program.entry_types().is_empty() && criteria.iter().all(|(_, _, _, files)| files.is_none());
    let mut by_fixture = BTreeMap::new();
    let mut groups = Vec::<Vec<Criterion<'_>>>::new();
    for criterion @ (_, inputs, _, files) in criteria {
        let initial: Vec<_> = files
            .into_iter()
            .flat_map(|files| &files.setup)
            .map(|(name, value)| (name, value.key()))
            .collect();
        let index = *by_fixture.entry((inputs, initial)).or_insert_with(|| {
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
        let (first, inputs, _, first_files) = group[0];
        let cached = if let Some(verified) = publication {
            let matches_current = |&(id, inputs, expected, files): &Criterion<'_>| {
                matches!(program.graph().nodes.get(&id), Some(Node::Requirement {
                    inputs: current_inputs, exit_code: Some(code), files: current_files, ..
                }) if current_inputs == inputs && *code == expected && current_files.as_ref() == files)
            };
            let passed = &verified.evidence.passed;
            passed.get(&first).copied().filter(|execution| {
                group.iter().all(|criterion| {
                    matches_current(criterion) && passed.get(&criterion.0) == Some(execution)
                })
            })
        } else {
            previous.and_then(|(graph, evidence)| {
                let execution = *evidence.passed.get(&first)?;
                group
                    .iter()
                    .all(|(requirement, _, _, _)| {
                        graph.nodes.get(requirement) == program.graph().nodes.get(requirement)
                            && evidence.passed.get(requirement) == Some(&execution)
                    })
                    .then_some(execution)
            })
        };
        let workspace;
        let execution = if let Some(cached) = cached {
            workspace = None;
            reused += group.len();
            cached
        } else {
            let staged = if let Some(verified) = publication {
                &verified.binary
            } else {
                if binary.is_none() {
                    binary = Some(StagedBinary::from_code(&code, program.graph(), directory)?);
                }
                binary.as_ref().expect("native binary is staged")
            };
            let failed = |error: io::Error| failure("run_failed", first, error.to_string());
            let work = tempfile::tempdir_in(staged.directory.path()).map_err(failed)?;
            for (name, contents) in first_files.into_iter().flat_map(|files| &files.setup) {
                fs::write(work.path().join(name), contents.bytes()).map_err(failed)?;
            }
            let execution = run(&staged.binary, inputs, work.path()).map_err(failed)?;
            if mode == CheckRun::Candidate && !matches!(execution, Execution::Exited { .. }) {
                return Err(failure(
                    super::INCONCLUSIVE_CANDIDATE,
                    first,
                    "candidate did not finish a native run",
                ));
            }
            workspace = Some(work);
            execution
        };
        runs.push(Run { inputs, execution });
        for (requirement, _, expected, files) in group {
            let mut results = Vec::new();
            for (name, contents) in files.into_iter().flat_map(|files| &files.expect) {
                let matched = match &workspace {
                    Some(work) => file_matches(&work.path().join(name), contents.as_ref())
                        .map_err(|error| failure("run_failed", requirement, error.to_string()))?,
                    None => true,
                };
                results.push(VerifiedFile {
                    name,
                    passed: matched,
                });
            }
            let passed = matches!(execution, Execution::Exited { code } if code == i32::from(expected))
                && results.iter().all(|file| file.passed);
            if passed {
                passed_evidence.insert(requirement, execution);
            }
            checks.push(Acceptance {
                requirement,
                expected,
                passed,
                run: (!legacy).then_some(index),
                files: results,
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
        binary,
        evidence: Evidence {
            code,
            passed: passed_evidence,
            lookups,
        },
    })
}
