use sha2::{Digest, Sha256};
use std::io::{self, Read, Write};

pub(crate) const HEX_LEN: usize = 64;
pub(crate) const SHA256_PATTERN: &str = "^[0-9a-f]{64}$";

pub(crate) fn is_sha256(value: &str) -> bool {
    value.len() == HEX_LEN
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

pub(crate) fn sha256_hex(bytes: impl AsRef<[u8]>) -> String {
    encode_sha256(Sha256::digest(bytes).into())
}

pub(crate) fn encode_sha256(bytes: [u8; 32]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut hex = String::with_capacity(HEX_LEN);
    for byte in bytes {
        hex.push(char::from(DIGITS[usize::from(byte >> 4)]));
        hex.push(char::from(DIGITS[usize::from(byte & 0xf)]));
    }
    hex
}

pub(crate) struct Sha256Io<T> {
    inner: T,
    digest: Sha256,
}

impl<T> Sha256Io<T> {
    pub(crate) fn new(inner: T) -> Self {
        Self {
            inner,
            digest: Sha256::new(),
        }
    }

    pub(crate) fn finish(self) -> [u8; 32] {
        self.digest.finalize().into()
    }
}

impl<T: Read> Read for Sha256Io<T> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let count = self.inner.read(buffer)?;
        self.digest.update(&buffer[..count]);
        Ok(count)
    }
}

impl<T: Write> Write for Sha256Io<T> {
    fn write(&mut self, buffer: &[u8]) -> io::Result<usize> {
        let count = self.inner.write(buffer)?;
        self.digest.update(&buffer[..count]);
        Ok(count)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.inner.flush()
    }
}

pub(crate) fn read_sha256_bytes(contents: impl Read) -> io::Result<[u8; 32]> {
    let mut digest = Sha256Io::new(contents);
    io::copy(&mut digest, &mut io::sink())?;
    Ok(digest.finish())
}

pub(crate) fn read_sha256(contents: impl Read) -> io::Result<String> {
    read_sha256_bytes(contents).map(encode_sha256)
}
