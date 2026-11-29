use std::fs::File;
use std::io::{self, Read, Write};
use std::path::Path;

const WINDOW: usize = 4 * 1024 * 1024;
const LIMIT: usize = 128 * 1024 * 1024;

type Report = (i64, i64, i64);

fn counts(text: &str) -> (usize, usize) {
    let points = text.chars().count();
    let supplementary = text.as_bytes().iter().filter(|&&byte| byte >= 0xf0).count();
    (points, points + supplementary)
}

fn inspect(input: &Path) -> Result<Report, i32> {
    let mut input = File::open(input).map_err(|_| 74)?;
    let info = input.metadata().map_err(|_| 74)?;
    if !info.is_file() {
        return Err(74);
    }
    if info.len() > LIMIT as u64 {
        return Err(65);
    }
    let mut bytes = vec![0; WINDOW];
    let (mut count, mut units) = (0, 0);
    let (mut consumed, mut pending, mut received) = (0, 0, 0);
    loop {
        let mut used = pending;
        let eof = loop {
            match input.read(&mut bytes[used..]) {
                Ok(0) => break true,
                Ok(read) => {
                    used += read;
                    received += read;
                }
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => return Err(74),
            }
            if received > LIMIT {
                return Err(65);
            }
            if used == WINDOW {
                break false;
            }
        };
        let valid = match std::str::from_utf8(&bytes[..used]) {
            Ok(text) => text,
            Err(error) if !eof && error.error_len().is_none() => {
                std::str::from_utf8(&bytes[..error.valid_up_to()]).expect("validated prefix")
            }
            Err(error) => return Ok((-1, -1, (consumed + error.valid_up_to()) as i64)),
        };
        let (points, width) = counts(valid);
        count += points;
        units += width;
        let length = valid.len();
        consumed += length;
        if eof {
            return Ok((count as i64, units as i64, -1));
        }
        pending = used - length;
        bytes.copy_within(length..used, 0);
    }
}

fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 3 {
        std::process::exit(64);
    }
    let (count, units, error) =
        inspect(Path::new(&args[1])).unwrap_or_else(|code| std::process::exit(code));
    let output =
        File::create(&args[2]).and_then(|mut file| writeln!(file, "{count}\n{units}\n{error}"));
    if output.is_err() {
        std::process::exit(74);
    }
}
