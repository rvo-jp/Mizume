//! Buffered native control for a persistent read-only GTFS name catalog.
use file_projection_rust::{CsvCursor, LineCursor};
use memchr::memchr3;
use std::collections::HashMap;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::Path;
use std::process::ExitCode;

const REQUEST_LIMIT: usize = 1024;
const SESSION_INPUT_LIMIT: usize = 16 * 1024 * 1024;
const RESPONSE_LIMIT: usize = 4096;
const SESSION_OUTPUT_LIMIT: usize = 64 * 1024 * 1024;
type Index = HashMap<Box<[u8]>, Box<[u8]>>;
type Failure = (u8, &'static str);

fn key(field: &[u8]) -> &[u8] {
    match field {
        [b'"', inside @ .., b'"'] => inside,
        plain => plain,
    }
}

fn fields<'a>(
    row: &'a [u8],
    header: bool,
    mut inspect: impl FnMut(usize, &'a [u8]),
) -> Result<usize, Failure> {
    let row = row.strip_suffix(b"\r").unwrap_or(row);
    let invalid = (65, "invalid_csv");
    if memchr3(b'\t', b'\r', b'\n', row).is_some() || std::str::from_utf8(row).is_err() {
        return Err(invalid);
    }
    let mut cursor = if header {
        CsvCursor::header()
    } else {
        CsvCursor::data()
    };
    let mut locate = |column, (start, end)| inspect(column, &row[start..end]);
    cursor
        .find(row, &mut locate, || false)
        .map_err(|_| invalid)?;
    cursor.finish(row.len(), locate).map_err(|_| invalid)?;
    Ok(cursor.column + 1)
}

fn catalog(path: &Path) -> Result<Index, Failure> {
    let render_error = |error: file_projection_rust::FileError| {
        let (message, status) = error.diagnostic();
        (status, message)
    };
    let mut rows = LineCursor::open(path).map_err(render_error)?;
    let header = rows
        .next_row()
        .map_err(render_error)?
        .ok_or((65, "missing_header"))?;
    if !header.terminated {
        return Err((65, "invalid_csv"));
    }
    let (mut id_column, mut name_column) = (None, None);
    let mut repeated_header = false;
    let width = fields(header.bytes, true, |index, field| match key(field) {
        b"stop_id" => repeated_header |= id_column.replace(index).is_some(),
        b"stop_name" => repeated_header |= name_column.replace(index).is_some(),
        _ => {}
    })?;
    let (Some(id_column), Some(name_column), false) = (id_column, name_column, repeated_header)
    else {
        return Err((65, "invalid_header"));
    };
    let mut result = Index::new();
    let (mut entries, mut key_bytes, mut name_bytes) = (0, 0, 0);
    let mut duplicates = false;
    while let Some(row) = rows.next_row().map_err(render_error)? {
        if !row.terminated {
            return Err((65, "invalid_csv"));
        }
        let (mut id, mut name) = (&[][..], &[][..]);
        let actual = fields(row.bytes, false, |column, field| {
            if column == id_column {
                id = key(field);
            }
            if column == name_column {
                name = field;
            }
        })?;
        if actual != width {
            return Err((65, "inconsistent_column_count"));
        }
        if id.is_empty() {
            return Err((65, "empty_stop_id"));
        }
        entries += 1;
        key_bytes += id.len();
        name_bytes += name.len();
        if entries > 65_536 || key_bytes > 2 * 1024 * 1024 || name_bytes > 4 * 1024 * 1024 {
            return Err((65, "invalid_or_oversized_input"));
        }
        duplicates |= result.insert(id.into(), name.into()).is_some();
    }
    if duplicates {
        return Err((65, "duplicate_stop_id"));
    }
    Ok(result)
}

fn query(index: &Index, mut source: impl BufRead) -> Result<(), Failure> {
    let invalid_frame = (65, "invalid_or_oversized_input");
    let io_error = (74, "io_failed");
    let mut output = io::stdout().lock();
    let mut request = Vec::with_capacity(REQUEST_LIMIT + 2);
    let mut response = Vec::with_capacity(RESPONSE_LIMIT);
    let (mut input_remaining, mut output_remaining) = (SESSION_INPUT_LIMIT, SESSION_OUTPUT_LIMIT);
    loop {
        request.clear();
        let allowed = input_remaining.min(REQUEST_LIMIT + 1);
        let count = source
            .by_ref()
            .take((allowed + 1) as u64)
            .read_until(b'\n', &mut request)
            .map_err(|_| io_error)?;
        if count == 0 {
            return Ok(());
        }
        if count > allowed || request.pop() != Some(b'\n') {
            return Err(invalid_frame);
        }
        input_remaining -= count;
        let mut id = &[][..];
        let columns = fields(&request, false, |column, field| {
            if column == 0 {
                id = key(field);
            }
        });
        let (prefix, name): (&[u8], &[u8]) = if columns != Ok(1) || id.is_empty() {
            (b"invalid,", b"")
        } else {
            match index.get(id).map(Box::as_ref) {
                Some(name) if !key(name).is_empty() => (b"found,", name),
                Some(_) => (b"unnamed,", b""),
                None => (b"missing,", b""),
            }
        };
        let length = prefix.len() + name.len() + 1;
        if length > RESPONSE_LIMIT || length > output_remaining {
            return Err(invalid_frame);
        }
        output_remaining -= length;
        response.clear();
        response.extend_from_slice(prefix);
        response.extend_from_slice(name);
        response.push(b'\n');
        output.write_all(&response).map_err(|_| io_error)?;
        output.flush().map_err(|_| io_error)?;
    }
}

fn main() -> ExitCode {
    let arguments =
        <[std::ffi::OsString; 2]>::try_from(std::env::args_os().skip(1).collect::<Vec<_>>());
    let Ok([stops, requests]) = arguments else {
        eprintln!("Usage: gtfs-stop-query-rust STOPS REQUESTS|-");
        return 64.into();
    };
    let failure = match catalog(Path::new(&stops)) {
        Err(problem) => Some(("stops", problem)),
        Ok(index) => {
            let result = if requests == "-" {
                query(&index, io::stdin().lock())
            } else {
                File::open(requests)
                    .map_err(|_| (74, "io_failed"))
                    .and_then(|file| query(&index, BufReader::new(file)))
            };
            result.err().map(|problem| ("requests", problem))
        }
    };
    if let Some((table, (status, error))) = failure {
        eprintln!("{{\"error\":\"{error}\",\"table\":\"{table}\",\"record\":null}}");
        status.into()
    } else {
        ExitCode::SUCCESS
    }
}
