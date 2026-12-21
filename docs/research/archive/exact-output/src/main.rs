use sha2::{Digest, Sha256};
use std::{
    env, fs,
    fs::File,
    io::{Read, Write},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    process::ExitCode,
};
use tempfile::NamedTempFile;

const WAVE_LIMIT: u64 = 1 << 30;
const BLOCK: usize = 32768;
type Failure = (u8, &'static str);
fn io<T>(value: std::io::Result<T>) -> Result<T, Failure> {
    value.map_err(|_| (74, "io_error"))
}
fn bad(reason: &'static str) -> Failure {
    (65, reason)
}
fn require_regular(file: &File) -> Result<fs::Metadata, Failure> {
    let metadata = io(file.metadata())?;
    if !metadata.is_file() {
        return Err((74, "io_error"));
    }
    Ok(metadata)
}
fn create_wave(input: &Path, stage: &mut NamedTempFile) -> Result<(), Failure> {
    let mut source = io(File::open(input))?;
    let length = require_regular(&source)?.len();
    if length > WAVE_LIMIT - 44 {
        return Err(bad("limit_reached"));
    }
    if length % 4 != 0 {
        return Err(bad("partial_frame"));
    }
    let pcm_size = u32::try_from(length).unwrap();
    let rate: u32 = if env::var_os("CHECKED_WAVE_BAD_RATE").is_some() {
        48000
    } else {
        44100
    };
    let mut header = Vec::with_capacity(44);
    header.extend_from_slice(b"RIFF");
    header.extend_from_slice(&(36 + pcm_size).to_le_bytes());
    header.extend_from_slice(b"WAVEfmt ");
    header.extend_from_slice(&16u32.to_le_bytes());
    header.extend_from_slice(&1u16.to_le_bytes());
    header.extend_from_slice(&2u16.to_le_bytes());
    header.extend_from_slice(&rate.to_le_bytes());
    header.extend_from_slice(&(rate * 4).to_le_bytes());
    header.extend_from_slice(&[4, 0, 16, 0]);
    header.extend_from_slice(b"data");
    header.extend_from_slice(&pcm_size.to_le_bytes());
    io(stage.write_all(&header))?;
    let mut block = [0; BLOCK];
    let alter = env::var_os("CHECKED_WAVE_BAD_SAMPLES").is_some();
    let mut bytes_left = length;
    while bytes_left > 0 {
        let count = bytes_left.min(BLOCK as u64) as usize;
        io(source.read_exact(&mut block[..count]))?;
        if alter && bytes_left == length {
            block[..4].rotate_left(2);
        }
        io(stage.write_all(&block[..count]))?;
        bytes_left -= count as u64;
    }
    if io(source.read(&mut block[..1]))? != 0 {
        return Err(bad("input_size_mismatch"));
    }
    io(stage.flush())
}
fn digest_argument(value: &str) -> Result<[u8; 32], Failure> {
    if value.len() != 64 || !value.as_bytes().iter().all(u8::is_ascii_hexdigit) {
        return Err((64, "usage"));
    }
    let mut digest = [0u8; 32];
    for (index, output) in digest.iter_mut().enumerate() {
        *output =
            u8::from_str_radix(&value[2 * index..2 * index + 2], 16).map_err(|_| (64, "usage"))?;
    }
    Ok(digest)
}
fn validate(mut file: File, expected: &[u8; 32]) -> Result<(), Failure> {
    let mut hash = Sha256::new();
    let mut block = [0u8; BLOCK];
    loop {
        let bytes = io(file.read(&mut block))?;
        if bytes == 0 {
            break;
        }
        hash.update(&block[..bytes]);
    }
    let observed: [u8; 32] = hash.finalize().into();
    if &observed != expected {
        return Err(bad("sha256_mismatch"));
    }
    Ok(())
}
fn check_output(output: &Path, inputs: &[&Path]) -> Result<(), Failure> {
    let existing = match fs::symlink_metadata(output) {
        Ok(current) if current.is_file() => Some(current),
        Ok(_) => return Err(bad("output_not_regular")),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(_) => return Err((74, "io_error")),
    };
    for input in inputs {
        let source = io(fs::metadata(input))?;
        if existing
            .as_ref()
            .is_some_and(|current| current.dev() == source.dev() && current.ino() == source.ino())
        {
            return Err(bad("output_input_alias"));
        }
    }
    Ok(())
}
fn run() -> Result<(), Failure> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [input, approval, output] = args.as_slice() else {
        return Err((64, "usage"));
    };
    let input = Path::new(input);
    let expected = digest_argument(approval.to_str().ok_or((64, "usage"))?)?;
    let output = PathBuf::from(output);
    let parent = output
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut staged = io(NamedTempFile::new_in(parent))?;
    create_wave(input, &mut staged)?;
    // Close the producer's file handle and retain ownership of the candidate name.
    let staged = staged.into_temp_path();
    validate(io(File::open(&staged))?, &expected)?;
    check_output(&output, &[input])?;
    staged.persist(&output).map_err(|_| (74, "io_error"))?;
    Ok(())
}
fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err((code, error)) => {
            eprintln!("{{\"error\":\"{error}\"}}");
            ExitCode::from(code)
        }
    }
}
