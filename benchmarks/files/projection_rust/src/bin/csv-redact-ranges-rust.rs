//! Locate CSV fields without decoding or copying the data values.
use csv_core::{ReadFieldResult, Reader};
use file_projection_rust::{
    CsvFailure, FILE_LIMIT, FileError, csv_cli, open_input, prepare_output, records,
};
use memchr::{memchr2, memchr3};
use std::{
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

#[derive(Clone, Copy)]
enum Mode {
    Start,
    Bare,
    Quoted,
    AfterQuote,
    CarriageReturn,
    Bom(usize),
}

struct Cursor {
    mode: Mode,
    scanned: usize,
    column: usize,
    field_start: usize,
    span: (usize, usize),
    data_start: usize,
    data_end: usize,
}

impl Cursor {
    fn new(mode: Mode) -> Self {
        Self {
            mode,
            scanned: 0,
            column: 0,
            field_start: 0,
            span: (0, 0),
            data_start: 0,
            data_end: 0,
        }
    }

    fn finish_field(&mut self, selected: Option<usize>, end: usize) {
        if selected == Some(self.column) {
            self.span = (self.field_start, end);
        }
    }

    fn find(
        &mut self,
        chunk: &[u8],
        selected: Option<usize>,
    ) -> Result<Option<usize>, &'static str> {
        let mut at = 0;
        while at < chunk.len() {
            let rest = &chunk[at..];
            at += match self.mode {
                Mode::Quoted => memchr2(b'"', 0, rest).unwrap_or(rest.len()),
                Mode::Bare => {
                    let ending = memchr3(b',', b'\r', b'\n', rest).unwrap_or(rest.len());
                    memchr2(b'"', 0, &rest[..ending]).unwrap_or(ending)
                }
                _ => 0,
            };
            let Some(&byte) = chunk.get(at) else { break };
            let position = self.scanned + at;
            if let Mode::Bom(seen) = self.mode {
                if b"\xef\xbb\xbf"[seen] == byte {
                    if seen == 2 {
                        self.mode = Mode::Start;
                        self.data_start = 3;
                        self.field_start = 3;
                    } else {
                        self.mode = Mode::Bom(seen + 1);
                    }
                    at += 1;
                    continue;
                }
                self.mode = if seen == 0 { Mode::Start } else { Mode::Bare };
            }
            if matches!(self.mode, Mode::CarriageReturn) {
                if byte != b'\n' {
                    return Err("bare_carriage_return");
                }
                self.data_end = position - 1;
                self.finish_field(selected, self.data_end);
                return Ok(Some(at));
            }
            if byte == 0 {
                return Err("nul_byte");
            }
            match (self.mode, byte) {
                (Mode::Quoted, b'"') => self.mode = Mode::AfterQuote,
                (Mode::Quoted, _) => {}
                (_, b',') => {
                    self.finish_field(selected, position);
                    self.field_start = position + 1;
                    self.column += 1;
                    self.mode = Mode::Start;
                }
                (_, b'\n') => {
                    self.data_end = position;
                    self.finish_field(selected, position);
                    return Ok(Some(at));
                }
                (_, b'\r') => self.mode = Mode::CarriageReturn,
                (Mode::Start | Mode::AfterQuote, b'"') => self.mode = Mode::Quoted,
                (Mode::Bare, b'"') => return Err("quote_in_unquoted_field"),
                (Mode::AfterQuote, _) => return Err("unexpected_byte_after_quote"),
                _ => self.mode = Mode::Bare,
            }
            at += 1;
        }
        self.scanned += chunk.len();
        Ok(None)
    }
}

fn header_column(mut row: &[u8], key: &[u8]) -> Result<usize, &'static str> {
    if row.is_empty() {
        return if key.is_empty() {
            Ok(0)
        } else {
            Err("missing_column")
        };
    }
    let mut parser = Reader::new();
    let mut decoded = [0; 16_384];
    let mut column = 0;
    let mut known = None;
    let mut matched = true;
    let mut length = 0;
    loop {
        let (event, consumed, copied) = parser.read_field(row, &mut decoded);
        if matched {
            matched = key.get(length..length + copied) == Some(&decoded[..copied]);
        }
        length += copied;
        row = &row[consumed..];
        match event {
            ReadFieldResult::Field { record_end } => {
                if matched && length == key.len() && known.replace(column).is_some() {
                    return Err("duplicate_column");
                }
                if record_end {
                    return known.ok_or("missing_column");
                }
                column += 1;
                matched = true;
                length = 0;
            }
            ReadFieldResult::End => return known.ok_or("missing_column"),
            ReadFieldResult::InputEmpty | ReadFieldResult::OutputFull => {}
        }
    }
}

struct State<'a> {
    cursor: Cursor,
    key: &'a [u8],
    rows: u64,
    written: u64,
    width: usize,
    selected: Option<usize>,
}

impl State<'_> {
    fn problem(&self, label: &'static str) -> CsvFailure {
        CsvFailure {
            code: 65,
            label,
            record: Some(self.rows + 1),
        }
    }

    fn write(
        &mut self,
        row: &[u8],
        terminated: bool,
        output: &mut impl Write,
    ) -> Result<bool, CsvFailure> {
        std::str::from_utf8(row).map_err(|_| self.problem("invalid_utf8"))?;
        if !terminated {
            match self.cursor.mode {
                Mode::Quoted => return Err(self.problem("unclosed_quote")),
                Mode::CarriageReturn => return Err(self.problem("bare_carriage_return")),
                _ => {}
            }
            self.cursor.data_end = row.len();
            self.cursor.finish_field(self.selected, row.len());
        }
        let width = self.cursor.column + 1;
        let mask = if self.rows == 0 {
            let name = header_column(&row[self.cursor.data_start..self.cursor.data_end], self.key)
                .map_err(|label| self.problem(label))?;
            self.selected = Some(name);
            self.width = width;
            None
        } else {
            if width != self.width {
                return Err(self.problem("inconsistent_column_count"));
            }
            Some(self.cursor.span)
        };
        let count = mask.map_or(row.len(), |(start, end)| row.len() - (end - start) + 2);
        self.written += (count + usize::from(terminated)) as u64;
        if self.written > FILE_LIMIT {
            return Err(FileError::Limit.into());
        }
        if let Some((start, end)) = mask {
            output.write_all(&row[..start])?;
            output.write_all(b"\"\"")?;
            output.write_all(&row[end..])?;
        } else {
            output.write_all(row)?;
        }
        if terminated {
            output.write_all(b"\n")?;
        }
        self.rows += 1;
        self.cursor = Cursor::new(Mode::Start);
        Ok(true)
    }
}

fn redact(input: &Path, output: &Path, key: &str) -> Result<u64, CsvFailure> {
    let input = open_input(input)?;
    let mut temporary = prepare_output(output)?;
    let mut writer = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut state = State {
        cursor: Cursor::new(Mode::Bom(0)),
        key: key.as_bytes(),
        rows: 0,
        written: 0,
        width: 0,
        selected: None,
    };
    records(
        input,
        &mut state,
        |state, chunk| {
            state
                .cursor
                .find(chunk, state.selected)
                .map_err(|label| state.problem(label))
        },
        |state, row, terminated| state.write(row, terminated, &mut writer),
    )?;
    if state.rows == 0 {
        return Err(CsvFailure {
            code: 65,
            label: "missing_header",
            record: None,
        });
    }
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok(state.rows - 1)
}

fn main() -> ExitCode {
    csv_cli(redact)
}
