fn fetch(key: u8) -> crate::source::ReadResult {
    crate::source::read(key)
}

fn paired(key: u8) -> crate::source::ReadResult {
    self::fetch(self::fetch(key)?)
}

pub fn export(key: u8) -> crate::source::ReadResult {
    match self::paired(key) {
        Err(crate::source::ReadFailure::Missing) => self::fetch(0),
        other => other,
    }
}

pub fn scheduled(key: u8) -> crate::source::ReadResult {
    self::export(key)
}

pub fn label(key: u8) -> u8 {
    key + 1
}

pub fn quick(key: u8) -> crate::source::ReadResult {
    self::fetch(key)
}

pub fn unchecked_sample(key: u8) -> crate::source::ReadResult {
    crate::source::read(key)
}
