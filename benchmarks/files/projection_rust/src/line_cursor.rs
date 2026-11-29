//! Bounded borrowed rows shared by the independent Rust file controls.
use crate::{FILE_LIMIT, FileError, LINE_LIMIT, open_input};
use memchr::memchr;
use std::{
    ffi::OsStr,
    fs::File,
    io::{self, ErrorKind, Read},
    os::fd::AsFd,
    path::{Path, PathBuf},
};

const WINDOW: usize = 32 * 1024;

#[derive(Eq, PartialEq)]
pub struct Row<'a> {
    pub bytes: &'a [u8],
    pub terminated: bool,
}

pub struct LineCursor {
    input: File,
    window: Vec<u8>,
    pending: Vec<u8>,
    start: usize,
    end: usize,
    remaining: u64,
    finished: bool,
}

impl LineCursor {
    pub fn open(path: &Path) -> Result<Self, FileError> {
        Ok(Self::from_file(open_input(path)?))
    }

    pub fn open_stdin() -> Result<Self, FileError> {
        let descriptor = io::stdin().as_fd().try_clone_to_owned()?;
        Ok(Self::from_file(File::from(descriptor)))
    }

    fn from_file(input: File) -> Self {
        Self {
            input,
            window: vec![0; WINDOW],
            pending: Vec::new(),
            start: 0,
            end: 0,
            remaining: FILE_LIMIT,
            finished: false,
        }
    }

    pub fn with_window(mut self, capacity: usize) -> Self {
        assert!(capacity > 0);
        self.window.resize(capacity, 0);
        self
    }

    fn refill(&mut self) -> Result<(), FileError> {
        let requested = self.window.len().min((self.remaining + 1) as usize);
        self.end = loop {
            match self.input.read(&mut self.window[..requested]) {
                Err(error) if error.kind() == ErrorKind::Interrupted => continue,
                other => break other?,
            }
        };
        self.start = 0;
        self.remaining = self
            .remaining
            .checked_sub(self.end as u64)
            .ok_or(FileError::Limit)?;
        Ok(())
    }

    #[inline]
    pub fn next_row(&mut self) -> Result<Option<Row<'_>>, FileError> {
        if self.finished {
            return Ok(None);
        }
        self.pending.clear();
        loop {
            if self.start == self.end {
                self.refill()?;
                if self.end == 0 {
                    self.finished = true;
                    return Ok((!self.pending.is_empty()).then_some(Row {
                        bytes: &self.pending,
                        terminated: false,
                    }));
                }
            }
            let start = self.start;
            let delimiter = memchr(b'\n', &self.window[start..self.end]);
            let count = delimiter.unwrap_or(self.end - start);
            if self.pending.len() + count > LINE_LIMIT {
                return Err(FileError::Limit);
            }
            let fragment = start..start + count;
            self.start += count + usize::from(delimiter.is_some());
            if delimiter.is_some() && self.pending.is_empty() {
                return Ok(Some(Row {
                    bytes: &self.window[fragment],
                    terminated: true,
                }));
            }
            self.pending.extend_from_slice(&self.window[fragment]);
            if delimiter.is_some() {
                return Ok(Some(Row {
                    bytes: &self.pending,
                    terminated: true,
                }));
            }
        }
    }
}

pub fn paths<const N: usize>(help: &str) -> Result<[PathBuf; N], u8> {
    let mut arguments = std::env::args_os().skip(1).peekable();
    match arguments.peek().map(|argument| argument.as_os_str()) {
        Some(argument) if argument == OsStr::new("--help") => {
            arguments.next();
            if arguments.next().is_none() {
                print!("{help}");
                return Err(0);
            }
            eprint!("{help}");
            return Err(64);
        }
        Some(argument) if argument == OsStr::new("--") => {
            arguments.next();
        }
        _ => {}
    }
    arguments
        .map(PathBuf::from)
        .collect::<Vec<_>>()
        .try_into()
        .map_err(|_| {
            eprint!("{help}");
            64
        })
}
