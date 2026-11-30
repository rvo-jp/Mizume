//! Locate CSV fields without decoding or copying the data values.
use csv_core::{ReadFieldResult, Reader};
use file_projection_rust::{
    CsvCursor, CsvFailure, FILE_LIMIT, FileError, csv_cli, open_input, prepare_output, records,
};
use std::{
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};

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
    cursor: CsvCursor,
    span: (usize, usize),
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
            let selected = self.selected;
            let span = &mut self.span;
            self.cursor
                .finish(row.len(), |column, range| {
                    if selected == Some(column) {
                        *span = range;
                    }
                })
                .map_err(|label| self.problem(label))?;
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
            Some(self.span)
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
        self.cursor = CsvCursor::data();
        Ok(true)
    }
}

fn redact(input: &Path, output: &Path, key: &str) -> Result<u64, CsvFailure> {
    let input = open_input(input)?;
    let mut temporary = prepare_output(output)?;
    let mut writer = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut state = State {
        cursor: CsvCursor::header(),
        span: (0, 0),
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
            let selected = state.selected;
            let span = &mut state.span;
            state
                .cursor
                .find(
                    chunk,
                    |column, range| {
                        if selected == Some(column) {
                            *span = range;
                        }
                    },
                    || false,
                )
                .map_err(|(_, label)| state.problem(label))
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
