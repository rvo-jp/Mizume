use file_projection_rust::{FILE_LIMIT, FileError, open_input};
use std::io::{self, BufReader, Read, Seek, SeekFrom};
use std::path::Path;
use std::process::ExitCode;

#[derive(Debug)]
struct Invalid(&'static str);

impl From<io::Error> for Invalid {
    fn from(_: io::Error) -> Self {
        Self("io_failed")
    }
}

impl From<FileError> for Invalid {
    fn from(error: FileError) -> Self {
        Self(error.diagnostic().0)
    }
}

#[derive(Default)]
struct Summary {
    channels: u16,
    sample_rate: u32,
    bits: u16,
    block_align: u16,
    frames: Option<u64>,
    chunks: u32,
}

fn exact<const N: usize>(input: &mut impl Read, reason: &'static str) -> Result<[u8; N], Invalid> {
    let mut bytes = [0; N];
    match input.read_exact(&mut bytes) {
        Ok(()) => Ok(bytes),
        Err(error) if error.kind() == io::ErrorKind::UnexpectedEof => Err(Invalid(reason)),
        Err(error) => Err(error.into()),
    }
}

fn pcm(input: &mut impl Read, summary: &mut Summary) -> Result<(), Invalid> {
    let fmt = exact::<16>(input, "truncated_fmt")?;
    let short = |position| u16::from_le_bytes(fmt[position..position + 2].try_into().unwrap());
    let word = |position| u32::from_le_bytes(fmt[position..position + 4].try_into().unwrap());
    let encoding = short(0);
    let channels = short(2);
    let rate = word(4);
    let byte_rate = word(8);
    let align = short(12);
    let bits = short(14);
    if encoding != 1 || !matches!(bits, 8 | 16 | 24 | 32) {
        return Err(Invalid("unsupported_pcm"));
    }
    if channels == 0
        || rate == 0
        || u32::from(align) != u32::from(channels) * u32::from(bits / 8)
        || u64::from(byte_rate) != u64::from(rate) * u64::from(align)
    {
        return Err(Invalid("invalid_pcm_layout"));
    }
    summary.channels = channels;
    summary.sample_rate = rate;
    summary.bits = bits;
    summary.block_align = align;
    Ok(())
}

fn scan<R: Read>(
    input: &mut R,
    mut discard: impl FnMut(&mut R, u64) -> Result<(), Invalid>,
) -> Result<Summary, Invalid> {
    let header = exact::<12>(input, "truncated_riff_header")?;
    if &header[..4] != b"RIFF" || &header[8..] != b"WAVE" {
        return Err(Invalid("unsupported_container"));
    }
    let declared = u64::from(u32::from_le_bytes(header[4..8].try_into().unwrap()));
    if !(4..=FILE_LIMIT - 8).contains(&declared) {
        return Err(Invalid("invalid_riff_size"));
    }
    let mut left = declared - 4;
    let mut summary = Summary::default();
    while left != 0 {
        if left < 8 {
            return Err(Invalid("invalid_riff_tail"));
        }
        let child = exact::<8>(input, "truncated_chunk_header")?;
        let length = u64::from(u32::from_le_bytes(child[4..].try_into().unwrap()));
        let pad = length & 1;
        let span = 8 + length + pad;
        if span > left {
            return Err(Invalid("chunk_outside_riff"));
        }
        let mut remaining = length;
        match &child[..4] {
            b"fmt " => {
                if summary.block_align != 0 {
                    return Err(Invalid("fmt_order"));
                }
                if length < 16 {
                    return Err(Invalid("short_fmt"));
                }
                pcm(input, &mut summary)?;
                remaining -= 16;
            }
            b"data" => {
                let align = u64::from(summary.block_align);
                if align == 0 || summary.frames.is_some() {
                    return Err(Invalid("data_order"));
                }
                if length % align != 0 {
                    return Err(Invalid("partial_pcm_frame"));
                }
                summary.frames = Some(length / align);
            }
            _ => {}
        }
        discard(input, remaining)?;
        if pad != 0 && exact::<1>(input, "missing_padding")?[0] != 0 {
            return Err(Invalid("nonzero_padding"));
        }
        summary.chunks += 1;
        left -= span;
    }
    if input.read(&mut [0])? != 0 {
        return Err(Invalid("trailing_bytes"));
    }
    if summary.block_align == 0 {
        return Err(Invalid("missing_fmt"));
    }
    if summary.frames.is_none() {
        return Err(Invalid("missing_data"));
    }
    Ok(summary)
}

fn read_all(input: impl Read) -> Result<Summary, Invalid> {
    let mut reader = BufReader::with_capacity(32768, input.take(FILE_LIMIT + 1));
    let mut window = [0; 32768];
    scan(&mut reader, |input, mut remaining| {
        while remaining != 0 {
            let count = usize::try_from(remaining.min(window.len() as u64)).unwrap();
            let read = input.read(&mut window[..count])?;
            if read == 0 {
                return Err(Invalid("truncated_payload"));
            }
            remaining -= read as u64;
        }
        Ok(())
    })
}

fn check(path: &Path, seek: bool) -> Result<Summary, Invalid> {
    if path.as_os_str() == "-" {
        return read_all(io::stdin().lock());
    }
    let file = open_input(path)?;
    if !seek {
        return read_all(file);
    }
    let physical = file.metadata()?.len();
    let mut input = BufReader::with_capacity(32768, file);
    scan(&mut input, |input, length| {
        let position = input.stream_position()?;
        if length > physical.saturating_sub(position) {
            return Err(Invalid("truncated_payload"));
        }
        input.seek(SeekFrom::Current(i64::try_from(length).unwrap()))?;
        Ok(())
    })
}

fn main() -> ExitCode {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let (path, seek) = match arguments.as_slice() {
        [path] => (Path::new(path), false),
        [flag, path] if flag == "--seek" && path != "-" => (Path::new(path), true),
        _ => return 64.into(),
    };
    match check(path, seek) {
        Ok(summary) => {
            println!(
                "{{\"channels\":{},\"sample_rate\":{},\"bits_per_sample\":{},\"block_align\":{},\"frames\":{},\"chunks\":{}}}",
                summary.channels,
                summary.sample_rate,
                summary.bits,
                summary.block_align,
                summary.frames.unwrap(),
                summary.chunks
            );
            ExitCode::SUCCESS
        }
        Err(Invalid(reason)) => {
            eprintln!("{{\"error\":\"{reason}\"}}");
            if reason == "io_failed" {
                74.into()
            } else {
                65.into()
            }
        }
    }
}
