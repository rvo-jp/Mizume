//! Conventional Rust implementation of the calendar preflight and verified replay.
use file_projection_rust::{CsvCursor, CsvFailure, open_input, records};
use memchr::{memchr, memchr3};
use std::{
    env,
    ffi::OsString,
    io::{self, BufWriter, Read, Seek, Write},
    path::Path,
    process::ExitCode,
};

const HELP: &str =
    "Usage: gtfs-calendar-check [--emit report|csv] INPUT\n       gtfs-calendar-check --help\n";
const COLUMNS: [&[u8]; 3] = [b"service_id", b"date", b"exception_type"];

struct Scan {
    cursor: CsvCursor,
    fields: [(usize, usize); 3],
    columns: [usize; 3],
    records: u64,
    syntax_error: Option<&'static str>,
    skip_to_newline: bool,
}

impl Scan {
    fn problem(&self, label: &'static str) -> CsvFailure {
        invalid(label, Some(self.records + 1))
    }

    fn find(&mut self, chunk: &[u8]) -> Result<Option<usize>, CsvFailure> {
        if self.skip_to_newline {
            return Ok(memchr(b'\n', chunk));
        }
        let fields = &mut self.fields;
        let error = &mut self.syntax_error;
        let boundary = self.cursor.find(
            chunk,
            |column, span| {
                if let Some(field) = fields.get_mut(column) {
                    *field = span;
                }
            },
            || {
                error.get_or_insert("nul_byte");
                true
            },
        );
        match boundary {
            Ok(end) => Ok(end),
            Err((at, label)) => {
                // UTF-8 is diagnosed before CSV syntax for the same record.
                error.get_or_insert(label);
                self.skip_to_newline = true;
                Ok(memchr(b'\n', &chunk[at..]).map(|offset| at + offset))
            }
        }
    }

    fn verify(&mut self, row: &[u8], terminated: bool) -> Result<(), CsvFailure> {
        std::str::from_utf8(row).map_err(|_| self.problem("invalid_utf8"))?;
        if let Some(label) = self.syntax_error {
            return Err(self.problem(label));
        }
        if !terminated {
            let fields = &mut self.fields;
            self.cursor
                .finish(row.len(), |column, span| {
                    if let Some(field) = fields.get_mut(column) {
                        *field = span;
                    }
                })
                .map_err(|label| self.problem(label))?;
        }
        if self.cursor.column + 1 != COLUMNS.len() {
            return Err(self.problem(if self.records == 0 {
                "invalid_columns"
            } else {
                "inconsistent_column_count"
            }));
        }
        let fields = self.fields.map(|(start, end)| {
            let raw = &row[start..end];
            if raw.len() >= 2 && raw.first() == Some(&b'"') && raw.last() == Some(&b'"') {
                &raw[1..raw.len() - 1]
            } else {
                raw
            }
        });
        if self.records == 0 {
            self.columns =
                header_positions(fields).ok_or_else(|| self.problem("invalid_columns"))?;
        } else {
            let [service, date, exception] = self.columns.map(|column| fields[column]);
            if service.is_empty() || memchr3(b'\t', b'\r', b'\n', service).is_some() {
                return Err(self.problem("invalid_service_id"));
            }
            if !valid_date(date) {
                return Err(self.problem("invalid_date"));
            }
            if !matches!(exception, b"1" | b"2") {
                return Err(self.problem("invalid_exception_type"));
            }
        }
        self.records += 1;
        self.cursor = CsvCursor::data();
        Ok(())
    }
}

fn invalid(label: &'static str, record: Option<u64>) -> CsvFailure {
    CsvFailure {
        code: 65,
        label,
        record,
    }
}

fn header_positions(fields: [&[u8]; 3]) -> Option<[usize; 3]> {
    let mut result = [None; 3];
    for (index, field) in fields.into_iter().enumerate() {
        let name = COLUMNS.iter().position(|&expected| field == expected)?;
        if result[name].replace(index).is_some() {
            return None;
        }
    }
    let [service, date, exception] = result;
    Some([service?, date?, exception?])
}

fn valid_date(bytes: &[u8]) -> bool {
    if bytes.len() != 8 || !bytes.iter().all(u8::is_ascii_digit) {
        return false;
    }
    let number = |part: &[u8]| {
        part.iter()
            .fold(0u32, |value, &digit| value * 10 + u32::from(digit - b'0'))
    };
    let year = number(&bytes[..4]);
    let month = number(&bytes[4..6]);
    let day = number(&bytes[6..]);
    let last = match month {
        2 if year.is_multiple_of(4) && (!year.is_multiple_of(100) || year.is_multiple_of(400)) => {
            29
        }
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        _ => return false,
    };
    year != 0 && day != 0 && day <= last
}

fn process(input: impl Read, replay: bool) -> Result<(), CsvFailure> {
    let mut spool = replay
        .then(|| tempfile::tempfile().map(|file| BufWriter::with_capacity(16_384, file)))
        .transpose()?;
    let mut scan = Scan {
        cursor: CsvCursor::header(),
        fields: [(0, 0); 3],
        columns: [0, 1, 2],
        records: 0,
        syntax_error: None,
        skip_to_newline: false,
    };
    records(input, &mut scan, Scan::find, |scan, row, terminated| {
        scan.verify(row, terminated)?;
        if let Some(spool) = spool.as_mut() {
            spool.write_all(row)?;
            if terminated {
                spool.write_all(b"\n")?;
            }
        }
        Ok(true)
    })?;
    if scan.records == 0 {
        return Err(invalid("missing_header", None));
    }
    let mut stdout = io::stdout().lock();
    if let Some(spool) = spool.as_mut() {
        spool.flush()?;
        spool.get_mut().rewind()?;
        io::copy(spool.get_mut(), &mut stdout)?;
    } else {
        writeln!(
            stdout,
            "{{\"records\":{},\"error\":null}}",
            scan.records - 1
        )?;
    }
    stdout.flush()?;
    Ok(())
}

fn arguments(args: &[OsString]) -> Option<(&Path, bool)> {
    let mut args = args.iter();
    let mut input = None;
    let mut options = true;
    let mut replay = None;
    while let Some(arg) = args.next() {
        if options && arg == "--" {
            options = false;
        } else if options && arg != "-" && arg.as_encoded_bytes().starts_with(b"-") {
            if arg != "--emit" || replay.is_some() {
                return None;
            }
            replay = Some(match args.next()?.to_str()? {
                "report" => false,
                "csv" => true,
                _ => return None,
            });
        } else if input.replace(Path::new(arg)).is_some() {
            return None;
        }
    }
    Some((input?, replay.unwrap_or_default()))
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--help" {
        print!("{HELP}");
        return ExitCode::SUCCESS;
    }
    let Some((path, replay)) = arguments(&args) else {
        eprint!("{HELP}");
        return ExitCode::from(64);
    };
    let result = if path == Path::new("-") {
        process(io::stdin().lock(), replay)
    } else {
        open_input(path)
            .map_err(CsvFailure::from)
            .and_then(|input| process(input, replay))
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let label = match (error.label, replay) {
                ("limit_reached", false) => "read_limit",
                ("io_failed", false) => "read_failed",
                (label, _) => label,
            };
            let record = error
                .record
                .map_or_else(|| "null".to_owned(), |record| record.to_string());
            eprintln!("{{\"error\":\"{label}\",\"record\":{record}}}");
            ExitCode::from(error.code)
        }
    }
}
