use file_projection_rust::{FileError, lines, member, open_input, prepare_output};
use std::{
    env,
    ffi::OsStr,
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

const HELP: &str = "Usage: jsonl-get INPUT OUTPUT KEY\n       jsonl-get --help\n";

fn extract(input: &Path, output: &Path, key: Option<&str>) -> Result<(u64, u64), FileError> {
    let input = open_input(input)?;
    let mut temporary = prepare_output(output)?;
    let mut writer = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut extracted = 0;
    let mut skipped = 0;
    lines(input, |row, newline| {
        if let Some(value) = key.and_then(|key| member(row, key).ok().flatten()) {
            writer.write_all(value.as_bytes())?;
            if newline {
                writer.write_all(b"\n")?;
            }
            extracted += 1;
        } else {
            skipped += 1;
        }
        Ok(true)
    })?;
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok((extracted, skipped))
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let (input, output, key) = match args.as_slice() {
        [flag] if flag == OsStr::new("--help") => {
            print!("{HELP}");
            return ExitCode::SUCCESS;
        }
        [input, output, key]
            if [input, output, key]
                .iter()
                .all(|arg| !arg.as_encoded_bytes().starts_with(b"-")) =>
        {
            (input, output, key)
        }
        [delimiter, input, output, key] if delimiter == OsStr::new("--") => (input, output, key),
        _ => {
            eprint!("{HELP}");
            return ExitCode::from(64);
        }
    };
    match extract(Path::new(input), Path::new(output), key.to_str()) {
        Ok((extracted, skipped)) => {
            println!("{{\"extracted\":{extracted},\"skipped\":{skipped},\"error\":null}}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            let (code, label) = match error {
                FileError::Limit => (65, "limit_reached"),
                FileError::Io => (74, "io_failed"),
            };
            eprintln!("{{\"extracted\":0,\"skipped\":0,\"error\":\"{label}\"}}");
            ExitCode::from(code)
        }
    }
}
