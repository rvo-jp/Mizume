//! Propose compatibility examples from an existing library, then retain an approved proposal.
use super::verification::confirm_public_header;
use crate::{
    check::{input_values_compatible, return_value_compatible, validate},
    kernel::{Outcome, failure, insert_node},
    library,
    model::{CSignatureRef, Graph, Id, Input, Literal, ReturnValue, Type},
    native,
    refactor::retained_return_example,
    store::{fingerprint, load_snapshot},
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::Path,
};

const FORMAT: u32 = 1;
const MAX_CASES: usize = 128;
const MAX_FIXTURE_BYTES: usize = 1_048_576;
const MAX_MANIFEST_BYTES: u64 = 16 * 1_048_576;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Suite {
    export: Id,
    cases: Vec<Probe>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Probe {
    statement: String,
    inputs: Vec<Input>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    format: u32,
    revision: u32,
    graph_sha256: String,
    library_sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    runtime_bundle_sha256: Option<String>,
    export: Id,
    cases: Vec<Example>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Example {
    statement: String,
    inputs: Vec<Input>,
    expected_result: ReturnValue,
}

pub(crate) fn observe(
    contract: &Path,
    image: native::ExternalLibrary<'_>,
    header: &Path,
    probes: &Path,
) -> Outcome<Value> {
    let graph =
        load_snapshot(contract).map_err(|error| failure("load_failed", None, error.to_string()))?;
    validate(&graph)?;
    let Suite { export, cases } = read_manifest(probes)?;
    let signature = signature(&graph, export)?;
    validate_inputs(
        &graph,
        signature,
        cases.len(),
        cases
            .iter()
            .map(|case| (case.statement.as_str(), case.inputs.as_slice())),
        false,
    )?;
    let graph_sha256 = digest(&graph)?;
    confirm_public_header(&graph, header, [export])?;

    let targets = [export];
    // A typed placeholder selects the record to decode. Capture ignores its value.
    let placeholder = match signature.graph_returns() {
        Type::I32 => Literal::Integer(0).into(),
        Type::Size => Literal::Size { size: 0 }.into(),
        Type::Record(record) => ReturnValue::Record {
            record,
            fields: BTreeMap::new(),
        },
        _ => unreachable!("validated C result types"),
    };
    let examples: Vec<_> = cases
        .iter()
        .enumerate()
        .map(|(index, probe)| {
            (
                Id((index + 1) as u32),
                targets.as_slice(),
                probe.inputs.as_slice(),
                &placeholder,
            )
        })
        .collect();

    let (checks, source) = native::capture_external_library(&graph, image, &examples)?;
    let cases: Vec<_> = cases
        .into_iter()
        .zip(checks)
        .map(|(probe, check)| {
            let mut inputs = probe.inputs;
            for (argument, observed) in check.captured {
                let Input::Output { output } = &mut inputs[argument] else {
                    unreachable!("captured output fixture index");
                };
                output.expected = Some(observed);
            }
            Example {
                statement: probe.statement,
                inputs,
                expected_result: check.result.actual.expect("validated capture"),
            }
        })
        .collect();
    Ok(json!(Proposal {
        format: FORMAT,
        revision: graph.revision,
        graph_sha256,
        library_sha256: source.sha256,
        runtime_bundle_sha256: source.runtime_bundle_sha256,
        export,
        cases,
    }))
}

pub(crate) fn retain(graph: &mut Graph, directory: &Path, filename: &str) -> Outcome<Value> {
    let name = Path::new(filename);
    if name.file_name().and_then(|name| name.to_str()) != Some(filename)
        || name.extension().is_none_or(|extension| extension != "json")
    {
        return Err(invalid(
            "select an observation JSON file in the project directory",
        ));
    }
    let proposal: Proposal = read_manifest(&directory.join(name))?;
    if proposal.format != FORMAT
        || !valid_digest(&proposal.library_sha256)
        || proposal
            .runtime_bundle_sha256
            .as_deref()
            .is_some_and(|bundle| !valid_digest(bundle))
    {
        return Err(invalid(
            "the observation file needs a supported format and a library SHA-256",
        ));
    }
    if proposal.revision != graph.revision || proposal.graph_sha256 != digest(graph)? {
        return Err(invalid(
            "the observation file was generated for a different structure revision",
        ));
    }
    let signature = signature(graph, proposal.export)?;
    validate_inputs(
        graph,
        signature,
        proposal.cases.len(),
        proposal
            .cases
            .iter()
            .map(|case| (case.statement.as_str(), case.inputs.as_slice())),
        true,
    )?;
    for case in &proposal.cases {
        if case.expected_result.ty() != signature.graph_returns()
            || !return_value_compatible(graph, &case.expected_result)
        {
            return Err(invalid("recorded results must match the public signature"));
        }
        if let ReturnValue::Record { record, fields } = &case.expected_result
            && fields.len()
                != graph
                    .record_fields(*record)
                    .expect("validated record")
                    .len()
        {
            return Err(invalid(
                "recorded results must include every returned field",
            ));
        }
    }

    let mut trial = graph.clone();
    let ids: Vec<_> = proposal
        .cases
        .into_iter()
        .map(|case| {
            insert_node(
                &mut trial,
                retained_return_example(
                    proposal.export,
                    case.statement,
                    case.inputs,
                    case.expected_result,
                ),
            )
        })
        .collect::<Outcome<_>>()?;
    validate(&trial)?;
    *graph = trial;
    let mut receipt = json!({"export":proposal.export,"library_sha256":proposal.library_sha256,"requirements":ids});
    if let Some(bundle) = proposal.runtime_bundle_sha256 {
        receipt["runtime_bundle_sha256"] = json!(bundle);
    }
    Ok(receipt)
}

fn signature(graph: &Graph, export: Id) -> Outcome<CSignatureRef<'_>> {
    let (_, _, signature) = graph
        .nodes
        .get(&export)
        .and_then(library::c_export)
        .ok_or_else(|| failure("expected_c_export", export, "select a C public declaration"))?;
    Ok(signature)
}

fn validate_inputs<'a>(
    graph: &Graph,
    signature: CSignatureRef<'_>,
    count: usize,
    cases: impl Iterator<Item = (&'a str, &'a [Input])>,
    retained: bool,
) -> Outcome<()> {
    if !(1..=MAX_CASES).contains(&count) {
        return Err(invalid(format!("select 1 to {MAX_CASES} examples")));
    }
    let mut total = 0usize;
    for (index, (statement, inputs)) in cases.enumerate() {
        if statement.trim().is_empty()
            || !signature
                .params()
                .map(|ty| ty.graph_type())
                .eq(inputs.iter().map(Input::ty))
            || !input_values_compatible(graph, inputs)
        {
            return Err(invalid(format!(
                "example {} needs a statement and inputs matching the C public declaration",
                index + 1
            )));
        }
        for input in inputs {
            let bytes = match input {
                Input::Bytes(bytes) => bytes.len(),
                Input::Output { output } => {
                    let length = output.initial.len();
                    if retained {
                        if output
                            .expected
                            .as_ref()
                            .is_none_or(|bytes| bytes.len() != length)
                        {
                            return Err(invalid(format!(
                                "example {} needs all recorded output bytes",
                                index + 1
                            )));
                        }
                    } else if output.expected.is_some() {
                        return Err(invalid(format!(
                            "example {} must supply only initial output bytes for recording",
                            index + 1
                        )));
                    }
                    length
                }
                _ => 0,
            };
            total = total.saturating_add(bytes);
            if total > MAX_FIXTURE_BYTES {
                return Err(invalid(
                    "cap the total input and initial output bytes at 1 MiB",
                ));
            }
        }
    }
    Ok(())
}

fn read_manifest<T: DeserializeOwned>(path: &Path) -> Outcome<T> {
    let open_error = |error: std::io::Error| invalid(error.to_string());
    if !fs::symlink_metadata(path).map_err(open_error)?.is_file() {
        return Err(invalid("select a regular observation JSON file"));
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(open_error)?
        .take(MAX_MANIFEST_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(open_error)?;
    if bytes.len() as u64 > MAX_MANIFEST_BYTES {
        return Err(invalid("observation JSON must fit in 16 MiB"));
    }
    serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))
}

fn digest(graph: &Graph) -> Outcome<String> {
    fingerprint(graph).map_err(|error| invalid(error.to_string()))
}

fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn invalid(message: impl Into<String>) -> crate::kernel::Failure {
    failure("invalid_library_observations", None, message)
}
