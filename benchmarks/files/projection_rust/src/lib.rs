mod csv;
mod csv_cursor;
mod line_cursor;
mod member;
mod stl;
pub use csv::{CsvFailure, csv_cli};
pub use csv_cursor::CsvCursor;
pub use line_cursor::{LineCursor, paths};
pub use member::{MemberError, member};
pub use stl::{Problem as StlProblem, report_stl_result, scan as scan_stl};

use memchr::memchr;
use std::{
    fs::File,
    io::{self, BufRead, BufReader, Read},
    path::Path,
};
use tempfile::NamedTempFile;

pub const FILE_LIMIT: u64 = 1_073_741_824;
pub const LINE_LIMIT: usize = 1_048_576;
pub const WINDOW: usize = 131_072;

pub fn open_input(path: &Path) -> Result<File, FileError> {
    let input = File::open(path)?;
    let metadata = input.metadata()?;
    if !metadata.is_file() {
        return Err(FileError::Io);
    }
    if metadata.len() > FILE_LIMIT {
        return Err(FileError::Limit);
    }
    Ok(input)
}

pub fn prepare_output(path: &Path) -> io::Result<NamedTempFile> {
    let parent = path
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    NamedTempFile::new_in(parent)
}

pub enum FileError {
    Limit,
    Io,
}

impl FileError {
    pub fn diagnostic(self) -> (&'static str, u8) {
        match self {
            Self::Limit => ("limit_reached", 65),
            Self::Io => ("io_failed", 74),
        }
    }
}

impl From<io::Error> for FileError {
    fn from(_: io::Error) -> Self {
        Self::Io
    }
}

pub fn lines(
    input: File,
    mut visit: impl FnMut(&[u8], bool) -> io::Result<bool>,
) -> Result<(), FileError> {
    records(
        input,
        &mut (),
        |_, tail| Ok(memchr(b'\n', tail)),
        |_, row, newline| Ok(visit(row, newline)?),
    )
}

pub fn records<S, E: From<FileError> + From<io::Error>>(
    input: impl Read,
    state: &mut S,
    mut find: impl FnMut(&mut S, &[u8]) -> Result<Option<usize>, E>,
    mut visit: impl FnMut(&mut S, &[u8], bool) -> Result<bool, E>,
) -> Result<(), E> {
    let mut reader = BufReader::with_capacity(WINDOW, input);
    let mut read_bytes = 0;
    let mut pending = Vec::new();
    loop {
        let window = reader.fill_buf()?;
        if window.is_empty() {
            if !pending.is_empty() {
                visit(state, &pending, false)?;
            }
            return Ok(());
        }
        read_bytes += window.len() as u64;
        if read_bytes > FILE_LIMIT {
            return Err(FileError::Limit.into());
        }
        let mut tail = window;
        while !tail.is_empty() {
            let Some(length) = find(state, tail)? else {
                break;
            };
            if tail.get(length) != Some(&b'\n') {
                return Err(
                    io::Error::new(io::ErrorKind::InvalidData, "invalid record boundary").into(),
                );
            }
            if pending.len() + length > LINE_LIMIT {
                return Err(FileError::Limit.into());
            }
            let row = &tail[..length];
            if pending.is_empty() {
                if !visit(state, row, true)? {
                    return Ok(());
                }
            } else {
                pending.extend_from_slice(row);
                if !visit(state, &pending, true)? {
                    return Ok(());
                }
                pending.clear();
            };
            tail = &tail[length + 1..];
        }
        if pending.len() + tail.len() > LINE_LIMIT {
            return Err(FileError::Limit.into());
        }
        pending.extend_from_slice(tail);
        let consumed = window.len();
        reader.consume(consumed);
    }
}
