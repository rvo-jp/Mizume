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

const HELP: &str = "Usage: gtfs-calendar-check [--emit report|csv|standard] INPUT\n       gtfs-calendar-check --help\n";
const COLUMNS: [&[u8]; 3] = [b"service_id", b"date", b"exception_type"];

#[derive(Clone, Copy)]
enum Output {
    Report,
    Csv,
    Standard,
}

struct Scan<const STANDARD: bool> {
    cursor: CsvCursor,
    fields: [(usize, usize); 3],
    header_fields: Vec<(usize, usize)>,
    columns: [usize; 3],
    width: usize,
    records: u64,
    syntax_error: Option<&'static str>,
    skip_to_newline: bool,
}

impl<const STANDARD: bool> Scan<STANDARD> {
    fn problem(&self, label: &'static str) -> CsvFailure {
        invalid(label, Some(self.records + 1))
    }

    fn find(&mut self, chunk: &[u8]) -> Result<Option<usize>, CsvFailure> {
        if self.skip_to_newline {
            return Ok(memchr(b'\n', chunk));
        }
        let header = self.records == 0;
        let fields = &mut self.fields;
        let header_fields = &mut self.header_fields;
        let columns = self.columns;
        let error = &mut self.syntax_error;
        let boundary = self.cursor.find(
            chunk,
            |column, span| {
                record_span::<STANDARD>(fields, header_fields, columns, header, column, span)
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

    fn verify(&mut self, row: &[u8], terminated: bool) -> Result<[(usize, usize); 3], CsvFailure> {
        std::str::from_utf8(row).map_err(|_| self.problem("invalid_utf8"))?;
        if let Some(label) = self.syntax_error {
            return Err(self.problem(label));
        }
        let header = self.records == 0;
        if !terminated {
            let fields = &mut self.fields;
            let header_fields = &mut self.header_fields;
            let columns = self.columns;
            self.cursor
                .finish(row.len(), |column, span| {
                    record_span::<STANDARD>(fields, header_fields, columns, header, column, span);
                })
                .map_err(|label| self.problem(label))?;
        }
        let width = self.cursor.column + 1;
        let selected = if header {
            if width < COLUMNS.len() || !STANDARD && width != COLUMNS.len() {
                return Err(self.problem("invalid_columns"));
            }
            let fields = if STANDARD {
                self.header_fields.as_slice()
            } else {
                &self.fields
            };
            self.columns =
                header_positions(fields.iter().map(|&(start, end)| unquote(&row[start..end])))
                    .ok_or_else(|| self.problem("invalid_columns"))?;
            self.width = width;
            self.columns.map(|column| fields[column])
        } else {
            if width != self.width {
                return Err(self.problem("inconsistent_column_count"));
            }
            let spans = if STANDARD {
                self.fields
            } else {
                self.columns.map(|column| self.fields[column])
            };
            let [service, date, exception] = spans.map(|(start, end)| unquote(&row[start..end]));
            if service.is_empty() || memchr3(b'\t', b'\r', b'\n', service).is_some() {
                return Err(self.problem("invalid_service_id"));
            }
            if !valid_date(date) {
                return Err(self.problem("invalid_date"));
            }
            if !matches!(exception, b"1" | b"2") {
                return Err(self.problem("invalid_exception_type"));
            }
            spans
        };
        self.records += 1;
        self.cursor = CsvCursor::data();
        Ok(selected)
    }
}

fn record_span<const STANDARD: bool>(
    fields: &mut [(usize, usize); 3],
    header_fields: &mut Vec<(usize, usize)>,
    columns: [usize; 3],
    header: bool,
    column: usize,
    span: (usize, usize),
) {
    if STANDARD && header {
        header_fields.push(span);
        return;
    }
    let target = if STANDARD {
        columns.iter().position(|&wanted| column == wanted)
    } else {
        Some(column)
    };
    if let Some(field) = target.and_then(|index| fields.get_mut(index)) {
        *field = span;
    }
}

fn unquote(raw: &[u8]) -> &[u8] {
    if raw.len() >= 2 && raw.first() == Some(&b'"') && raw.last() == Some(&b'"') {
        &raw[1..raw.len() - 1]
    } else {
        raw
    }
}

fn invalid(label: &'static str, record: Option<u64>) -> CsvFailure {
    CsvFailure {
        code: 65,
        label,
        record,
    }
}

fn header_positions<'a>(fields: impl Iterator<Item = &'a [u8]>) -> Option<[usize; 3]> {
    let mut result = [None; 3];
    for (index, field) in fields.enumerate() {
        if let Some(name) = COLUMNS.iter().position(|&expected| field == expected)
            && result[name].replace(index).is_some()
        {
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

fn process<const STANDARD: bool>(input: impl Read, replay: bool) -> Result<(), CsvFailure> {
    let mut spool = replay
        .then(|| tempfile::tempfile().map(|file| BufWriter::with_capacity(16_384, file)))
        .transpose()?;
    let mut scan = Scan::<STANDARD> {
        cursor: CsvCursor::header(),
        fields: [(0, 0); 3],
        header_fields: Vec::new(),
        columns: [0, 1, 2],
        width: 0,
        records: 0,
        syntax_error: None,
        skip_to_newline: false,
    };
    records(
        input,
        &mut scan,
        Scan::<STANDARD>::find,
        |scan, row, terminated| {
            let selected = scan.verify(row, terminated)?;
            if let Some(spool) = spool.as_mut() {
                if STANDARD {
                    for (index, (start, end)) in selected.into_iter().enumerate() {
                        if index != 0 {
                            spool.write_all(b",")?;
                        }
                        spool.write_all(&row[start..end])?;
                    }
                } else {
                    spool.write_all(row)?;
                }
                if terminated {
                    spool.write_all(b"\n")?;
                }
            }
            Ok(true)
        },
    )?;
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

fn arguments(args: &[OsString]) -> Option<(&Path, Output)> {
    let mut args = args.iter();
    let mut input = None;
    let mut options = true;
    let mut output = None;
    while let Some(arg) = args.next() {
        if options && arg == "--" {
            options = false;
        } else if options && arg != "-" && arg.as_encoded_bytes().starts_with(b"-") {
            if arg != "--emit" || output.is_some() {
                return None;
            }
            output = Some(match args.next()?.to_str()? {
                "report" => Output::Report,
                "csv" => Output::Csv,
                "standard" => Output::Standard,
                _ => return None,
            });
        } else if input.replace(Path::new(arg)).is_some() {
            return None;
        }
    }
    Some((input?, output.unwrap_or(Output::Report)))
}

fn run(input: impl Read, output: Output) -> Result<(), CsvFailure> {
    match output {
        Output::Report => process::<false>(input, false),
        Output::Csv => process::<false>(input, true),
        Output::Standard => process::<true>(input, true),
    }
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--help" {
        print!("{HELP}");
        return ExitCode::SUCCESS;
    }
    let Some((path, output)) = arguments(&args) else {
        eprint!("{HELP}");
        return ExitCode::from(64);
    };
    let result = if path == Path::new("-") {
        run(io::stdin().lock(), output)
    } else {
        open_input(path)
            .map_err(CsvFailure::from)
            .and_then(|input| run(input, output))
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let label = match (error.label, output) {
                ("limit_reached", Output::Report) => "read_limit",
                ("io_failed", Output::Report) => "read_failed",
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
