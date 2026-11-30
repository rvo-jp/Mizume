//! Group the same strict, byte-preserving CSV keys for the file CLI comparison.
use file_projection_rust::{
    CsvCursor, CsvFailure, FileError, csv_file_cli, header_column, open_input, prepare_output,
    records,
};
use std::{collections::HashMap, io::Write, path::Path, process::ExitCode};

const MAX_KEYS: usize = 8192;
const MAX_KEY_BYTES: usize = 256 * 1024;
const MAX_OUTPUT: usize = 1024 * 1024;

struct State<'a> {
    cursor: CsvCursor,
    span: (usize, usize),
    column_name: &'a [u8],
    column: Option<usize>,
    rows: u64,
    width: usize,
    keys: HashMap<Vec<u8>, u64>,
    key_bytes: usize,
}

impl State<'_> {
    fn problem(&self, label: &'static str) -> CsvFailure {
        CsvFailure {
            code: 65,
            label,
            record: Some(self.rows + 1),
        }
    }

    fn visit(&mut self, row: &[u8], terminated: bool) -> Result<bool, CsvFailure> {
        std::str::from_utf8(row).map_err(|_| self.problem("invalid_utf8"))?;
        if !terminated {
            let selected = self.column;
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
        if self.rows == 0 {
            self.column = Some(
                header_column(
                    &row[self.cursor.data_start..self.cursor.data_end],
                    self.column_name,
                )
                .map_err(|label| self.problem(label))?,
            );
            self.width = width;
        } else {
            if width != self.width {
                return Err(self.problem("inconsistent_column_count"));
            }
            let (start, end) = self.span;
            let key = &row[start..end];
            let key = if let [b'"', content @ .., b'"'] = key {
                content
            } else {
                key
            };
            if let Some(count) = self.keys.get_mut(key) {
                *count = count.checked_add(1).ok_or(FileError::Limit)?;
            } else {
                if self.keys.len() == MAX_KEYS || key.len() > MAX_KEY_BYTES - self.key_bytes {
                    return Err(FileError::Limit.into());
                }
                self.keys.insert(key.to_vec(), 1);
                self.key_bytes += key.len();
            }
        }
        self.rows += 1;
        self.cursor = CsvCursor::data();
        Ok(true)
    }
}

fn count(input: &Path, output: &Path, column: &str) -> Result<u64, CsvFailure> {
    let input = open_input(input)?;
    let mut state = State {
        cursor: CsvCursor::header(),
        span: (0, 0),
        column_name: column.as_bytes(),
        column: None,
        rows: 0,
        width: 0,
        keys: HashMap::with_capacity(MAX_KEYS),
        key_bytes: 0,
    };
    records(
        input,
        &mut state,
        |state, chunk| {
            let selected = state.column;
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
        State::visit,
    )?;
    if state.rows == 0 {
        return Err(CsvFailure {
            code: 65,
            label: "missing_header",
            record: None,
        });
    }
    let mut ordered: Vec<_> = state.keys.into_iter().collect();
    ordered.sort_unstable_by(|left, right| left.0.cmp(&right.0));
    let mut bytes = 0;
    let mut temporary = prepare_output(output)?;
    let mut writer = std::io::BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut decimal = itoa::Buffer::new();
    for (key, count) in ordered {
        let count = decimal.format(count).as_bytes();
        bytes += key.len() + count.len() + 5;
        if bytes > MAX_OUTPUT {
            return Err(FileError::Limit.into());
        }
        writer.write_all(b"\"")?;
        writer.write_all(&key)?;
        writer.write_all(b"\",")?;
        writer.write_all(count)?;
        writer.write_all(b"\r\n")?;
    }
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok(state.rows - 1)
}

fn main() -> ExitCode {
    csv_file_cli("csv-key-count", "counted", count)
}
