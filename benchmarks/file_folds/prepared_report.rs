//! Fixed report runner for the declaration-based Rust control.
mod lexer;

use std::env;
use std::ffi::OsString;
use std::fmt::Write as _;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;

const MAX_INPUT: u64 = 128 * 1024 * 1024;
const INPUT_BUFFER: usize = 4 * 1024 * 1024;
type Event = u16;

#[derive(Clone, Copy)]
enum Observer {
    Count(Event),
    LastStart(Event, Event),
    LastEnd(Event),
}

#[derive(Clone, Copy)]
struct Rule {
    observe: Observer,
    after: Event,
}

impl Rule {
    fn initial(self) -> i64 {
        match self.observe {
            Observer::Count(_) => 0,
            _ => -1,
        }
    }
}

include!("declared_rules.rs");

struct Report {
    seen: Event,
    start: [i64; 4],
    values: [i64; RULES.len()],
}

impl Report {
    fn new() -> Self {
        Self {
            seen: 0,
            start: [-1; 4],
            values: RULES.map(Rule::initial),
        }
    }

    fn observe(&mut self, events: Event, before: u64, after: u64) {
        for (index, start) in self.start.iter_mut().enumerate() {
            if events & (1 << index) != 0 {
                *start = before as i64;
            }
        }
        for (index, rule) in RULES.into_iter().enumerate() {
            if rule.after != 0 && self.seen & rule.after == 0 {
                continue;
            }
            match rule.observe {
                Observer::Count(event) if events & event != 0 => self.values[index] += 1,
                Observer::LastStart(event, start) if events & event != 0 => {
                    self.values[index] = self.start[start.trailing_zeros() as usize];
                }
                Observer::LastEnd(event) if events & event != 0 => {
                    self.values[index] = after as i64
                }
                _ => {}
            }
        }
        self.seen |= events;
    }
}

fn observe(path: &Path) -> Result<Report, u8> {
    let mut file = File::open(path).map_err(|_| 74u8)?;
    let metadata = file.metadata().map_err(|_| 74u8)?;
    if !metadata.is_file() {
        return Err(74);
    }
    if metadata.len() > MAX_INPUT {
        return Err(65);
    }
    let mut lexer = lexer::Lexer::default();
    let mut report = Report::new();
    let mut offset = 0u64;
    let mut buffer = vec![0; INPUT_BUFFER];
    loop {
        let length = file.read(&mut buffer).map_err(|_| 74u8)?;
        if length == 0 {
            break;
        }
        if offset + length as u64 > MAX_INPUT {
            return Err(65);
        }
        for &byte in &buffer[..length] {
            report.observe(lexer.next(byte), offset, offset + 1);
            offset += 1;
        }
    }
    let ending = lexer.finish().ok_or(65u8)?;
    report.observe(ending, offset, offset);
    Ok(report)
}

fn publish(path: &Path, content: &[u8]) -> Result<(), u8> {
    let output = path.file_name().ok_or(74u8)?;
    let mut name = OsString::from(".");
    name.push(output);
    name.push(format!(".{}.tmp", std::process::id()));
    let staging = path.with_file_name(name);
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&staging)
        .map_err(|_| 74u8)?;
    let result = file.write_all(content);
    drop(file);
    let result = result.and_then(|_| fs::rename(&staging, path));
    if result.is_err() {
        let _ = fs::remove_file(&staging);
        return Err(74);
    }
    Ok(())
}

fn run() -> Result<(), u8> {
    let mut args = env::args_os().skip(1);
    let (Some(input), Some(output), None) = (args.next(), args.next(), args.next()) else {
        return Err(64);
    };
    let data = observe(Path::new(&input))?;
    let mut text = String::new();
    for value in data.values.iter().take(FIELD_COUNT) {
        writeln!(text, "{value}").expect("writing to a string is infallible");
    }
    publish(Path::new(&output), text.as_bytes())
}

fn main() {
    if let Err(code) = run() {
        std::process::exit(code.into());
    }
}
