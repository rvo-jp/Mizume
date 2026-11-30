//! Independent bounded route-count and foreign-reference control.
use file_projection_rust::{CsvCursor, FileError, LineCursor, paths};
use memchr::memchr3;
use std::{collections::HashMap, path::Path, process::ExitCode};

const HELP: &str = "Usage: gtfs-route-count-rust TRIPS STOP_TIMES ROUTE_ID\n";
const MAX_KEYS: usize = 262_144;
const MAX_KEY_BYTES: usize = 8 * 1024 * 1024;

struct Issue {
    table: &'static str,
    error: &'static str,
    record: Option<u64>,
    status: u8,
}

impl Issue {
    fn row(table: &'static str, record: u64, error: &'static str) -> Self {
        Self {
            table,
            error,
            record: Some(record),
            status: 65,
        }
    }

    fn file(table: &'static str, problem: FileError) -> Self {
        let (error, status) = problem.diagnostic();
        Self {
            table,
            error,
            record: None,
            status,
        }
    }
}

fn raw_value(row: &[u8], range: (usize, usize)) -> &[u8] {
    match &row[range.0..range.1] {
        [b'"', contents @ .., b'"'] => contents,
        contents => contents,
    }
}

fn fields<'a>(
    row: &'a [u8],
    terminated: bool,
    header: bool,
    mut field: impl FnMut(usize, &'a [u8]),
) -> Result<usize, &'static str> {
    let bytes = row.strip_suffix(b"\r").unwrap_or(row);
    if !terminated
        || memchr3(b'\t', b'\r', b'\n', bytes).is_some()
        || std::str::from_utf8(bytes).is_err()
    {
        return Err("invalid_csv");
    }
    let mut cursor = if header {
        CsvCursor::header()
    } else {
        CsvCursor::data()
    };
    let mut locate = |column, range| field(column, raw_value(bytes, range));
    cursor
        .find(bytes, &mut locate, || false)
        .map_err(|_| "invalid_csv")?;
    cursor
        .finish(bytes.len(), locate)
        .map_err(|_| "invalid_csv")?;
    Ok(cursor.column + 1)
}

fn open(
    path: &Path,
    table: &'static str,
    wants_route: bool,
) -> Result<(LineCursor, usize, usize, usize), Issue> {
    let mut lines = LineCursor::open(path).map_err(|error| Issue::file(table, error))?;
    let row = lines
        .next_row()
        .map_err(|error| Issue::file(table, error))?
        .ok_or(Issue {
            table,
            error: "missing_header",
            record: None,
            status: 65,
        })?;
    let (mut trip, mut route) = (None, None);
    let (mut repeated_trip, mut repeated_route) = (false, false);
    let width = fields(
        row.bytes,
        row.terminated,
        true,
        |column, value| match value {
            b"trip_id" => repeated_trip |= trip.replace(column).is_some(),
            b"route_id" => repeated_route |= route.replace(column).is_some(),
            _ => {}
        },
    )
    .map_err(|error| Issue::row(table, 1, error))?;
    if trip.is_none() || repeated_trip || (wants_route && (route.is_none() || repeated_route)) {
        return Err(Issue::row(table, 1, "invalid_header"));
    }
    Ok((lines, width, trip.unwrap(), route.unwrap_or(usize::MAX)))
}

fn route_matches(csv: &[u8], expected: &[u8]) -> bool {
    let mut remaining = csv.iter().copied();
    for &item in expected {
        if remaining.next() != Some(item) {
            return false;
        }
        if item == b'"' && remaining.next() != Some(item) {
            return false;
        }
    }
    remaining.next().is_none()
}

enum Index {
    Hash(HashMap<Box<[u8]>, bool>),
    Sorted(Vec<(Box<[u8]>, bool)>),
}

impl Index {
    fn find(&self, key: &[u8]) -> Option<bool> {
        match self {
            Self::Hash(index) => index.get(key).copied(),
            Self::Sorted(index) => index
                .binary_search_by(|(stored, _)| stored.as_ref().cmp(key))
                .ok()
                .map(|position| index[position].1),
        }
    }
}

fn build(path: &Path, route_filter: &[u8], sorted: bool) -> Result<Index, Issue> {
    const TABLE: &str = "trips";
    let (mut lines, width, trip_column, route_column) = open(path, TABLE, true)?;
    let mut index = if sorted {
        Index::Sorted(Vec::new())
    } else {
        Index::Hash(HashMap::new())
    };
    let mut row_number = 1;
    let mut key_bytes = 0;
    let mut repeated = false;
    while let Some(row) = lines
        .next_row()
        .map_err(|error| Issue::file(TABLE, error))?
    {
        row_number += 1;
        let mut trip = &[][..];
        let mut assigned_route = &[][..];
        let actual = fields(row.bytes, row.terminated, false, |column, value| {
            if column == trip_column {
                trip = value;
            } else if column == route_column {
                assigned_route = value;
            }
        })
        .map_err(|error| Issue::row(TABLE, row_number, error))?;
        if actual != width {
            return Err(Issue::row(TABLE, row_number, "inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE, row_number, "empty_trip_id"));
        }
        if assigned_route.is_empty() {
            return Err(Issue::row(TABLE, row_number, "empty_route_id"));
        }
        key_bytes += trip.len();
        if row_number > (MAX_KEYS + 1) as u64 || key_bytes > MAX_KEY_BYTES {
            return Err(Issue::file(TABLE, FileError::Limit));
        }
        let selected = route_matches(assigned_route, route_filter);
        match &mut index {
            Index::Hash(map) => repeated |= map.insert(trip.into(), selected).is_some(),
            Index::Sorted(rows) => rows.push((trip.into(), selected)),
        }
    }
    if let Index::Sorted(rows) = &mut index {
        rows.sort_unstable_by(|(left, _), (right, _)| left.cmp(right));
        repeated = rows.windows(2).any(|pair| pair[0].0 == pair[1].0);
    }
    if repeated {
        return Err(Issue {
            table: TABLE,
            error: "duplicate_trip_id",
            record: None,
            status: 65,
        });
    }
    Ok(index)
}

fn count(path: &Path, index: &Index) -> Result<(u64, u64), Issue> {
    const TABLE: &str = "stop_times";
    let (mut lines, width, trip_column, _) = open(path, TABLE, false)?;
    let (mut record, mut matched) = (1, 0);
    let mut last_key = Vec::new();
    let mut last_match = false;
    while let Some(row) = lines
        .next_row()
        .map_err(|error| Issue::file(TABLE, error))?
    {
        record += 1;
        let mut trip = &[][..];
        let actual = fields(row.bytes, row.terminated, false, |column, value| {
            if column == trip_column {
                trip = value;
            }
        })
        .map_err(|error| Issue::row(TABLE, record, error))?;
        if actual != width {
            return Err(Issue::row(TABLE, record, "inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE, record, "empty_trip_id"));
        }
        if last_key != trip {
            last_match = index
                .find(trip)
                .ok_or_else(|| Issue::row(TABLE, record, "unknown_trip_id"))?;
            last_key.clear();
            last_key.extend_from_slice(trip);
        }
        matched += u64::from(last_match);
    }
    Ok((matched, record - 1))
}

fn main() -> ExitCode {
    let [trips, stops, route] = match paths(HELP) {
        Ok(arguments) => arguments,
        Err(status) => return status.into(),
    };
    let route = route.as_os_str().as_encoded_bytes();
    let sorted = std::env::var("MIZUME_CONTROL_INDEX").as_deref() == Ok("sorted");
    let result = if route.is_empty()
        || memchr3(b'\t', b'\r', b'\n', route).is_some()
        || std::str::from_utf8(route).is_err()
    {
        Err(Issue {
            table: "arguments",
            error: "invalid_route_id",
            record: None,
            status: 64,
        })
    } else {
        build(&trips, route, sorted).and_then(|index| count(&stops, &index))
    };
    match result {
        Ok((matched, rows)) => {
            println!("{{\"matched\":{matched},\"rows\":{rows}}}");
            ExitCode::SUCCESS
        }
        Err(issue) => {
            let Issue {
                table,
                error,
                record,
                status,
            } = issue;
            let record = record.map_or_else(|| "null".to_owned(), |value| value.to_string());
            eprintln!("{{\"error\":\"{error}\",\"table\":\"{table}\",\"record\":{record}}}");
            status.into()
        }
    }
}
