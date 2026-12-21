use std::{
    env, fs,
    fs::File,
    io::{BufReader, Read, Write},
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
fn u16_at(bytes: &[u8], start: usize) -> u16 {
    u16::from_le_bytes(bytes[start..start + 2].try_into().unwrap())
}
fn u32_at(bytes: &[u8], start: usize) -> u32 {
    u32::from_le_bytes(bytes[start..start + 4].try_into().unwrap())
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
fn validate(file: File, expected: &Path, maximum_peak: u32) -> Result<(), Failure> {
    let candidate_length = require_regular(&file)?.len();
    let mut wave = BufReader::new(file);
    let approved = io(File::open(expected))?;
    let approved_length = require_regular(&approved)?.len();
    let mut approved = BufReader::new(approved);
    let mut header = [0u8; 44];
    io(wave.read_exact(&mut header))?;
    let sound_length = u32_at(&header, 40) as u64;
    if &header[..4] != b"RIFF"
        || &header[8..16] != b"WAVEfmt "
        || u32_at(&header, 16) != 16
        || u16_at(&header, 20) != 1
        || &header[36..40] != b"data"
        || sound_length % 4 != 0
        || candidate_length != sound_length + 44
        || u32_at(&header, 4) as u64 != candidate_length - 8
    {
        return Err(bad("invalid_wave"));
    }
    if sound_length != approved_length {
        return Err(bad("source_mismatch"));
    }
    let mut pcm = [0u8; BLOCK];
    let mut staged = [0u8; BLOCK];
    let mut left = sound_length;
    let mut peak = 0;
    while left != 0 {
        let n = left.min(BLOCK as u64) as usize;
        io(wave.read_exact(&mut staged[..n]))?;
        io(approved.read_exact(&mut pcm[..n]))?;
        if pcm[..n] != staged[..n] {
            return Err(bad("source_mismatch"));
        }
        for pair in staged[..n].chunks_exact(2) {
            peak = peak.max(i16::from_le_bytes([pair[0], pair[1]]).unsigned_abs() as u32);
        }
        left -= n as u64;
    }
    if io(wave.read(&mut staged[..1]))? != 0 || io(approved.read(&mut pcm[..1]))? != 0 {
        return Err(bad("source_mismatch"));
    }
    if peak > maximum_peak {
        return Err(bad("peak_exceeded"));
    }
    if u16_at(&header, 22) != 2
        || u32_at(&header, 24) != 44100
        || u32_at(&header, 28) != 176400
        || u16_at(&header, 32) != 4
        || u16_at(&header, 34) != 16
    {
        return Err(bad("wave_geometry_mismatch"));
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
    let [input, approved, output, peak] = args.as_slice() else {
        return Err((64, "usage"));
    };
    let input = Path::new(input);
    let approved = Path::new(approved);
    let output = PathBuf::from(output);
    let limit = peak
        .to_str()
        .and_then(|value| value.parse().ok())
        .ok_or((64, "usage"))?;
    let parent = output
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut staged = io(NamedTempFile::new_in(parent))?;
    create_wave(input, &mut staged)?;
    // Close the producer's file handle and retain ownership of the candidate name.
    let staged = staged.into_temp_path();
    validate(io(File::open(&staged))?, approved, limit)?;
    check_output(&output, &[input, approved])?;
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
