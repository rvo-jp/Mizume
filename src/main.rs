#![forbid(unsafe_code)]

mod agent;
mod call_policy;
mod check;
mod diagnostic;
mod effects;
mod entry;
mod history;
mod kernel;
mod library;
mod lower;
mod mcp;
mod model;
mod native;
mod protocol;
mod refactor;
mod store;

use kernel::{Kernel, Outcome, failure};
use serde_json::{Value, json};
use std::{env, ffi::OsStr, io, path::Path, process::ExitCode};

const USAGE: &str = "Usage: coctra <session|mcp> <project.spg.json>
       coctra tools
       coctra call <project.spg.json> <tool> <json-arguments|->";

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
    let mut kernel = Kernel::open(path)?;
    agent::call(name, args, &mut kernel).ok_or_else(|| failure("unknown_tool", None, name))?
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    match args.as_slice() {
        [command, path] if command == "session" || command == "mcp" => {
            let path = Path::new(path);
            let input = io::stdin().lock();
            let output = io::stdout().lock();
            let result = if command == "session" {
                protocol::session(path, input, output)
            } else {
                mcp::session(path, input, output)
            };
            match result {
                Ok(true) => ExitCode::SUCCESS,
                Ok(false) => ExitCode::FAILURE,
                Err(error) => {
                    eprintln!("Coctra session I/O failed: {error}");
                    ExitCode::FAILURE
                }
            }
        }
        [command] if command == "tools" => {
            println!("{}", agent::tools());
            ExitCode::SUCCESS
        }
        [command, path, name, args] if command == "call" => match call(Path::new(path), name, args)
        {
            Ok(body) => {
                println!("{body}");
                ExitCode::SUCCESS
            }
            Err(diagnostics) => {
                println!("{}", json!({"diagnostics":diagnostics}));
                ExitCode::FAILURE
            }
        },
        [flag] if flag == "--help" => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}
