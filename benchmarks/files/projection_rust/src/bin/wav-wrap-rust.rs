//! Streaming PCM to RIFF/WAVE using the standard library copy operation.
use file_projection_rust::{FILE_LIMIT, FileError, open_input, prepare_output};
use std::io::{self, BufReader, Read, Write};
use std::path::Path;
use std::process::ExitCode;

type Error = (&'static str, u8);
const IO_ERROR: Error = ("io_failed", 74);
const INVALID_FORMAT: Error = ("invalid_pcm_format", 65);
const MISMATCH: Error = ("input_size_mismatch", 65);

struct Pcm {
    channels: u16,
    rate: u32,
    bits: u16,
    align: u16,
    byte_rate: u32,
    length: u32,
}

impl Pcm {
    fn new(channels: u64, rate: u64, bits: u64, length: u64) -> Result<Self, Error> {
        if !(1..=2).contains(&channels)
            || !(1..=u64::from(u32::MAX)).contains(&rate)
            || !matches!(bits, 8 | 16 | 24 | 32)
            || length > FILE_LIMIT - 44
        {
            return Err(INVALID_FORMAT);
        }
        let align = channels * (bits / 8);
        let byte_rate = u32::try_from(rate * align).map_err(|_| INVALID_FORMAT)?;
        if length % align != 0 {
            return Err(("partial_frame", 65));
        }
        Ok(Self {
            channels: channels as u16,
            rate: rate as u32,
            bits: bits as u16,
            align: align as u16,
            byte_rate,
            length: length as u32,
        })
    }

    fn header(&self) -> [u8; 44] {
        let mut out =
            *b"RIFF\0\0\0\0WAVEfmt \x10\0\0\0\x01\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0data\0\0\0\0";
        out[4..8].copy_from_slice(&(36 + self.length + self.length % 2).to_le_bytes());
        out[22..24].copy_from_slice(&self.channels.to_le_bytes());
        out[24..28].copy_from_slice(&self.rate.to_le_bytes());
        out[28..32].copy_from_slice(&self.byte_rate.to_le_bytes());
        out[32..34].copy_from_slice(&self.align.to_le_bytes());
        out[34..36].copy_from_slice(&self.bits.to_le_bytes());
        out[40..44].copy_from_slice(&self.length.to_le_bytes());
        out
    }

    fn write(&self, mut input: impl Read, destination: &Path, buffered: bool) -> Result<(), Error> {
        let mut private = prepare_output(destination).map_err(|_| IO_ERROR)?;
        private.write_all(&self.header()).map_err(|_| IO_ERROR)?;
        let length = u64::from(self.length);
        let mut payload = input.by_ref().take(length);
        let copied = if buffered {
            io::copy(
                &mut BufReader::with_capacity(32768, payload),
                private.as_file_mut(),
            )
        } else {
            io::copy(&mut payload, private.as_file_mut())
        }
        .map_err(|_| IO_ERROR)?;
        let mut extra = [0; 1];
        if copied != length || input.read(&mut extra).map_err(|_| IO_ERROR)? != 0 {
            return Err(MISMATCH);
        }
        if self.length % 2 != 0 {
            private.write_all(&[0]).map_err(|_| IO_ERROR)?;
        }
        private
            .into_temp_path()
            .persist(destination)
            .map_err(|_| IO_ERROR)?;
        Ok(())
    }
}

fn main() -> ExitCode {
    let mut args: Vec<_> = std::env::args_os().skip(1).collect();
    let buffered = args.first().is_some_and(|value| value == "--buffered");
    if buffered {
        args.remove(0);
    }
    let usage = "Usage: wav-wrap-rust INPUT OUTPUT CHANNELS SAMPLE_RATE BITS_PER_SAMPLE DATA_BYTES";
    if args.len() == 1 && args[0] == "--help" {
        println!("{usage}");
        return ExitCode::SUCCESS;
    }
    let [input, output, channels, rate, bits, length] = args.as_slice() else {
        eprintln!("{usage}");
        return 64.into();
    };
    let parsed: Option<Vec<u64>> = [channels, rate, bits, length]
        .into_iter()
        .map(|value| {
            value
                .to_str()
                .filter(|text| text.bytes().all(|b| b.is_ascii_digit()))
                .and_then(|text| text.parse().ok())
        })
        .collect();
    let Some(numbers) = parsed else {
        eprintln!("{usage}");
        return 64.into();
    };
    let output = Path::new(output);
    let result = Pcm::new(numbers[0], numbers[1], numbers[2], numbers[3]).and_then(|pcm| {
        if input == "-" {
            return pcm.write(io::stdin().lock(), output, buffered);
        }
        let file = open_input(Path::new(input)).map_err(FileError::diagnostic)?;
        if file.metadata().map_err(|_| IO_ERROR)?.len() > FILE_LIMIT - 44 {
            return Err(("limit_reached", 65));
        }
        pcm.write(file, output, buffered)
    });
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err((error, code)) => {
            eprintln!("{{\"error\":\"{error}\"}}");
            code.into()
        }
    }
}
