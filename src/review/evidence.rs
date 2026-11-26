//! Baseline observations carried by an explicitly approved Git snapshot.
use crate::{
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{Graph, Id, Input, Node},
    native::FunctionCheck,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    env,
    fs::File,
    io,
    process::{Command, Stdio},
};

const FORMAT: u32 = 1;
const MAX_EXAMPLES: usize = 65_536;
pub(crate) const MAX_BYTES: usize = 1_048_576;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Evidence {
    format: u32,
    graph_sha256: String,
    compiler: Compiler,
    passed: BTreeSet<Id>,
}

#[derive(Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Compiler {
    target: String,
    #[serde(rename = "coctra_sha256")]
    executable_sha256: String,
    clang_version_sha256: String,
}

impl Evidence {
    pub(crate) fn observe(graph: &Graph, checks: &[FunctionCheck]) -> Outcome<Self> {
        let eligibility = EffectIndex::build(graph, false);
        let passed: BTreeSet<_> = checks
            .iter()
            .filter(|check| {
                check.passed
                    && check.reusable_observation()
                    && eligible(graph, check.requirement, &eligibility)
            })
            .map(|check| check.requirement)
            .take(MAX_EXAMPLES + 1)
            .collect();
        if passed.is_empty() || passed.len() > MAX_EXAMPLES {
            return Err(invalid(
                "evidence needs 1 to 65,536 passing retained pure function examples",
            ));
        }
        Ok(Self {
            format: FORMAT,
            graph_sha256: graph_digest(graph)?,
            compiler: compiler()?,
            passed,
        })
    }

    pub(crate) fn validate(&self, graph: &Graph) -> Outcome<()> {
        if self.format != FORMAT || self.passed.is_empty() || self.passed.len() > MAX_EXAMPLES {
            return Err(invalid("unsupported evidence format or example count"));
        }
        if self.graph_sha256 != graph_digest(graph)? || self.compiler != compiler()? {
            return Err(invalid(
                "evidence needs the exact approved graph and compatible compiler",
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
        Ok(())
    }

    pub(super) fn contains(&self, requirement: Id) -> bool {
        self.passed.contains(&requirement)
    }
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
    let mut digest = Sha256::new();
    use io::Write;
    let mut buffer = io::BufWriter::new(&mut digest);
    serde_json::to_writer(&mut buffer, graph)
        .map_err(|_| invalid("could not fingerprint the baseline graph"))?;
    buffer
        .flush()
        .map_err(|_| invalid("could not finish fingerprinting the baseline graph"))?;
    drop(buffer);
    Ok(format!("{:x}", digest.finalize()))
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

pub(crate) fn invalid(message: &'static str) -> crate::kernel::Failure {
    failure("invalid_baseline_evidence", None, message)
}
