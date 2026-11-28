//! Resolve a candidate choice against the public boundary of an approved library.
use super::{computed_example, diagnose};
use crate::{
    kernel::{Outcome, failure, insert_node},
    library,
    model::{Graph, Id, Literal, Node, Type},
    native,
    store::parent,
};
use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct Oracle {
    file: String,
    header: String,
    #[schemars(regex(pattern = "^[0-9a-f]{64}$"))]
    sha256: String,
    export: Id,
}

#[derive(Serialize)]
pub(super) struct Observation {
    requirement: Id,
    remaining: usize,
}

#[derive(Serialize)]
pub(super) struct Used {
    export: Id,
    library_sha256: String,
    observations: Vec<Observation>,
}

impl Oracle {
    pub(super) fn choose(
        self,
        trial: &mut Graph,
        target: Id,
        call: Id,
        args: &[Id],
        passing: &mut Vec<Id>,
        snapshot: &Path,
    ) -> Outcome<Used> {
        let invalid = || {
            failure(
                "invalid_native_oracle",
                self.export,
                "choose an approved library in the project directory and a scalar C export of the target",
            )
        };
        if Path::new(&self.file)
            .file_name()
            .and_then(|name| name.to_str())
            != Some(self.file.as_str())
            || self.sha256.len() != 64
            || self
                .sha256
                .bytes()
                .any(|byte| !matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err(invalid());
        }
        let (symbol, function, signature) = trial
            .nodes
            .get(&self.export)
            .and_then(library::c_export)
            .ok_or_else(invalid)?;
        if function != target
            || signature.result().is_some()
            || !signature
                .params()
                .all(|parameter| matches!(parameter.graph_type(), Type::I32 | Type::Size))
        {
            return Err(invalid());
        }
        let placeholder = match signature.graph_returns() {
            Type::I32 => Literal::Integer(0).into(),
            Type::Size => Literal::Size { size: 0 }.into(),
            _ => return Err(invalid()),
        };
        let statement = format!(
            "Observed {symbol} from approved native SHA-256 {}",
            self.sha256
        );
        let directory = parent(snapshot);
        native::c_interface::confirm(directory, &self.header, trial, false, [self.export])?;
        let image = directory.join(&self.file);
        let targets = [self.export];
        let candidates = passing.len();
        let mut observations = Vec::new();
        while passing.len() > 1 {
            let (witness, equivalent) = computed_example(trial, target, call, args, passing);
            let Some(witness) = witness else {
                let mut diagnostics = diagnose(
                    "ambiguous_synthesis",
                    target,
                    "no confirmed input distinguishes the remaining candidates",
                    candidates,
                    passing.clone(),
                    Vec::new(),
                    None,
                );
                diagnostics[0]
                    .call_synthesis
                    .as_mut()
                    .unwrap()
                    .equivalent_results = equivalent;
                return Err(diagnostics);
            };
            let examples = [(
                self.export,
                targets.as_slice(),
                witness.inputs.as_slice(),
                &placeholder,
            )];
            let checks = native::capture_approved_library(trial, &image, &self.sha256, &examples)?;
            let Some(actual) = checks
                .into_iter()
                .next()
                .and_then(|check| check.result.actual)
            else {
                return Err(failure(
                    "native_oracle_unavailable",
                    self.export,
                    "the approved library did not return a complete result",
                ));
            };
            let remaining: Vec<_> = witness
                .returns
                .iter()
                .filter(|answer| answer.actual == actual)
                .map(|answer| answer.function)
                .collect();
            if remaining.is_empty() {
                let mut diagnostics = diagnose(
                    "native_oracle_disagreement",
                    target,
                    "no candidate returned the result observed in the approved library",
                    candidates,
                    passing.clone(),
                    Vec::new(),
                    None,
                );
                let evidence = diagnostics[0].call_synthesis.as_mut().unwrap();
                evidence.oracle_result = Some(actual);
                evidence.computed_example = Some(witness);
                return Err(diagnostics);
            }
            if remaining.len() >= passing.len() {
                return Err(failure(
                    "native_oracle_no_progress",
                    self.export,
                    "the confirmed input did not distinguish the candidates",
                ));
            }
            *passing = remaining;
            let requirement = insert_node(
                trial,
                Node::retained_return_example(
                    self.export,
                    statement.clone(),
                    witness.inputs,
                    actual,
                ),
            )?;
            observations.push(Observation {
                requirement,
                remaining: passing.len(),
            });
        }
        Ok(Used {
            export: self.export,
            library_sha256: self.sha256,
            observations,
        })
    }
}
