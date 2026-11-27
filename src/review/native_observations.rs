//! Propose compatibility examples from an existing library, then retain an approved proposal.
use super::verification::confirm_public_header;
use crate::{
    check::{input_values_compatible, return_value_compatible, validate},
    kernel::{Outcome, failure, insert_node},
    library,
    model::{CSignatureRef, Graph, Id, Input, Literal, Node, ReturnValue, Type},
    native,
    refactor::retained_return_example,
    store::{fingerprint, load_snapshot},
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::Read,
    path::Path,
};

const FORMAT: u32 = 1;
const MAX_CASES: usize = 128;
const MAX_FIXTURE_BYTES: usize = 1_048_576;
const MAX_MANIFEST_BYTES: u64 = 16 * 1_048_576;

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum Suite {
    Single {
        export: Id,
        cases: Vec<ProbeSpec>,
    },
    Shared {
        exports: Vec<Id>,
        cases: Vec<ProbeSpec>,
    },
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum ProbeSpec {
    Values {
        statement: String,
        inputs: Vec<Input>,
    },
    Reference {
        from_requirement: Id,
        statement: Option<String>,
    },
}

struct Probe<'a> {
    statement: String,
    inputs: Cow<'a, [Input]>,
}

impl ProbeSpec {
    fn resolve(self, graph: &Graph) -> Outcome<Probe<'_>> {
        let (statement, inputs) = match self {
            Self::Values { statement, inputs } => (statement, Cow::Owned(inputs)),
            Self::Reference {
                from_requirement,
                statement,
            } => {
                let Some(Node::Requirement {
                    targets,
                    inputs,
                    expected_result: Some(_),
                    substitute: None,
                    ..
                }) = graph.nodes.get(&from_requirement)
                else {
                    return Err(invalid(format!(
                        "requirement {from_requirement} is not a direct return example"
                    )));
                };
                if targets.len() != 1 {
                    return Err(invalid(format!(
                        "requirement {from_requirement} needs one direct example target"
                    )));
                }
                let statement = statement.unwrap_or_else(|| format!(
                    "Observe the result and output for the saved input in requirement {from_requirement}"
                ));
                (statement, Cow::Borrowed(inputs.as_slice()))
            }
        };
        Ok(Probe { statement, inputs })
    }
}

#[derive(Clone, Copy)]
enum FixtureUse {
    Probe,
    SavedInput,
    Recorded,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    export: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    cases: Option<Vec<Example>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    exports: Option<Vec<ExportExamples>>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ExportExamples {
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
    let (single, exports, cases) = match read_manifest(probes)? {
        Suite::Single { export, cases } => (true, vec![export], cases),
        Suite::Shared { exports, cases } => (false, exports, cases),
    };
    validate_scope(&exports, exports.len().saturating_mul(cases.len()))?;
    let mut cases = cases
        .into_iter()
        .map(|case| case.resolve(&graph))
        .collect::<Outcome<Vec<_>>>()?;
    let statement_bytes: usize = cases
        .iter()
        .map(|case| {
            serde_json::to_string(&case.statement)
                .expect("serialize a string")
                .len()
        })
        .sum();
    if statement_bytes.saturating_mul(exports.len()) as u64 >= MAX_MANIFEST_BYTES {
        return Err(invalid("the observation JSON must fit in 16 MiB"));
    }
    let signatures = exports
        .iter()
        .map(|&id| signature(&graph, id))
        .collect::<Outcome<Vec<_>>>()?;
    let mut bytes = 0;
    for &signature in &signatures {
        bytes += validate_inputs(
            &graph,
            signature,
            cases.iter().map(|case| {
                let phase = match case.inputs {
                    Cow::Borrowed(_) => FixtureUse::SavedInput,
                    Cow::Owned(_) => FixtureUse::Probe,
                };
                (case.statement.as_str(), case.inputs.as_ref(), phase)
            }),
        )?;
        validate_fixture_budget(bytes)?;
    }
    for probe in &mut cases {
        if let Cow::Borrowed(inputs) = probe.inputs {
            probe.inputs = Cow::Owned(
                inputs
                    .iter()
                    .cloned()
                    .map(|mut input| {
                        if let Input::Output { output } = &mut input {
                            output.expected = None;
                        }
                        input
                    })
                    .collect(),
            );
        }
    }
    let graph_sha256 = digest(&graph)?;
    confirm_public_header(&graph, header, exports.iter().copied())?;

    let targets: Vec<_> = exports.iter().map(|&id| [id]).collect();
    // A typed placeholder selects the result to decode. Capture ignores its value.
    let placeholders: Vec<_> = signatures
        .iter()
        .map(|signature| match signature.graph_returns() {
            Type::I32 => Literal::Integer(0).into(),
            Type::Size => Literal::Size { size: 0 }.into(),
            Type::Record(record) => ReturnValue::Record {
                record,
                fields: BTreeMap::new(),
            },
            _ => unreachable!("validated C result types"),
        })
        .collect();
    let mut examples = Vec::with_capacity(exports.len() * cases.len());
    for (target, placeholder) in targets.iter().zip(&placeholders) {
        for probe in &cases {
            examples.push((
                Id((examples.len() + 1) as u32),
                target.as_slice(),
                probe.inputs.as_ref(),
                placeholder,
            ));
        }
    }

    let (checks, source) = native::capture_external_library(&graph, image, &examples)?;
    if checks.len() != examples.len()
        || checks.iter().zip(&examples).any(|(check, example)| {
            check.requirement != example.0 || check.result.c_export != Some(example.1[0])
        })
    {
        return Err(invalid(
            "the recorded checks must cover every selected export and input",
        ));
    }
    let mut checks = checks.into_iter();
    let mut recorded: Vec<_> = exports
        .into_iter()
        .map(|export| ExportExamples {
            export,
            cases: cases
                .iter()
                .zip(checks.by_ref())
                .map(|(probe, check)| {
                    let mut inputs = probe.inputs.as_ref().to_vec();
                    for (argument, observed) in check.captured {
                        let Input::Output { output } = &mut inputs[argument] else {
                            unreachable!("captured output fixture index");
                        };
                        output.expected = Some(observed);
                    }
                    Example {
                        statement: probe.statement.clone(),
                        inputs,
                        expected_result: check.result.actual.expect("validated capture"),
                    }
                })
                .collect(),
        })
        .collect();
    let mut proposal = Proposal {
        format: FORMAT,
        revision: graph.revision,
        graph_sha256,
        library_sha256: source.sha256,
        runtime_bundle_sha256: source.runtime_bundle_sha256,
        export: None,
        cases: None,
        exports: None,
    };
    if single {
        let entry = recorded.pop().expect("one export in a single capture");
        proposal.export = Some(entry.export);
        proposal.cases = Some(entry.cases);
    } else {
        proposal.exports = Some(recorded);
    }
    let output = json!(proposal);
    if output.to_string().len() as u64 >= MAX_MANIFEST_BYTES {
        return Err(invalid("the observation JSON must fit in 16 MiB"));
    }
    Ok(output)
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
    let (single, groups) = match (proposal.export, proposal.cases, proposal.exports) {
        (Some(export), Some(cases), None) => (true, vec![ExportExamples { export, cases }]),
        (None, None, Some(groups)) => (false, groups),
        _ => {
            return Err(invalid(
                "use export and cases for one entry or exports for a batch",
            ));
        }
    };
    let exports: Vec<_> = groups.iter().map(|entry| entry.export).collect();
    validate_scope(&exports, groups.iter().map(|entry| entry.cases.len()).sum())?;
    let mut bytes = 0;
    for entry in &groups {
        if entry.cases.is_empty() {
            return Err(invalid("every selected export needs recorded cases"));
        }
        let signature = signature(graph, entry.export)?;
        bytes += validate_inputs(
            graph,
            signature,
            entry.cases.iter().map(|case| {
                (
                    case.statement.as_str(),
                    case.inputs.as_slice(),
                    FixtureUse::Recorded,
                )
            }),
        )?;
        validate_fixture_budget(bytes)?;
        validate_results(graph, signature, &entry.cases)?;
    }

    let mut trial = graph.clone();
    let mut inserted = Vec::new();
    for entry in groups {
        let ids = entry
            .cases
            .into_iter()
            .map(|case| {
                insert_node(
                    &mut trial,
                    retained_return_example(
                        entry.export,
                        case.statement,
                        case.inputs,
                        case.expected_result,
                    ),
                )
            })
            .collect::<Outcome<Vec<_>>>()?;
        inserted.push((entry.export, ids));
    }
    validate(&trial)?;
    *graph = trial;
    let mut receipt = json!({"library_sha256":proposal.library_sha256});
    if single {
        let (export, requirements) = inserted.pop().expect("one export was retained");
        receipt["export"] = json!(export);
        receipt["requirements"] = json!(requirements);
    } else {
        receipt["exports"] =
            json!(inserted.into_iter().map(|(export, requirements)|
            json!({"export":export,"requirements":requirements})).collect::<Vec<_>>());
    }
    if let Some(bundle) = proposal.runtime_bundle_sha256 {
        receipt["runtime_bundle_sha256"] = json!(bundle);
    }
    Ok(receipt)
}

fn validate_results(graph: &Graph, signature: CSignatureRef<'_>, cases: &[Example]) -> Outcome<()> {
    for case in cases {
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
    Ok(())
}

fn signature(graph: &Graph, export: Id) -> Outcome<CSignatureRef<'_>> {
    let (_, _, signature) = graph
        .nodes
        .get(&export)
        .and_then(library::c_export)
        .ok_or_else(|| failure("expected_c_export", export, "select a C public declaration"))?;
    Ok(signature)
}

fn validate_scope(exports: &[Id], count: usize) -> Outcome<()> {
    if !(1..=native::c_interface::MAX_SYMBOLS).contains(&exports.len())
        || exports.iter().collect::<BTreeSet<_>>().len() != exports.len()
    {
        return Err(invalid(format!(
            "select 1 to {} distinct C exports",
            native::c_interface::MAX_SYMBOLS
        )));
    }
    if !(1..=MAX_CASES).contains(&count) {
        return Err(invalid(format!(
            "select 1 to {MAX_CASES} export and example combinations"
        )));
    }
    Ok(())
}

fn validate_fixture_budget(bytes: usize) -> Outcome<()> {
    if bytes > MAX_FIXTURE_BYTES {
        return Err(invalid(
            "cap the total input and initial output bytes across observations at 1 MiB",
        ));
    }
    Ok(())
}

fn validate_inputs<'a>(
    graph: &Graph,
    signature: CSignatureRef<'_>,
    cases: impl Iterator<Item = (&'a str, &'a [Input], FixtureUse)>,
) -> Outcome<usize> {
    let mut total = 0usize;
    for (index, (statement, inputs, phase)) in cases.enumerate() {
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
                    match phase {
                        FixtureUse::Recorded
                            if output
                                .expected
                                .as_ref()
                                .is_none_or(|bytes| bytes.len() != length) =>
                        {
                            return Err(invalid(format!(
                                "example {} needs all recorded output bytes",
                                index + 1
                            )));
                        }
                        FixtureUse::Probe if output.expected.is_some() => {
                            return Err(invalid(format!(
                                "example {} must supply only initial output bytes for recording",
                                index + 1
                            )));
                        }
                        _ => {}
                    }
                    length
                }
                _ => 0,
            };
            total = total.saturating_add(bytes);
            validate_fixture_budget(total)?;
        }
    }
    Ok(total)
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
