use memchr::memchr;
use serde::de::IgnoredAny;
use std::{
    env,
    ffi::OsStr,
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
    process::ExitCode,
};

const FILE_LIMIT: u64 = 1_073_741_824;
const LINE_LIMIT: usize = 1_048_576;
const WINDOW: usize = 131_072;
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

fn scan(path: &Path) -> io::Result<Report> {
    let input = File::open(path)?;
    let metadata = input.metadata()?;
    if !metadata.is_file() {
        return Ok(Report::ReadError(74, "read_failed"));
    }
    if metadata.len() > FILE_LIMIT {
        return Ok(Report::ReadError(65, "read_limit"));
    }
    let mut reader = BufReader::with_capacity(WINDOW, input);
    let mut read_bytes = 0;
    let mut pending = Vec::new();
    let mut records = 0;
    loop {
        let window = reader.fill_buf()?;
        if window.is_empty() {
            if !pending.is_empty() {
                if let Err(error) = validate(&pending) {
                    return Ok(Report::LineError(records, error));
                }
                records += 1;
            }
            return Ok(Report::Success(records));
        }
        read_bytes += window.len() as u64;
        if read_bytes > FILE_LIMIT {
            return Ok(Report::ReadError(65, "read_limit"));
        }
        let mut tail = window;
        while let Some(length) = memchr(b'\n', tail) {
            if pending.len() + length > LINE_LIMIT {
                return Ok(Report::ReadError(65, "read_limit"));
            }
            let line = &tail[..length];
            let result = if pending.is_empty() {
                validate(line)
            } else {
                pending.extend_from_slice(line);
                let result = validate(&pending);
                pending.clear();
                result
            };
            if let Err(error) = result {
                return Ok(Report::LineError(records, error));
            }
            records += 1;
            tail = &tail[length + 1..];
        }
        if pending.len() + tail.len() > LINE_LIMIT {
            return Ok(Report::ReadError(65, "read_limit"));
        }
        pending.extend_from_slice(tail);
        let consumed = window.len();
        reader.consume(consumed);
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
    match scan(Path::new(path)).unwrap_or(Report::ReadError(74, "read_failed")) {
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
