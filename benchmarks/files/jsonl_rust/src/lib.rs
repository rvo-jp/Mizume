mod member;
pub use member::{MemberError, member};

use memchr::memchr;
use std::{
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
};
use tempfile::NamedTempFile;

pub const FILE_LIMIT: u64 = 1_073_741_824;
const LINE_LIMIT: usize = 1_048_576;
const WINDOW: usize = 131_072;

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

impl From<io::Error> for FileError {
    fn from(_: io::Error) -> Self {
        Self::Io
    }
}

pub fn lines(
    input: File,
    mut visit: impl FnMut(&[u8], bool) -> io::Result<bool>,
) -> Result<(), FileError> {
    let mut reader = BufReader::with_capacity(WINDOW, input);
    let mut read_bytes = 0;
    let mut pending = Vec::new();
    loop {
        let window = reader.fill_buf()?;
        if window.is_empty() {
            if !pending.is_empty() {
                visit(&pending, false)?;
            }
            return Ok(());
        }
        read_bytes += window.len() as u64;
        if read_bytes > FILE_LIMIT {
            return Err(FileError::Limit);
        }
        let mut tail = window;
        while let Some(length) = memchr(b'\n', tail) {
            if pending.len() + length > LINE_LIMIT {
                return Err(FileError::Limit);
            }
            let row = &tail[..length];
            if pending.is_empty() {
                if !visit(row, true)? {
                    return Ok(());
                }
            } else {
                pending.extend_from_slice(row);
                if !visit(&pending, true)? {
                    return Ok(());
                }
                pending.clear();
            };
            tail = &tail[length + 1..];
        }
        if pending.len() + tail.len() > LINE_LIMIT {
            return Err(FileError::Limit);
        }
        pending.extend_from_slice(tail);
        let consumed = window.len();
        reader.consume(consumed);
    }
}
