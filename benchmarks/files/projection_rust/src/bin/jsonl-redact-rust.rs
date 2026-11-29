use file_projection_rust::{FILE_LIMIT, FileError, lines, member, open_input, prepare_output};
use std::{
    env,
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

struct Failure {
    code: u8,
    error: &'static str,
    line: Option<u64>,
}

impl From<FileError> for Failure {
    fn from(error: FileError) -> Self {
        let (code, error) = match error {
            FileError::Limit => (65, "limit_reached"),
            FileError::Io => (74, "io_failed"),
        };
        Self {
            code,
            error,
            line: None,
        }
    }
}

fn redact(input: &Path, output: &Path, key: &str) -> Result<(u64, u64), Failure> {
    let input = open_input(input)?;
    let mut temporary = prepare_output(output).map_err(FileError::from)?;
    let mut writer = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let (mut masked, mut rows, mut written) = (0_u64, 0_u64, 0_u64);
    let mut failure = None;
    lines(input, |row, newline| {
        rows += 1;
        let value = match member(row, key) {
            Ok(value) => value,
            Err(error) => {
                failure = Some(Failure {
                    code: 65,
                    error: error.label(),
                    line: Some(rows),
                });
                return Ok(false);
            }
        };
        let mut length = row.len();
        if let Some(value) = value {
            length = length - value.len() + 4;
        }
        written += (length + usize::from(newline)) as u64;
        if written > FILE_LIMIT {
            failure = Some(FileError::Limit.into());
            return Ok(false);
        }
        if let Some(value) = value {
            let start = value.as_ptr().addr() - row.as_ptr().addr();
            writer.write_all(&row[..start])?;
            writer.write_all(b"null")?;
            writer.write_all(&row[start + value.len()..])?;
            masked += 1;
        } else {
            writer.write_all(row)?;
        }
        if newline {
            writer.write_all(b"\n")?;
        }
        Ok(true)
    })?;
    if let Some(failure) = failure {
        return Err(failure);
    }

    writer.flush().map_err(FileError::from)?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok((masked, rows))
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [input, output, key] = args.as_slice() else {
        return ExitCode::from(64);
    };
    let result = match key.to_str() {
        Some(key) => redact(Path::new(input), Path::new(output), key),
        None => Err(Failure {
            code: 64,
            error: "invalid_key_utf8",
            line: None,
        }),
    };
    match result {
        Ok((masked, rows)) => {
            println!("{{\"masked\":{masked},\"rows\":{rows}}}");
            ExitCode::SUCCESS
        }
        Err(Failure { code, error, line }) => {
            let line = line.map_or_else(|| "null".to_owned(), |value| value.to_string());
            eprintln!("{{\"error\":\"{error}\",\"line\":{line}}}");
            ExitCode::from(code)
        }
    }
}
