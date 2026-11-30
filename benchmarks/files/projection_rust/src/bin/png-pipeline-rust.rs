use crc32fast::Hasher;
use file_projection_rust::{FILE_LIMIT, FileError, open_input, prepare_output};
use std::ffi::c_ulong;
use std::fs;
use std::io::{self, BufReader, Read, Seek, Write};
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

#[link(name = "z", kind = "static")]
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
    let mut input = BufReader::with_capacity(32768, input);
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

struct Limited<R> {
    input: R,
    remaining: u64,
    exceeded: bool,
}

impl<R: Read> Read for Limited<R> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        if buffer.is_empty() {
            return Ok(0);
        }
        let allowed = buffer.len().min(self.remaining as usize);
        if allowed == 0 {
            return if self.input.read(&mut buffer[..1])? == 0 {
                Ok(0)
            } else {
                self.exceeded = true;
                Err(io::ErrorKind::FileTooLarge.into())
            };
        }
        let count = self.input.read(&mut buffer[..allowed])?;
        self.remaining -= count as u64;
        Ok(count)
    }
}

struct StageAsRead<R, W> {
    input: R,
    output: W,
}

impl<R: Read, W: Write> Read for StageAsRead<R, W> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let count = self.input.read(buffer)?;
        self.output.write_all(&buffer[..count])?;
        Ok(count)
    }
}

fn report(summary: Summary) -> io::Result<()> {
    let Summary {
        chunks,
        idat_chunks,
        largest_payload,
    } = summary;
    let mut output = io::stdout().lock();
    writeln!(
        output,
        "{{\"chunks\":{chunks},\"idat_chunks\":{idat_chunks},\"largest_payload\":{largest_payload}}}"
    )?;
    output.flush()
}

fn export<C: Checksum>(
    input: impl Read,
    destination: &Path,
    two_pass: bool,
) -> Result<(), Problem> {
    let mut stage = prepare_output(destination)?;
    let summary = if two_pass {
        let mut input = input;
        let file = stage.as_file_mut();
        let count = io::copy(&mut input.by_ref().take(FILE_LIMIT), &mut *file)?;
        if count == FILE_LIMIT && input.read(&mut [0])? != 0 {
            return Err(Problem::Io(FileError::Limit));
        }
        file.rewind()?;
        scan::<C>(file)?
    } else {
        let mut input = Limited {
            input,
            remaining: FILE_LIMIT,
            exceeded: false,
        };
        let checked = scan::<C>(StageAsRead {
            input: &mut input,
            output: stage.as_file_mut(),
        });
        if input.exceeded {
            return Err(Problem::Io(FileError::Limit));
        }
        checked?
    };
    report(summary)?;
    stage.persist(destination).map_err(|error| error.error)?;
    Ok(())
}

fn run_export<C: Checksum>(
    source: &Path,
    destination: &Path,
    two_pass: bool,
) -> Result<(), Problem> {
    if source.as_os_str() == "-" {
        export::<C>(io::stdin().lock(), destination, two_pass)
    } else {
        export::<C>(
            open_input(source).map_err(Problem::Io)?,
            destination,
            two_pass,
        )
    }
}

// This control is for pinned, stable regular files. It lets the standard library
// select native snapshot/copy support before validating the staged candidate.
fn filesystem_copy(source: &Path, destination: &Path) -> Result<(), Problem> {
    let input = open_input(source).map_err(Problem::Io)?;
    let parent = destination
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let stage = tempfile::tempdir_in(parent)?;
    let staged_file = stage.path().join("checked.png");
    let input_length = input.metadata()?.len();
    if fs::copy(source, &staged_file)? != input_length {
        return Err(Problem::Io(FileError::Io));
    }
    report(scan::<ZlibChecksum>(
        open_input(&staged_file).map_err(Problem::Io)?,
    )?)?;
    fs::rename(staged_file, destination)?;
    Ok(())
}

fn main() -> ExitCode {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let [mode, source, destination] = arguments.as_slice() else {
        return 64.into();
    };
    let source = Path::new(source);
    let destination = Path::new(destination);
    let result = match mode.to_str() {
        Some("one-pass-zlib") => run_export::<ZlibChecksum>(source, destination, false),
        Some("stage-then-check-zlib") => run_export::<ZlibChecksum>(source, destination, true),
        Some("one-pass-crc32fast") => run_export::<Hasher>(source, destination, false),
        Some("filesystem-copy-zlib") => filesystem_copy(source, destination),
        _ => return 64.into(),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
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
