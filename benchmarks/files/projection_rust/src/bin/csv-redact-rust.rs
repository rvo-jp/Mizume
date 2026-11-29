//! A csv-core baseline for byte-preserving edits of valid UTF-8 CSV.
use csv_core::{ReadFieldResult, Reader};
use file_projection_rust::{
    CsvFailure, FILE_LIMIT, FileError, LINE_LIMIT, WINDOW, csv_cli, open_input, prepare_output,
};
use std::{
    io::{BufRead, BufReader, BufWriter, Read, Write},
    path::Path,
    process::ExitCode,
};

// Validate each read window once, including a UTF-8 scalar spanning windows.
struct Utf8Reader<R> {
    input: R,
    pending: [u8; 4],
    incomplete: usize,
    bytes: u64,
}

impl<R: Read> Read for Utf8Reader<R> {
    fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
        use std::io::{Error, ErrorKind};
        let read = self.input.read(buffer)?;
        self.bytes += read as u64;
        if self.bytes > FILE_LIMIT {
            return Err(Error::from(ErrorKind::FileTooLarge));
        }
        let invalid = || Error::new(ErrorKind::InvalidData, "invalid_utf8");
        let mut rows = &buffer[..read];
        while self.incomplete != 0 {
            let Some((&first, tail)) = rows.split_first() else {
                if read == 0 && !buffer.is_empty() {
                    return Err(invalid());
                }
                return Ok(read);
            };
            self.pending[self.incomplete] = first;
            self.incomplete += 1;
            rows = tail;
            match std::str::from_utf8(&self.pending[..self.incomplete]) {
                Ok(_) => self.incomplete = 0,
                Err(error) if error.error_len().is_some() => return Err(invalid()),
                Err(_) => {}
            };
        }
        if let Err(error) = std::str::from_utf8(rows) {
            if error.error_len().is_some() {
                return Err(invalid());
            }
            let remainder = &rows[error.valid_up_to()..];
            self.pending[..remainder.len()].copy_from_slice(remainder);
            self.incomplete = remainder.len();
        }
        Ok(read)
    }
}

struct Edit<'a> {
    parser: Reader,
    key: &'a [u8],
    name: Vec<u8>,
    header_width: usize,
    column: usize,
    selected: Option<usize>,
    rows: u64,
    size: usize,
    written: u64,
    pending_lf: bool,
}

impl Edit<'_> {
    fn emit(&mut self, output: &mut impl Write, bytes: &[u8]) -> Result<(), CsvFailure> {
        self.written += bytes.len() as u64;
        if self.written > FILE_LIMIT {
            return Err(FileError::Limit.into());
        }
        output.write_all(bytes)?;
        Ok(())
    }

    fn problem(&self, label: &'static str) -> CsvFailure {
        CsvFailure {
            code: 65,
            label,
            record: Some(self.rows + 1),
        }
    }

    fn scan(
        &mut self,
        input: &mut impl BufRead,
        output: &mut impl Write,
    ) -> Result<u64, CsvFailure> {
        let mut decoded = [0; 16_384];
        loop {
            let window = input.fill_buf()?;
            if self.pending_lf {
                self.pending_lf = false;
                if window.starts_with(b"\n") {
                    self.emit(output, b"\n")?;
                    input.consume(1);
                    continue;
                }
            }
            let (event, consumed, copied) = self.parser.read_field(window, &mut decoded);
            let raw = &window[..consumed];
            let is_header = self.rows == 0;
            let mask = !is_header && Some(self.column) == self.selected;
            let terminator = match &event {
                ReadFieldResult::Field { record_end: true } => raw
                    .last()
                    .copied()
                    .filter(|byte| matches!(byte, b'\n' | b'\r')),
                ReadFieldResult::Field { record_end: false } => raw.last().copied(),
                _ => None,
            };
            self.pending_lf = matches!(event, ReadFieldResult::Field { record_end: true })
                && terminator == Some(b'\r');
            self.size += raw.len();
            let framing = usize::from(
                matches!(event, ReadFieldResult::Field { record_end: true })
                    && terminator == Some(b'\n'),
            );
            if self.size - framing > LINE_LIMIT {
                return Err(FileError::Limit.into());
            }
            if !mask {
                self.emit(output, raw)?;
            }
            if is_header {
                self.name.extend_from_slice(&decoded[..copied]);
            }
            input.consume(consumed);

            match event {
                ReadFieldResult::End => {
                    if self.rows == 0 {
                        return Err(CsvFailure {
                            code: 65,
                            label: "missing_header",
                            record: None,
                        });
                    }
                    return Ok(self.rows - 1);
                }
                ReadFieldResult::Field { record_end } => {
                    if mask {
                        self.emit(output, b"\"\"")?;
                        if let Some(byte) = terminator {
                            self.emit(output, &[byte])?;
                        }
                    }
                    if is_header {
                        if self.name == self.key && self.selected.replace(self.column).is_some() {
                            return Err(self.problem("duplicate_column"));
                        }
                        self.name.clear();
                    }
                    self.column += 1;
                    if record_end {
                        if is_header {
                            if self.selected.is_none() {
                                return Err(self.problem("missing_column"));
                            }
                            self.header_width = self.column;
                        } else if self.column != self.header_width {
                            return Err(self.problem("inconsistent_column_count"));
                        }
                        self.column = 0;
                        self.rows += 1;
                        self.size = 0;
                    }
                }
                ReadFieldResult::InputEmpty | ReadFieldResult::OutputFull => {}
            }
        }
    }
}

fn redact(input: &Path, output: &Path, key: &str) -> Result<u64, CsvFailure> {
    let input = open_input(input)?;
    let mut temporary = prepare_output(output)?;
    let mut input = BufReader::with_capacity(
        WINDOW,
        Utf8Reader {
            input,
            pending: [0; 4],
            incomplete: 0,
            bytes: 0,
        },
    );
    let mut output_file = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut edit = Edit {
        parser: Reader::new(),
        key: key.as_bytes(),
        name: Vec::new(),
        header_width: 0,
        column: 0,
        selected: None,
        rows: 0,
        size: 0,
        written: 0,
        pending_lf: false,
    };
    let count = edit.scan(&mut input, &mut output_file)?;
    output_file.flush()?;
    drop(output_file);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok(count)
}

fn main() -> ExitCode {
    csv_cli(redact)
}
