use crate::source::{self, ReadFailure, ReadResult, ReadScope};

trait Read {
    fn read(&mut self, key: u8) -> ReadResult;
}

struct Direct;

impl Read for Direct {
    fn read(&mut self, key: u8) -> ReadResult {
        source::read(key)
    }
}

impl Read for &mut ReadScope {
    fn read(&mut self, key: u8) -> ReadResult {
        source::read_scoped(key, self)
    }
}

struct Report<R>(R);

impl<R: Read> Report<R> {
    fn paired(&mut self, key: u8) -> ReadResult {
        let next = self.0.read(key)?;
        self.0.read(next)
    }

    fn export(&mut self, key: u8) -> ReadResult {
        match self.paired(key) {
            Err(ReadFailure::Missing) => self.0.read(0),
            other => other,
        }
    }
}

pub fn export(key: u8) -> ReadResult {
    Report(Direct).export(key)
}

pub fn scheduled(key: u8, scope: &mut ReadScope) -> ReadResult {
    Report(scope).export(key)
}

pub fn label(key: u8) -> u8 {
    key + 1
}

pub fn quick(key: u8) -> ReadResult {
    Direct.read(key)
}

pub fn unchecked_sample(key: u8) -> ReadResult {
    source::read(key)
}
