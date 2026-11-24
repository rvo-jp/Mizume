#![forbid(unsafe_code)]

mod agent;
mod call_policy;
mod check;
mod diagnostic;
mod entry;
mod kernel;
mod lower;
mod mcp;
mod model;
mod native;
mod protocol;
mod refactor;
mod store;

use std::{env, io, path::Path, process::ExitCode};

const USAGE: &str = "Usage: coctra <session|mcp> <project.spg.json>";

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
