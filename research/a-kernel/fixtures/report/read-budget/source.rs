use std::cell::RefCell;

#[derive(Debug, Eq, PartialEq)]
pub enum ReadFailure {
    Missing,
    Exhausted,
}

pub type ReadResult = Result<u8, ReadFailure>;

thread_local! {
    static READS: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

pub fn take_reads() -> Vec<u8> {
    READS.with(|reads| std::mem::take(&mut *reads.borrow_mut()))
}

pub(crate) fn read(key: u8) -> ReadResult {
    READS.with(|reads| reads.borrow_mut().push(key));
    match key {
        0 => Ok(1),
        1 => Ok(7),
        _ => Err(ReadFailure::Missing),
    }
}

pub enum Charge {
    Attempt,
    Success,
}

pub struct ReadScope {
    remaining: Option<u8>,
    charge: Charge,
}

impl ReadScope {
    pub fn metered(limit: u8, charge: Charge) -> Self {
        Self {
            remaining: Some(limit),
            charge,
        }
    }

    pub(crate) fn unmetered() -> Self {
        Self {
            remaining: None,
            charge: Charge::Attempt,
        }
    }
}

pub(crate) fn read_scoped(key: u8, scope: &mut ReadScope) -> ReadResult {
    let Some(remaining) = scope.remaining.as_mut() else {
        return read(key);
    };
    if *remaining == 0 {
        return Err(ReadFailure::Exhausted);
    }
    if matches!(scope.charge, Charge::Attempt) {
        *remaining -= 1;
        return read(key);
    }

    let result = read(key);
    if result.is_ok() {
        *remaining -= 1;
    }
    result
}
