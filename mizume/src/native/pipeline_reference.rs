//! Execute ordered calls through an approved library's existing C entry point.
use super::{
    LibraryOutput, clang_command, execute_native, host::Host, output_failure, stage_library,
};
use crate::{
    check::CheckedGraph,
    diagnostic::Execution,
    kernel::{Outcome, failure},
    model::c_abi,
    model::{CAbiType, Graph, Id, Literal, Type},
};
use std::{fmt::Write, fs};

pub(crate) const MAX_CALLS: usize = 128;
const MAX_BYTES: usize = 64 * 1024;

#[derive(Clone)]
pub(crate) struct Case<'a> {
    pub seed: Literal,
    pub views: Vec<&'a [u8]>,
    pub order: &'a [usize],
    pub expected: Option<(Id, Literal)>,
}

pub(crate) fn observe(graph: &Graph, entry: Id, cases: &[Case<'_>]) -> Outcome<Vec<Literal>> {
    let calls = cases
        .iter()
        .map(|case| case.order.len().max(1))
        .sum::<usize>();
    let bytes = cases
        .iter()
        .flat_map(|case| &case.views)
        .map(|bytes| bytes.len())
        .sum::<usize>();
    if calls > MAX_CALLS || bytes > MAX_BYTES {
        return Err(failure(
            "pipeline_reference_limit",
            entry,
            "use at most 128 calls and 64 KiB across the original and derived fixtures",
        ));
    }
    let invalid = || {
        failure(
            "invalid_pipeline_reference",
            entry,
            "select a C export with one state and one read-only byte view in standard C order",
        )
    };
    let (symbol, _, signature) = graph
        .nodes
        .get(&entry)
        .and_then(c_abi::c_export)
        .ok_or_else(invalid)?;
    let mut parameters = signature.params();
    let (Some(seed), Some(bytes), None) = (parameters.next(), parameters.next(), parameters.next())
    else {
        return Err(invalid());
    };
    let returns = signature.returns();
    let state = seed.graph_type();
    if signature.result().is_some()
        || signature.public_arguments() != signature.c_arguments(None, None)
        || !matches!(state, Type::I32 | Type::Size)
        || returns.graph_type() != state
        || bytes.graph_type() != Type::ByteView
    {
        return Err(invalid());
    }

    let host = Host::required()?;
    let work = tempfile::tempdir().map_err(output_failure)?;
    let root = work.path().canonicalize().map_err(output_failure)?;
    let filename = format!("mizume-reference{}", host.library_suffix());
    let library = stage_library(
        &CheckedGraph::new(graph)?,
        &root,
        LibraryOutput::Shared(&filename),
    )?;
    let driver = root.join("reference.c");
    let binary = root.join("reference-runner");
    let mut source = format!(
        r#"#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef {} (*step_fn)({}, {}, size_t);
int main(int argc, char **argv) {{
    if (argc != 3) return 1;
    void *handle = dlopen(argv[1], {});
    if (!handle) return 2;
    step_fn step = (step_fn)dlsym(handle, "{symbol}");
    if (!step) return 3;
    uint64_t state;
    char *end;
    unsigned long index = strtoul(argv[2], &end, 10);
    if (*end) return 4;
    switch (index) {{
"#,
        returns.c_spelling(),
        seed.c_spelling(),
        bytes.c_spelling(),
        host.dlopen_flags()
    );
    for (index, case) in cases.iter().enumerate() {
        write_case(&mut source, index, case, seed, bytes.c_spelling());
    }
    source.push_str(concat!(
        "    default: return 5;\n    }\n",
        "    return printf(\"%\" PRIu64 \"\\n\", state) < 0;\n}\n"
    ));
    fs::write(&driver, source).map_err(output_failure)?;
    let mut clang = clang_command();
    clang
        .args(["-std=c17", "-Werror", "-O2"])
        .arg(&driver)
        .arg("-o")
        .arg(&binary);
    if host.is_linux() {
        clang.arg("-ldl");
    }
    let compiled = clang
        .output()
        .map_err(|error| failure("backend_unavailable", entry, error.to_string()))?;
    if !compiled.status.success() {
        return Err(failure(
            "backend_failed",
            entry,
            String::from_utf8_lossy(&compiled.stderr),
        ));
    }

    let path = library.artifact.binary.to_str().ok_or_else(|| {
        failure(
            "invalid_output",
            entry,
            "the native staging path must be UTF-8",
        )
    })?;
    let capture = root.join("result");
    let run = |index: usize| -> Outcome<Literal> {
        let isolated = tempfile::tempdir_in(&root).map_err(output_failure)?;
        let target = fs::File::create(&capture).map_err(output_failure)?;
        let execution = execute_native(
            &binary,
            [path.to_owned(), index.to_string()],
            isolated.path(),
            target.into(),
        )
        .map_err(output_failure)?;
        let actual = if matches!(execution, Execution::Exited { code: 0 }) {
            fs::read_to_string(&capture)
                .map_err(output_failure)?
                .trim()
                .parse::<u64>()
                .ok()
        } else {
            None
        };
        let actual = match (state, actual) {
            (Type::I32, Some(bits)) if bits <= u64::from(u32::MAX) => {
                Ok(Literal::Integer(bits as u32 as i32))
            }
            (Type::Size, Some(size)) => Ok(Literal::Size { size }),
            _ => Err(failure(
                "pipeline_reference_observation_failed",
                entry,
                format!(
                    "the approved C entry did not return a valid result for case {}",
                    index + 1
                ),
            )),
        }?;
        if let Some((requirement, expected)) = cases[index].expected
            && actual != expected
        {
            return Err(failure(
                "reference_observation_mismatch",
                requirement,
                "the approved C entry no longer returns its retained expected result",
            ));
        }
        Ok(actual)
    };
    (0..cases.len()).map(run).collect()
}

fn write_case(
    source: &mut String,
    index: usize,
    case: &Case<'_>,
    seed: CAbiType,
    bytes_type: &str,
) {
    let seed_bits = match case.seed {
        Literal::Integer(value) => u64::from(value as u32),
        Literal::Size { size } => size,
        Literal::Boolean(_) | Literal::Choice(_) | Literal::F64 { .. } | Literal::I64 { .. } => {
            unreachable!("C accumulators use integer or size state")
        }
    };
    writeln!(
        source,
        "    case {index}: {{\n        state = UINT64_C({seed_bits});"
    )
    .unwrap();
    for &view in case.order {
        let bytes = case.views[view];
        source.push_str("        {\n");
        if !bytes.is_empty() {
            source.push_str("            static const unsigned char bytes[] = {");
            for byte in bytes {
                write!(source, "0x{byte:02x},").unwrap();
            }
            source.push_str("};\n");
        }
        let seed_argument = match seed {
            CAbiType::I32 => {
                source.push_str(concat!(
                    "            uint32_t word = (uint32_t)state;\n",
                    "            int32_t seed;\n",
                    "            memcpy(&seed, &word, sizeof(seed));\n"
                ));
                "seed"
            }
            CAbiType::U32 => "(uint32_t)state",
            CAbiType::Size => "(size_t)state",
            _ => unreachable!("validated C state"),
        };
        let pointer = if bytes.is_empty() { "NULL" } else { "bytes" };
        let word = if seed == CAbiType::Size {
            "uint64_t"
        } else {
            "uint32_t"
        };
        writeln!(
            source,
            "            state = ({word})step({seed_argument}, ({bytes_type}){pointer}, {});\n        }}",
            bytes.len()
        ).unwrap();
    }
    source.push_str("        break;\n    }\n");
}
