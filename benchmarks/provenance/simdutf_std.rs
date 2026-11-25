//! Independent scalar control using Rust's standard UTF-16 decoder and UTF-8 encoder.
use std::io::{self, BufRead, Write};

fn convert(input: &[u16], output: &mut [u8]) -> (&'static str, usize, usize) {
    let (mut consumed, mut written) = (0, 0);
    while let Some(&first) = input.get(consumed) {
        let (width, units) = match first {
            0..=0x7f => (1, 1),
            0x80..=0x7ff => (2, 1),
            0xd800..=0xdfff => (4, 2),
            _ => (3, 1),
        };
        if output.len() - written < width {
            return ("capacity", consumed, written);
        }
        // The measured API checks room for a whole character before validating a pair.
        let decoded = char::decode_utf16(input[consumed..].iter().copied().take(units));
        let Some(Ok(point)) = decoded.into_iter().next() else {
            return ("surrogate", consumed, written);
        };
        written += point.encode_utf8(&mut output[written..]).len();
        consumed += units;
    }
    ("complete", consumed, written)
}

fn main() -> io::Result<()> {
    let fault = match std::env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [] => false,
        [mode] if mode == "--utf16-consumption-fault" => true,
        _ => return Err(io::Error::new(io::ErrorKind::InvalidInput, "unknown mode")),
    };
    let mut report = io::BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let line = line?;
        let fields: Vec<_> = line.split('\t').collect();
        let [label, capacity, packed] = fields.as_slice() else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid fixture",
            ));
        };
        let capacity: usize = capacity.parse().unwrap();
        let units: Vec<_> = packed
            .as_bytes()
            .chunks_exact(4)
            .map(|encoded| {
                let byte =
                    |part| u8::from_str_radix(std::str::from_utf8(part).unwrap(), 16).unwrap();
                u16::from_le_bytes([byte(&encoded[..2]), byte(&encoded[2..])])
            })
            .collect();
        assert_eq!(units.len() * 4, packed.len());
        let mut output = vec![0xa5; capacity];
        let (reason, mut consumed, written) = convert(&units, &mut output);
        let legacy = if reason == "surrogate" { 0 } else { written };
        if fault && reason == "surrogate" {
            consumed += 1;
        }
        assert!(output[written..].iter().all(|&b| b == 0xa5));
        write!(
            report,
            "{label}\t{capacity}\t{reason}\t{consumed}\t{written}\t{legacy}\t"
        )?;
        for byte in &output[..written] {
            write!(report, "{byte:02x}")?;
        }
        writeln!(report)?;
    }
    report.flush()
}
