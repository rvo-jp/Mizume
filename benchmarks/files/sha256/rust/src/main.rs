use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::{self, Read, Write};

const MAX_BYTES: u64 = 1 << 30;

fn hash(mut input: impl Read) -> io::Result<()> {
    let mut remaining = MAX_BYTES;
    let mut engine = Sha256::new();
    let mut buffer = [0; 32768];
    loop {
        let capacity = (remaining + 1).min(buffer.len() as u64) as usize;
        let read = input.read(&mut buffer[..capacity])?;
        if read == 0 {
            break;
        }
        if read as u64 > remaining {
            return Err(io::Error::other("read limit exceeded"));
        }
        remaining -= read as u64;
        engine.update(&buffer[..read]);
    }
    let hex_digits = b"0123456789abcdef";
    let mut line = [b'\n'; 65];
    for (pair, byte) in line[..64].chunks_exact_mut(2).zip(engine.finalize()) {
        pair[0] = hex_digits[(byte >> 4) as usize];
        pair[1] = hex_digits[(byte & 15) as usize];
    }
    let mut output = io::stdout().lock();
    output.write_all(&line)?;
    output.flush()?;
    Ok(())
}

fn main() -> io::Result<()> {
    let mut arguments = std::env::args_os().skip(1);
    let input = arguments
        .next()
        .ok_or_else(|| io::Error::other("expected INPUT"))?;
    if arguments.next().is_some() {
        return Err(io::Error::other("expected only INPUT"));
    }
    if input == "-" {
        hash(io::stdin().lock())
    } else {
        let input = File::open(input)?;
        let metadata = input.metadata()?;
        if !metadata.is_file() || metadata.len() > MAX_BYTES {
            return Err(io::Error::other(
                "invalid input file or read limit exceeded",
            ));
        }
        hash(input)
    }
}
