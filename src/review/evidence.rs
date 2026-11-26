//! Baseline observations carried by an explicitly approved Git snapshot.
use crate::{
    diagnostic::Execution,
    effects::EffectIndex,
    history,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Node},
    native::{FunctionCheck, LibraryFingerprint},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    env,
    fs::File,
    io,
    path::Path,
    process::{Command, Stdio},
};

const PURE_FORMAT: u32 = 2;
const LIBRARY_FORMAT: u32 = 3;
const BUNDLE_FORMAT: u32 = 4;
const MAX_EXAMPLES: usize = 65_536;
const MAX_BYTES: usize = 1_048_576;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Evidence {
    format: u32,
    graph_sha256: String,
    compiler: Compiler,
    passed: BTreeSet<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    library: Option<LibraryObservations>,
    #[serde(skip)]
    toolchain_changed: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct LibraryObservations {
    sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    runtime_bundle_sha256: Option<String>,
    passed: BTreeSet<Id>,
}

#[derive(Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Compiler {
    target: String,
    #[serde(rename = "mizume_sha256")]
    executable_sha256: String,
    clang_version_sha256: String,
}

impl Evidence {
    pub(crate) fn observe<'a>(
        graph: &Graph,
        checks: impl Iterator<Item = &'a FunctionCheck> + Clone,
        source: Option<LibraryFingerprint>,
    ) -> Outcome<Self> {
        let eligibility = EffectIndex::build(graph, false);
        let passed: BTreeSet<_> = checks
            .clone()
            .filter(|check| {
                check.passed
                    && check.reusable_observation()
                    && eligible(graph, check.requirement, &eligibility)
            })
            .map(|check| check.requirement)
            .take(MAX_EXAMPLES + 1)
            .collect();
        if source.is_none() && !(1..=MAX_EXAMPLES).contains(&passed.len()) {
            return Err(invalid(
                "evidence needs 1 to 65,536 passing retained pure function examples",
            ));
        }
        let library = source.map(|source| LibraryObservations {
            sha256: source.sha256,
            runtime_bundle_sha256: source.runtime_bundle_sha256,
            passed: checks
                .filter(|check| {
                    check.passed
                        && check.result.c_export.is_some()
                        && check.result.execution == (Execution::Exited { code: 0 })
                        && check.result.actual.as_ref() == Some(&check.result.expected)
                        && eligible_c(graph, check.requirement)
                })
                .map(|check| check.requirement)
                .take(MAX_EXAMPLES + 1)
                .collect(),
        });
        if library
            .as_ref()
            .is_some_and(|library| library.passed.is_empty())
        {
            return Err(invalid(
                "library evidence needs passing retained C examples with an expected result and explicit output assertions",
            ));
        }
        let format = match &library {
            Some(source) if source.runtime_bundle_sha256.is_some() => BUNDLE_FORMAT,
            Some(_) => LIBRARY_FORMAT,
            None => PURE_FORMAT,
        };
        let evidence = Self {
            format,
            graph_sha256: graph_digest(graph)?,
            compiler: compiler()?,
            passed,
            library,
            toolchain_changed: false,
        };
        evidence.validate_shape()?;
        Ok(evidence)
    }

    fn validate_shape(&self) -> Outcome<()> {
        let valid = match (self.format, &self.library) {
            (PURE_FORMAT, None) => !self.passed.is_empty() && self.passed.len() <= MAX_EXAMPLES,
            (LIBRARY_FORMAT | BUNDLE_FORMAT, Some(library)) => {
                let bundle = match &library.runtime_bundle_sha256 {
                    Some(digest) => self.format == BUNDLE_FORMAT && is_sha256(digest),
                    None => self.format == LIBRARY_FORMAT,
                };
                bundle
                    && !library.passed.is_empty()
                    && self.passed.len() + library.passed.len() <= MAX_EXAMPLES
                    && is_sha256(&library.sha256)
                    && self.passed.is_disjoint(&library.passed)
            }
            _ => false,
        };
        if !valid {
            return Err(invalid("unsupported evidence format or example count"));
        }
        Ok(())
    }

    fn validate(&mut self, graph: &Graph, allow_toolchain_change: bool) -> Outcome<()> {
        self.validate_shape()?;
        if self.graph_sha256 != graph_digest(graph)? {
            return Err(invalid("evidence needs the exact approved graph"));
        }
        let current = compiler()?;
        if self.compiler.target != current.target {
            return Err(invalid("evidence needs the same native target"));
        }
        self.toolchain_changed = self.compiler != current;
        if self.toolchain_changed
            && (!allow_toolchain_change
                || !is_sha256(&self.compiler.executable_sha256)
                || !is_sha256(&self.compiler.clang_version_sha256))
        {
            return Err(invalid(
                "evidence needs a compatible compiler or an explicitly allowed toolchain change",
            ));
        }
        let eligibility = EffectIndex::build(graph, false);
        if !self
            .passed
            .iter()
            .all(|&id| eligible(graph, id, &eligibility))
        {
            return Err(invalid(
                "evidence may cover only retained pure function examples in the approved graph",
            ));
        }
        if self
            .library
            .as_ref()
            .is_some_and(|library| !library.passed.iter().all(|&id| eligible_c(graph, id)))
        {
            return Err(invalid(
                "library evidence may cover only retained C examples with an expected result and explicit output assertions",
            ));
        }
        Ok(())
    }

    pub(super) fn contains(&self, requirement: Id) -> bool {
        self.passed.contains(&requirement)
            || self
                .library
                .as_ref()
                .is_some_and(|library| library.passed.contains(&requirement))
    }

    pub(super) fn toolchain_changed(&self) -> bool {
        self.toolchain_changed
    }

    pub(super) fn receipt(&self, filename: &str, used: usize) -> Value {
        let mut result = json!({"file":filename,"used":used});
        if let Some(library) = &self.library {
            result["library_sha256"] = json!(library.sha256);
            if let Some(digest) = &library.runtime_bundle_sha256 {
                result["runtime_bundle_sha256"] = json!(digest);
            }
        }
        if self.toolchain_changed {
            result["toolchain_changed"] = json!(true);
        }
        result
    }
}

fn is_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

pub(super) fn eligible_c(graph: &Graph, id: Id) -> bool {
    let Some(Node::Requirement {
        retained: true,
        targets,
        expected_result: Some(_),
        inputs,
        substitute: None,
        ..
    }) = graph.nodes.get(&id)
    else {
        return false;
    };
    let [export] = targets.as_slice() else {
        return false;
    };
    matches!(graph.nodes.get(export), Some(Node::CExport { .. }))
        && inputs
            .iter()
            .all(|input| !matches!(input, Input::Output { output } if output.expected.is_none()))
}

fn eligible(graph: &Graph, id: Id, eligibility: &EffectIndex) -> bool {
    let Some(Node::Requirement {
        retained: true,
        targets,
        expected_result: Some(_),
        inputs,
        substitute: None,
        ..
    }) = graph.nodes.get(&id)
    else {
        return false;
    };
    let [function] = targets.as_slice() else {
        return false;
    };
    matches!(graph.nodes.get(function), Some(Node::Function { .. }))
        && inputs
            .iter()
            .all(|input| !matches!(input, Input::Output { .. }))
        && eligibility.is_pure(*function)
}

fn graph_digest(graph: &Graph) -> Outcome<String> {
    crate::store::fingerprint(graph)
        .map_err(|_| invalid("could not fingerprint the baseline graph"))
}

fn compiler() -> Outcome<Compiler> {
    let mut executable = env::current_exe()
        .and_then(File::open)
        .map_err(|_| invalid("could not identify this Mizume executable"))?;
    let mut digest = Sha256::new();
    io::copy(&mut executable, &mut digest)
        .map_err(|_| invalid("could not fingerprint this Mizume executable"))?;
    let clang = Command::new("clang")
        .arg("--version")
        .stdin(Stdio::null())
        .output()
        .map_err(|_| invalid("could not identify the native compiler"))?;
    if !clang.status.success() || clang.stdout.is_empty() {
        return Err(invalid("could not identify the native compiler"));
    }
    Ok(Compiler {
        target: format!("{}-{}", env::consts::OS, env::consts::ARCH),
        executable_sha256: format!("{:x}", digest.finalize()),
        clang_version_sha256: format!("{:x}", Sha256::digest(clang.stdout)),
    })
}

pub(crate) fn load(
    path: &Path,
    commit: &str,
    name: &str,
    graph: &Graph,
    allow_toolchain_change: bool,
) -> Outcome<Evidence> {
    let bytes = history::evidence_at(path, commit, name, MAX_BYTES)?;
    let mut evidence: Evidence = serde_json::from_slice(&bytes)
        .map_err(|_| invalid("could not decode the approved evidence"))?;
    evidence.validate(graph, allow_toolchain_change)?;
    Ok(evidence)
}

pub(crate) fn invalid(message: &'static str) -> crate::kernel::Failure {
    failure("invalid_baseline_evidence", None, message)
}
