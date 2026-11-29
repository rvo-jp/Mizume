use file_projection_rust::{FILE_LIMIT, FileError, LineCursor, paths, prepare_output};
use std::{
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

const HELP: &str = "Usage: line-mask INPUT MASK OUTPUT\n       line-mask --help\n";

enum Failure {
    File(FileError),
    Row(&'static str, u64),
}

impl From<FileError> for Failure {
    fn from(value: FileError) -> Self {
        Self::File(value)
    }
}

impl From<std::io::Error> for Failure {
    fn from(value: std::io::Error) -> Self {
        FileError::from(value).into()
    }
}

fn filter(input: &Path, mask: &Path, output: &Path) -> Result<(), Failure> {
    let mut input = LineCursor::open(input)?;
    let mut mask = LineCursor::open(mask)?;
    let mut temporary = prepare_output(output)?;
    let mut writer = BufWriter::with_capacity(16 * 1024, temporary.as_file_mut());
    let (mut kept, mut rows, mut written) = (0u64, 0u64, 0u64);
    loop {
        let original = input.next_row()?;
        let selected = mask.next_row()?;
        match (original, selected) {
            (None, None) => break,
            (None, Some(_)) => return Err(Failure::Row("mask_too_long", rows + 1)),
            (Some(_), None) => return Err(Failure::Row("mask_too_short", rows + 1)),
            (Some(original), Some(selected)) => {
                rows += 1;
                let flag = if selected.terminated {
                    selected.bytes.strip_suffix(b"\r").unwrap_or(selected.bytes)
                } else {
                    selected.bytes
                };
                match flag {
                    b"0" => {}
                    b"1" => {
                        written += original.bytes.len() as u64 + u64::from(original.terminated);
                        if written > FILE_LIMIT {
                            return Err(FileError::Limit.into());
                        }
                        writer.write_all(original.bytes)?;
                        if original.terminated {
                            writer.write_all(b"\n")?;
                        }
                        kept += 1;
                    }
                    _ => return Err(Failure::Row("invalid_mask", rows)),
                }
            }
        }
    }
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    println!("{{\"kept\":{kept},\"rows\":{rows}}}");
    Ok(())
}

fn main() -> ExitCode {
    let [input, mask, output] = match paths(HELP) {
        Ok(paths) => paths,
        Err(status) => return status.into(),
    };
    match filter(&input, &mask, &output) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure::File(error)) => {
            let (label, status) = error.diagnostic();
            eprintln!("{{\"error\":\"{label}\",\"line\":null}}");
            status.into()
        }
        Err(Failure::Row(label, row)) => {
            eprintln!("{{\"error\":\"{label}\",\"line\":{row}}}");
            65.into()
        }
    }
}
