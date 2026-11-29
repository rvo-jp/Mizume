#![forbid(unsafe_code)]

mod agent;
mod call_policy;
mod check;
mod diagnostic;
mod digest;
mod effects;
mod entry;
mod history;
mod identity;
mod kernel;
mod library;
mod lower;
mod mcp;
mod model;
mod native;
mod protocol;
mod refactor;
mod review;
mod store;

use agent::Catalog;
use kernel::{Kernel, Outcome, failure};
use native::equivalence::proof_receipt;
use serde_json::{Value, json};
use std::{
    env,
    ffi::{OsStr, OsString},
    io,
    path::Path,
    process::ExitCode,
};

const USAGE: &str = "Usage: mizume session <project.spg.json>
       mizume mcp [--compact|--full] <project.spg.json>
       mizume tools [--compact|--full]
       mizume call <project.spg.json> <tool> <json-arguments|->
       mizume check-library <approved.spg.json> <shared-library | --bundle manifest.json> [public.h]
       mizume check-header-link <public.h> <shared-library | --bundle manifest.json> <symbol>...
       mizume observe-library <contract.spg.json> <shared-library | --bundle manifest.json> <public.h> <inputs.json>
       mizume record-proofs <project.spg.json>
       mizume release-bundle <project.spg.json> <bundle.tar> [--base-commit <commit>]
       mizume track-ids <project.spg.json>
       mizume merge-driver <base> <current> <incoming> [project.spg.json]
       mizume --version";

fn write_outcome(result: Outcome<Value>, diagnostic_limit: usize) -> ExitCode {
    match result {
        Ok(body) => {
            println!("{body}");
            ExitCode::SUCCESS
        }
        Err(mut diagnostics) => {
            let count = diagnostics.len();
            diagnostics.truncate(diagnostic_limit);
            if count > diagnostic_limit {
                println!(
                    "{}",
                    json!({"diagnostics":diagnostics,"diagnostic_count":count})
                );
            } else {
                println!("{}", json!({"diagnostics":diagnostics}));
            }
            ExitCode::FAILURE
        }
    }
}

fn call(path: &Path, name: &OsStr, arguments: &OsStr) -> Outcome<Value> {
    let name = name
        .to_str()
        .ok_or_else(|| failure("unknown_tool", None, "expected a tool name"))?;
    let args: Value = if arguments == "-" {
        serde_json::from_reader(io::stdin().lock())
    } else {
        serde_json::from_slice(arguments.as_encoded_bytes())
    }
    .map_err(|error| failure("invalid_arguments", None, error.to_string()))?;
    if !args.is_object() {
        return Err(failure(
            "invalid_arguments",
            None,
            "expected an argument object",
        ));
    }
    if (name == "apply" && args.get("draft").is_some())
        || (name == "nodes" && args.get("draft") == Some(&Value::Bool(true)))
    {
        return Err(failure(
            "mcp_session_required",
            None,
            "held drafts are available only on a continuing MCP connection",
        ));
    }
    let mut kernel = Kernel::open(path)?;
    agent::call(name, args, &mut kernel, None, Catalog::Standard)
        .ok_or_else(|| failure("unknown_tool", None, name))?
}

fn session(path: &Path, catalog: Option<Catalog>) -> ExitCode {
    let input = io::stdin().lock();
    let output = io::stdout().lock();
    let result = if let Some(catalog) = catalog {
        mcp::session(path, catalog, input, output)
    } else {
        protocol::session(path, input, output)
    };
    match result {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(error) => {
            eprintln!("Mizume session I/O failed: {error}");
            ExitCode::FAILURE
        }
    }
}

fn usage_error() -> ExitCode {
    eprintln!("{USAGE}");
    ExitCode::from(2)
}

fn external_arg(arguments: &[OsString]) -> Option<(native::ExternalLibrary<'_>, &[OsString])> {
    match arguments {
        [flag, manifest, rest @ ..] if flag == "--bundle" => {
            Some((native::ExternalLibrary::Bundle(Path::new(manifest)), rest))
        }
        [path, rest @ ..] if path != "--bundle" => {
            Some((native::ExternalLibrary::File(Path::new(path)), rest))
        }
        _ => None,
    }
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if let [command, path] = args.as_slice()
        && command == "record-proofs"
    {
        let path = Path::new(path);
        return write_outcome(
            Kernel::open(path)
                .and_then(|kernel| kernel.record_proofs())
                .map(|receipt| json!(receipt)),
            8,
        );
    }
    if let Some(command) = args.first().and_then(|arg| arg.to_str())
        && matches!(
            command,
            "mcp" | "session" | "call" | "merge-driver" | "release-bundle"
        )
        && let Err(error) = proof_receipt::load()
    {
        if matches!(command, "mcp" | "session") {
            eprintln!("{}", json!({"diagnostics":error}));
            return ExitCode::FAILURE;
        }
        return write_outcome(Err(error), 8);
    }
    match args.as_slice() {
        [command, path] if command == "session" || command == "mcp" => session(
            Path::new(path),
            (command == "mcp").then_some(Catalog::Standard),
        ),
        [command, flag, path] if command == "mcp" => {
            if let Some(mode) = Catalog::flag(flag) {
                session(Path::new(path), Some(mode))
            } else {
                usage_error()
            }
        }
        [command] if command == "tools" => {
            println!("{}", agent::tools(Catalog::Standard));
            ExitCode::SUCCESS
        }
        [command, flag] if command == "tools" => {
            if let Some(mode) = Catalog::flag(flag) {
                println!("{}", agent::tools(mode));
                ExitCode::SUCCESS
            } else {
                usage_error()
            }
        }
        [command, path, output, base @ ..] if command == "release-bundle" => {
            let base = match base {
                [] => None,
                [flag, value] if flag == "--base-commit" => {
                    let Some(value) = value.to_str() else {
                        return usage_error();
                    };
                    Some(value)
                }
                _ => return usage_error(),
            };
            write_outcome(
                Kernel::open(Path::new(path))
                    .and_then(|kernel| kernel.release_bundle(Path::new(output), base))
                    .map(|manifest| json!(manifest)),
                8,
            )
        }
        [command, path, name, args] if command == "call" => {
            write_outcome(call(Path::new(path), name, args), usize::MAX)
        }
        [command, path] if command == "track-ids" => write_outcome(
            Kernel::open(Path::new(path)).and_then(|mut kernel| {
                kernel
                    .track_ids()
                    .map(|revision| json!({"revision":revision}))
            }),
            usize::MAX,
        ),
        [command, contract, arguments @ ..] if command == "observe-library" => {
            let Some((image, [header, inputs])) = external_arg(arguments) else {
                return usage_error();
            };
            write_outcome(
                review::native_observations::observe(
                    Path::new(contract),
                    image,
                    Path::new(header),
                    Path::new(inputs),
                ),
                8,
            )
        }
        [command, contract, arguments @ ..] if command == "check-library" => {
            let Some((image, headers)) = external_arg(arguments) else {
                return usage_error();
            };
            if headers.len() > 1 {
                return usage_error();
            }
            write_outcome(
                review::verification::check_library(
                    Path::new(contract),
                    image,
                    headers.first().map(Path::new),
                ),
                8,
            )
        }
        [command, header, args @ ..] if command == "check-header-link" => {
            let Some((image, symbols)) = external_arg(args) else {
                return usage_error();
            };
            let Some(symbols) = symbols
                .iter()
                .map(|symbol| symbol.to_str().map(str::to_owned))
                .collect::<Option<Vec<_>>>()
            else {
                return usage_error();
            };
            write_outcome(
                native::c_interface::link::check(Path::new(header), image, &symbols),
                8,
            )
        }
        [command, base, current, incoming, project @ ..]
            if command == "merge-driver" && project.len() <= 1 =>
        {
            write_outcome(
                refactor::branch_merge::driver(
                    Path::new(base),
                    Path::new(current),
                    Path::new(incoming),
                    project.first().map(Path::new),
                )
                .map(|receipt| json!(receipt)),
                8,
            )
        }
        [flag] if flag == "--version" => {
            println!("{} {}", env!("CARGO_PKG_NAME"), env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        [flag] if flag == "--help" => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        _ => usage_error(),
    }
}
