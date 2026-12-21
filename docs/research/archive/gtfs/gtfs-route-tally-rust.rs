//! Independent bounded route-count and foreign-reference control.
use file_projection_rust::{CsvCursor, FileError, LineCursor, paths, prepare_output};
use memchr::memchr3;
use std::{collections::{HashMap, BTreeMap}, io::{self, Seek, Write}, path::Path, os::unix::fs::MetadataExt, process::ExitCode};

const HELP: &str = "Usage: gtfs-route-count-rust TRIPS STOP_TIMES OUTPUT\n";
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
    header_output: impl FnOnce(&[u8]) -> io::Result<()>,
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
    header_output(row.bytes).map_err(|error| Issue::file(table, error.into()))?;
    Ok((lines, width, trip.unwrap(), route.unwrap_or(usize::MAX)))
}

struct Routes {
    trip_routes: HashMap<Box<[u8]>, usize>,
    names: BTreeMap<Box<[u8]>, usize>,
}

fn index(path: &Path) -> Result<Routes, Issue> {
    const TABLE: &str = "trips";
    let (mut lines, width, trip_column, route_column) = open(path, TABLE, true, |_| Ok(()))?;
    let mut routes = Routes { trip_routes: HashMap::new(), names: BTreeMap::new() };
    let (mut record, mut key_bytes, mut payload_bytes) = (1, 0, 0);
    let mut duplicate = false;
    while let Some(row) = lines.next_row().map_err(|error| Issue::file(TABLE, error))? {
        record += 1;
        let mut trip = &[][..];
        let mut route = &[][..];
        let actual = fields(row.bytes, row.terminated, false, |column, value| {
            if column == trip_column {
                trip = value;
            } else if column == route_column {
                route = value;
            }
        }).map_err(|error| Issue::row(TABLE, record, error))?;
        if actual != width {
            return Err(Issue::row(TABLE, record, "inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE, record, "empty_trip_id"));
        }
        if route.is_empty() {
            return Err(Issue::row(TABLE, record, "empty_route_id"));
        }
        key_bytes += trip.len();
        payload_bytes += route.len();
        if record > (MAX_KEYS + 1) as u64 || key_bytes > MAX_KEY_BYTES
                || payload_bytes > MAX_KEY_BYTES {
            return Err(Issue::file(TABLE, FileError::Limit));
        }
        let id = if let Some(id) = routes.names.get(route) {
            *id
        } else {
            let id = routes.names.len();
            routes.names.insert(route.into(), id);
            id
        };
        duplicate |= routes.trip_routes.insert(trip.into(), id).is_some();
    }
    if duplicate {
        return Err(Issue { table: TABLE, error:"duplicate_trip_id", record:None, status:65 });
    }
    Ok(routes)
}

fn tally(path: &Path, routes: &Routes) -> Result<Vec<u64>, Issue> {
    const TABLE: &str = "stop_times";
    let (mut lines, width, trip_column, _) = open(path, TABLE, false, |_| Ok(()))?;
    let mut counts = vec![0_u64; routes.names.len()];
    let (mut used, mut record) = (0, 1);
    let (mut last_key, mut last_id) = (Vec::new(), 0);
    while let Some(row) = lines.next_row().map_err(|error| Issue::file(TABLE, error))? {
        record += 1;
        let mut trip = &[][..];
        let actual = fields(row.bytes, row.terminated, false, |column,value| {
            if column == trip_column { trip = value; }
        }).map_err(|error| Issue::row(TABLE, record, error))?;
        if actual != width {
            return Err(Issue::row(TABLE, record, "inconsistent_column_count"));
        }
        if trip.is_empty() {
            return Err(Issue::row(TABLE, record, "empty_trip_id"));
        }
        if last_key != trip {
            last_id = *routes.trip_routes.get(trip)
                .ok_or_else(|| Issue::row(TABLE, record, "unknown_trip_id"))?;
            last_key.clear();
            last_key.extend_from_slice(trip);
        }
        used += usize::from(counts[last_id] == 0);
        if used > 16_384 {
            return Err(Issue::file(TABLE, FileError::Limit));
        }
        counts[last_id] += 1;
    }
    Ok(counts)
}

fn run(trips: &Path, stops: &Path, out: &Path) -> Result<(), Issue> {
    let routes = index(trips)?;
    let counts = tally(stops, &routes)?;
    let io_error = |error: io::Error| Issue::file("output",error.into());
    let mut report = Vec::new();
    for (name,id) in routes.names {
        if counts[id] != 0 {
            report.push(b'"');
            report.extend_from_slice(&name);
            writeln!(&mut report,"\",{}",counts[id]).map_err(io_error)?;
        }
    }
    if out == Path::new("-") {
        let mut pending = tempfile::tempfile().map_err(io_error)?;
        pending.write_all(&report).and_then(|_| pending.rewind()).map_err(io_error)?;
        io::copy(&mut pending, &mut io::stdout().lock()).map_err(io_error)?;
    } else {
        let mut pending = prepare_output(out).map_err(io_error)?;
        pending.as_file_mut().write_all(&report).map_err(io_error)?;
        let destination = match std::fs::symlink_metadata(out) {
            Ok(metadata) if !metadata.is_file() => {
                return Err(Issue { table:"output", error:"output_not_regular", record:None, status:65 });
            }
            Ok(metadata) => Some((metadata.dev(), metadata.ino())),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => return Err(io_error(error)),
        };
        for source in [trips,stops] {
            let input = std::fs::metadata(source).map_err(io_error)?;
            if destination == Some((input.dev(),input.ino())) {
                return Err(Issue { table:"output", error:"output_input_alias", record:None, status:65 });
            }
        }
        pending.persist(out).map_err(|problem| io_error(problem.error))?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let [trips,stops,output] = match paths(HELP) {
        Ok(arguments) => arguments,
        Err(status) => return status.into(),
    };
    match run(&trips,&stops,&output) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Issue {table,error,record,status}) => {
            let record = record.map_or_else(|| "null".to_owned(), |value| value.to_string());
            eprintln!("{{\"error\":\"{error}\",\"table\":\"{table}\",\"record\":{record}}}");
            status.into()
        }
    }
}
