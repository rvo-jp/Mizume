use std::error::Error;
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::Path;

use tempfile::NamedTempFile;
use zip::{CompressionMethod, ZipWriter, write::SimpleFileOptions};

const BYTE_LIMIT: usize = 1 << 30;

struct Budget<W> {
    writer: W,
    remaining: usize,
}

impl<W: Write> Write for Budget<W> {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if bytes.len() > self.remaining {
            return Err(io::Error::other("archive byte limit exceeded"));
        }
        let written = self.writer.write(bytes)?;
        self.remaining -= written;
        Ok(written)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.writer.flush()
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let positional: Vec<_> = std::env::args_os().skip(1).collect();
    let [input, output, name] = positional.as_slice() else {
        return Err("expected INPUT OUTPUT NAME".into());
    };
    let name = name.to_str().ok_or("invalid UTF-8 file name")?;
    if name.is_empty()
        || name.len() > 128
        || matches!(name, "." | "..")
        || name
            .bytes()
            .any(|b| b.is_ascii_control() || matches!(b, b'/' | b'\\' | b':'))
    {
        return Err("invalid member name".into());
    }
    let mut input: Box<dyn Read> = if input == "-" {
        Box::new(io::stdin().lock())
    } else {
        Box::new(File::open(input)?)
    };
    let output = Path::new(output);
    let parent = output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temporary = NamedTempFile::new_in(parent)?;
    {
        let target = Budget {
            writer: temporary.as_file_mut(),
            remaining: BYTE_LIMIT,
        };
        let mut archive = ZipWriter::new_stream(target);
        archive.start_file(
            name,
            SimpleFileOptions::default().compression_method(CompressionMethod::Stored),
        )?;
        let mut window = [0; 32 * 1024];
        loop {
            let count = input.read(&mut window)?;
            if count == 0 {
                break;
            }
            archive.write_all(&window[..count])?;
        }
        let archive = archive.finish()?;
        drop(archive);
    }
    temporary.persist(output)?;
    Ok(())
}
