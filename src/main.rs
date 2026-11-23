#![forbid(unsafe_code)]

mod check;
mod kernel;
mod lower;
mod model;
mod native;
mod protocol;
mod store;

use std::{env, io, path::Path, process::ExitCode};

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    match args.as_slice() {
        [command, path] if command == "session" => {
            match protocol::session(Path::new(path), io::stdin().lock(), io::stdout().lock()) {
                Ok(true) => ExitCode::SUCCESS,
                Ok(false) => ExitCode::FAILURE,
                Err(error) => {
                    eprintln!("Coctra session I/O failed: {error}");
                    ExitCode::FAILURE
                }
            }
        }
        [flag] if flag == "--help" => {
            println!("Usage: coctra session <project.spg.json>");
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("Usage: coctra session <project.spg.json>");
            ExitCode::from(2)
        }
    }
}
