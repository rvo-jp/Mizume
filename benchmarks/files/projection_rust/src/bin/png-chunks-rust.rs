use crc32fast::Hasher;
use file_projection_rust::{FILE_LIMIT, FileError, open_input};
use std::ffi::c_ulong;
use std::io::{self, BufReader, Read};
use std::path::Path;
use std::process::ExitCode;

const SIGNATURE: [u8; 8] = [137, 80, 78, 71, 13, 10, 26, 10];

enum Problem {
    Invalid(&'static str, Option<u64>),
    Io(FileError),
}

impl From<io::Error> for Problem {
    fn from(_: io::Error) -> Self {
        Self::Io(FileError::Io)
    }
}

#[derive(Default)]
struct Summary {
    chunks: u64,
    idat_chunks: u64,
    largest_payload: u32,
}

const fn make_crc_table() -> [u32; 256] {
    let mut table = [0; 256];
    let mut index = 0;
    while index < 256 {
        let mut value = index as u32;
        let mut bit = 0;
        while bit < 8 {
            let polynomial = if value & 1 == 0 { 0 } else { 0xedb88320 };
            value = (value >> 1) ^ polynomial;
            bit += 1;
        }
        table[index] = value;
        index += 1;
    }
    table
}

trait Checksum: Default {
    fn update(&mut self, bytes: &[u8]);
    fn finish(self) -> u32;
}

impl Checksum for Hasher {
    fn update(&mut self, bytes: &[u8]) {
        Hasher::update(self, bytes);
    }
    fn finish(self) -> u32 {
        self.finalize()
    }
}

#[link(name = "z")]
unsafe extern "C" {
    fn crc32_z(seed: c_ulong, bytes: *const u8, length: usize) -> c_ulong;
}

#[derive(Default)]
struct ZlibChecksum(u32);

impl Checksum for ZlibChecksum {
    fn update(&mut self, bytes: &[u8]) {
        if !bytes.is_empty() {
            // The checksum reads the full borrowed slice synchronously.
            self.0 = unsafe { crc32_z(self.0.into(), bytes.as_ptr(), bytes.len()) } as u32;
        }
    }

    fn finish(self) -> u32 {
        self.0
    }
}

struct TableChecksum(u32);

impl Default for TableChecksum {
    fn default() -> Self {
        Self(u32::MAX)
    }
}

impl Checksum for TableChecksum {
    fn update(&mut self, bytes: &[u8]) {
        const TABLE: [u32; 256] = make_crc_table();
        for &byte in bytes {
            self.0 = (self.0 >> 8) ^ TABLE[usize::from((self.0 as u8) ^ byte)];
        }
    }
    fn finish(self) -> u32 {
        !self.0
    }
}

fn required<const N: usize>(
    reader: &mut impl Read,
    reason: &'static str,
    chunk: Option<u64>,
) -> Result<[u8; N], Problem> {
    let mut bytes = [0; N];
    match reader.read_exact(&mut bytes) {
        Ok(()) => Ok(bytes),
        Err(error) if error.kind() == io::ErrorKind::UnexpectedEof => {
            Err(Problem::Invalid(reason, chunk))
        }
        Err(error) => Err(error.into()),
    }
}

fn scan<C: Checksum>(input: impl Read) -> Result<Summary, Problem> {
    let mut input = BufReader::with_capacity(32768, input.take(FILE_LIMIT + 1));
    let mut summary = Summary::default();
    let mut after_image = false;
    let mut palette_seen = false;
    let mut buffer = [0; 32768];

    if required::<8>(&mut input, "truncated_signature", None)? != SIGNATURE {
        return Err(Problem::Invalid("invalid_signature", None));
    }
    loop {
        let ordinal = Some(summary.chunks + 1);
        let reject = |reason| Problem::Invalid(reason, ordinal);
        let mut word = [0u8; 4];
        if input.read(&mut word[..1])? == 0 {
            return Err(reject("missing_iend"));
        }
        word[1..].copy_from_slice(&required::<3>(&mut input, "truncated_length", ordinal)?);
        let length = u32::from_be_bytes(word);
        if length > 0x7fffffff {
            return Err(reject("invalid_length"));
        }
        let kind = required::<4>(&mut input, "truncated_type", ordinal)?;
        let valid_type = kind.iter().all(u8::is_ascii_alphabetic) && kind[2].is_ascii_uppercase();
        if !valid_type {
            return Err(reject("invalid_type"));
        }
        if (summary.chunks == 0) != (&kind == b"IHDR") {
            return Err(reject("ihdr_order"));
        }
        match &kind {
            b"IHDR" if length != 13 => return Err(reject("ihdr_length")),
            b"PLTE" if palette_seen || summary.idat_chunks != 0 => {
                return Err(reject("plte_order"));
            }
            b"IDAT" if after_image => return Err(reject("idat_order")),
            b"IEND" if length != 0 || summary.idat_chunks == 0 => {
                return Err(reject("invalid_iend"));
            }
            b"IHDR" | b"PLTE" | b"IDAT" | b"IEND" => {}
            _ if kind[0].is_ascii_uppercase() => return Err(reject("unknown_critical_chunk")),
            _ => {}
        }

        let mut remaining = length as usize;
        let mut crc = C::default();
        crc.update(&kind);
        while remaining != 0 {
            let read_max = remaining.min(buffer.len());
            let count = input.read(&mut buffer[..read_max])?;
            if count == 0 {
                return Err(reject("truncated_payload"));
            }
            remaining -= count;
            crc.update(&buffer[..count]);
        }
        let recorded = u32::from_be_bytes(required::<4>(&mut input, "truncated_crc", ordinal)?);
        if recorded != crc.finish() {
            return Err(reject("crc_mismatch"));
        }

        summary.chunks += 1;
        summary.largest_payload = summary.largest_payload.max(length);
        if &kind == b"IDAT" {
            summary.idat_chunks += 1;
        } else if summary.idat_chunks != 0 {
            after_image = true;
        }
        if &kind == b"PLTE" {
            palette_seen = true;
        }
        if &kind == b"IEND" {
            return if input.read(&mut buffer[..1])? == 0 {
                Ok(summary)
            } else {
                Err(reject("trailing_bytes"))
            };
        }
    }
}

fn check<C: Checksum>(path: &Path) -> Result<Summary, Problem> {
    if path.as_os_str() == "-" {
        scan::<C>(io::stdin().lock())
    } else {
        scan::<C>(open_input(path).map_err(Problem::Io)?)
    }
}

fn main() -> ExitCode {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let result = match arguments.as_slice() {
        [path] => check::<Hasher>(Path::new(path)),
        [option, path] if option == "--table" => check::<TableChecksum>(Path::new(path)),
        [option, path] if option == "--zlib" => check::<ZlibChecksum>(Path::new(path)),
        _ => return 64.into(),
    };
    match result {
        Ok(summary) => {
            let Summary {
                chunks,
                idat_chunks,
                largest_payload,
            } = summary;
            println!(
                "{{\"chunks\":{chunks},\"idat_chunks\":{idat_chunks},\"largest_payload\":{largest_payload}}}"
            );
            ExitCode::SUCCESS
        }
        Err(Problem::Invalid(reason, chunk)) => {
            let chunk = chunk.map_or_else(|| "null".to_owned(), |chunk| chunk.to_string());
            eprintln!("{{\"error\":\"{reason}\",\"chunk\":{chunk}}}");
            65.into()
        }
        Err(Problem::Io(error)) => {
            let (diagnostic, code) = error.diagnostic();
            eprintln!("{{\"error\":\"{diagnostic}\"}}");
            code.into()
        }
    }
}
