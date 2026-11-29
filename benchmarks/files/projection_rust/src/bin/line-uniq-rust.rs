use file_projection_rust::{FILE_LIMIT, FileError, LineCursor, WINDOW, prepare_output};
use std::{
    env::args_os,
    ffi::OsStr,
    io::{self, BufWriter, Seek, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};

const HELP: &str = "Usage: line-uniq [--key exact|trimmed] INPUT OUTPUT\n       line-uniq --help\n";

fn arguments() -> Result<([PathBuf; 2], bool), u8> {
    let args: Vec<_> = args_os().skip(1).collect();
    if args.as_slice() == [OsStr::new("--help")] {
        print!("{HELP}");
        return Err(0);
    }

    let mut paths = Vec::new();
    let mut mode = None;
    let mut options = true;
    let mut remaining = args.into_iter();
    while let Some(arg) = remaining.next() {
        if options && arg == "--" {
            options = false;
        } else if options && arg.as_encoded_bytes().starts_with(b"-") && arg != "-" {
            let selected = match remaining.next().as_deref() {
                Some(value) if arg == "--key" && mode.is_none() && value == "exact" => false,
                Some(value) if arg == "--key" && mode.is_none() && value == "trimmed" => true,
                _ => return Err(64),
            };
            mode = Some(selected);
        } else {
            paths.push(PathBuf::from(arg));
        }
    }
    Ok((paths.try_into().map_err(|_| 64u8)?, mode.unwrap_or(false)))
}

fn trim_key(row: &[u8]) -> &[u8] {
    let keep = |&byte: &u8| byte != b' ' && byte != b'\t';
    let Some(start) = row.iter().position(keep) else {
        return &[];
    };
    let end = row.iter().rposition(keep).expect("a non-space byte exists") + 1;
    &row[start..end]
}

fn filter(mut source: LineCursor, output: &mut impl Write, trimmed: bool) -> Result<(), FileError> {
    let mut previous = Vec::new();
    let mut have_previous = false;
    let mut remaining = FILE_LIMIT;
    let mut writer = BufWriter::with_capacity(16 * 1024, output);
    while let Some(row) = source.next_row()? {
        let key = if trimmed {
            trim_key(row.bytes)
        } else {
            row.bytes
        };
        if have_previous && previous == key {
            continue;
        }
        remaining = remaining
            .checked_sub((row.bytes.len() + usize::from(row.terminated)) as u64)
            .ok_or(FileError::Limit)?;
        writer.write_all(row.bytes)?;
        if row.terminated {
            writer.write_all(b"\n")?;
        }
        previous.clear();
        previous.extend_from_slice(key);
        have_previous = true;
    }
    writer.flush()?;
    Ok(())
}

fn unique(input: &Path, output: &Path, trimmed: bool) -> Result<(), FileError> {
    let source = if input.as_os_str() == "-" {
        LineCursor::open_stdin()?
    } else {
        LineCursor::open(input)?
    }
    .with_window(WINDOW);
    if output.as_os_str() == "-" {
        let mut spool = tempfile::tempfile()?;
        filter(source, &mut spool, trimmed)?;
        spool.rewind()?;
        io::copy(&mut spool, &mut io::stdout().lock())?;
    } else {
        let mut temporary = prepare_output(output)?;
        filter(source, temporary.as_file_mut(), trimmed)?;
        temporary.persist(output).map_err(|_| FileError::Io)?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let ([input, output], trimmed) = match arguments() {
        Ok(options) => options,
        Err(status) => {
            if status != 0 {
                eprint!("{HELP}");
            }
            return status.into();
        }
    };
    match unique(&input, &output, trimmed) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let (label, status) = error.diagnostic();
            eprintln!("{{\"error\":\"{label}\"}}");
            status.into()
        }
    }
}
