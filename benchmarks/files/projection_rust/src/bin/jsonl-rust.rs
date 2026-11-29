use file_projection_rust::{FileError, lines, open_input};
use serde::de::IgnoredAny;
use std::{env, ffi::OsStr, path::Path, process::ExitCode};

const HELP: &str = "Usage: jsonl-check INPUT\n       jsonl-check --help\n";

enum Report {
    Success(u64),
    LineError(u64, &'static str),
    ReadError(u8, &'static str),
}

fn validate(line: &[u8]) -> Result<(), &'static str> {
    let text = std::str::from_utf8(line).map_err(|_| "invalid_utf8")?;
    serde_json::from_str::<IgnoredAny>(text).map_err(|_| "invalid_json")?;
    Ok(())
}

fn scan(path: &Path) -> Report {
    let mut records = 0;
    let mut rejected = None;
    let result = open_input(path).and_then(|input| {
        lines(input, |line, _| match validate(line) {
            Ok(()) => {
                records += 1;
                Ok(true)
            }
            Err(error) => {
                rejected = Some(error);
                Ok(false)
            }
        })
    });
    match result {
        Err(FileError::Limit) => Report::ReadError(65, "read_limit"),
        Err(FileError::Io) => Report::ReadError(74, "read_failed"),
        Ok(()) => rejected.map_or(Report::Success(records), |error| {
            Report::LineError(records, error)
        }),
    }
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let path = match args.as_slice() {
        [flag] if flag == OsStr::new("--help") => {
            print!("{HELP}");
            return ExitCode::SUCCESS;
        }
        [path] if !path.as_encoded_bytes().starts_with(b"-") => path,
        [delimiter, path] if delimiter == OsStr::new("--") => path,
        _ => {
            eprint!("{HELP}");
            return ExitCode::from(64);
        }
    };
    match scan(Path::new(path)) {
        Report::Success(records) => {
            println!("{{\"records\":{records},\"error\":null,\"line\":null}}");
            ExitCode::SUCCESS
        }
        Report::LineError(records, error) => {
            let line = records + 1;
            eprintln!("{{\"records\":{records},\"error\":\"{error}\",\"line\":{line}}}");
            ExitCode::from(65)
        }
        Report::ReadError(code, error) => {
            eprintln!("{{\"records\":0,\"error\":\"{error}\",\"line\":null}}");
            ExitCode::from(code)
        }
    }
}
