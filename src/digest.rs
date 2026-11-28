use sha2::{Digest, Sha256};
use std::io::{self, Read};

pub(crate) const HEX_LEN: usize = 64;
pub(crate) const SHA256_PATTERN: &str = "^[0-9a-f]{64}$";

pub(crate) fn is_sha256(value: &str) -> bool {
    value.len() == HEX_LEN
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

pub(crate) fn read_sha256(mut contents: impl Read) -> io::Result<String> {
    let mut digest = Sha256::new();
    io::copy(&mut contents, &mut digest)?;
    Ok(format!("{:x}", digest.finalize()))
}
