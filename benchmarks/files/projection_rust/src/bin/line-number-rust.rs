use file_projection_rust::{FILE_LIMIT, FileError, LineCursor, paths, prepare_output};
use std::{
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

const HELP: &str = "Usage: line-number INPUT OUTPUT\n       line-number --help\n";

fn number(input: &Path, output: &Path) -> Result<(), FileError> {
    let mut input = LineCursor::open(input)?;
    let mut temporary = prepare_output(output)?;
    let mut writer = BufWriter::with_capacity(16 * 1024, temporary.as_file_mut());
    let mut remaining = 4 * FILE_LIMIT;
    let mut number = 0u64;
    let mut buffer = itoa::Buffer::new();
    while let Some(row) = input.next_row()? {
        number += 1;
        let prefix = buffer.format(number).as_bytes();
        let count = prefix.len() + 1 + row.bytes.len() + usize::from(row.terminated);
        remaining = remaining
            .checked_sub(count as u64)
            .ok_or(FileError::Limit)?;
        writer.write_all(prefix)?;
        writer.write_all(b"\t")?;
        writer.write_all(row.bytes)?;
        if row.terminated {
            writer.write_all(b"\n")?;
        }
    }
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok(())
}

fn main() -> ExitCode {
    let [input, output] = match paths(HELP) {
        Ok(paths) => paths,
        Err(status) => return status.into(),
    };
    match number(&input, &output) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let (label, status) = error.diagnostic();
            eprintln!("{{\"error\":\"{label}\"}}");
            status.into()
        }
    }
}
