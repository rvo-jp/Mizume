//! Streaming control for the GTFS comparison, with the shared strict CSV cursor.
use file_projection_rust::{CsvCursor, FileError, LineCursor, paths};
use std::{cmp::Ordering, path::Path, process::ExitCode};

const HELP: &str = "Usage: gtfs-stop-time-diff-rust BEFORE AFTER\n";
const NAMES: [&[u8]; 5] = [
    b"trip_id",
    b"stop_sequence",
    b"stop_id",
    b"arrival_time",
    b"departure_time",
];
type Range = (usize, usize);

enum Problem {
    File(FileError),
    Record {
        side: &'static str,
        number: u64,
        code: &'static str,
    },
}

impl From<FileError> for Problem {
    fn from(error: FileError) -> Self {
        Self::File(error)
    }
}

fn content(bytes: &[u8], (start, end): Range) -> &[u8] {
    match &bytes[start..end] {
        [b'"', value @ .., b'"'] => value,
        value => value,
    }
}

fn fields(
    bytes: &[u8],
    terminated: bool,
    mut csv: CsvCursor,
    mut field: impl FnMut(usize, Range),
) -> Result<usize, &'static str> {
    let bytes = bytes.strip_suffix(b"\r").unwrap_or(bytes);
    if !terminated
        || bytes.iter().any(|byte| matches!(byte, b'\t' | b'\r'))
        || std::str::from_utf8(bytes).is_err()
    {
        return Err("invalid_csv");
    }
    csv.find(bytes, &mut field, || false)
        .map_err(|_| "invalid_csv")?;
    csv.finish(bytes.len(), field).map_err(|_| "invalid_csv")?;
    Ok(csv.column + 1)
}

fn unsigned(value: &[u8]) -> Option<u64> {
    if value.is_empty() {
        return None;
    }
    value.iter().try_fold(0u64, |prior, &byte| {
        byte.is_ascii_digit()
            .then(|| prior.checked_mul(10)?.checked_add(u64::from(byte - b'0')))
            .flatten()
    })
}

fn elapsed(value: &[u8]) -> Option<Option<u64>> {
    if value.is_empty() {
        return Some(None);
    }
    let mut parts = value.split(|&byte| byte == b':');
    let hour = unsigned(parts.next()?)?;
    let minute = parts.next()?;
    let second = parts.next()?;
    if minute.len() != 2 || second.len() != 2 || parts.next().is_some() {
        return None;
    }
    let minute = unsigned(minute)?;
    let second = unsigned(second)?;
    if minute >= 60 || second >= 60 {
        return None;
    }
    let total = hour.checked_mul(3600)?.checked_add(minute * 60 + second)?;
    (total <= (i64::MAX as u64) / 1_000_000).then_some(Some(total))
}

struct Stop<'a> {
    trip: &'a [u8],
    sequence: u64,
    stop: &'a [u8],
    arrival: Option<u64>,
    departure: Option<u64>,
}

impl Stop<'_> {
    fn key(&self) -> (&[u8], u64) {
        (self.trip, self.sequence)
    }

    fn value(&self) -> (&[u8], Option<u64>, Option<u64>) {
        (self.stop, self.arrival, self.departure)
    }
}

struct Source {
    lines: LineCursor,
    side: &'static str,
    number: u64,
    columns: [usize; 5],
    width: usize,
    prior: Option<(Vec<u8>, u64)>,
}

impl Source {
    fn open(path: &Path, side: &'static str) -> Result<Self, Problem> {
        let mut lines = if path.as_os_str() == "-" {
            LineCursor::open_stdin()?
        } else {
            LineCursor::open(path)?
        };
        let problem = |code| Problem::Record {
            side,
            number: 1,
            code,
        };
        let row = lines.next_row()?.ok_or_else(|| problem("missing_header"))?;
        let mut indexes = [None; 5];
        let mut repeated = false;
        let width = fields(row.bytes, row.terminated, CsvCursor::header(), |i, span| {
            if let Some(field) = NAMES
                .iter()
                .position(|name| content(row.bytes, span) == *name)
            {
                repeated |= indexes[field].replace(i).is_some();
            }
        })
        .map_err(problem)?;
        if repeated || indexes.iter().any(Option::is_none) {
            return Err(problem("invalid_header"));
        }
        Ok(Self {
            lines,
            side,
            number: 1,
            columns: indexes.map(Option::unwrap),
            width,
            prior: None,
        })
    }

    fn next(&mut self) -> Result<Option<Stop<'_>>, Problem> {
        let Some(row) = self.lines.next_row()? else {
            return Ok(None);
        };
        self.number += 1;
        let problem = |code| Problem::Record {
            side: self.side,
            number: self.number,
            code,
        };
        let mut spans = [(0, 0); 5];
        let width = fields(row.bytes, row.terminated, CsvCursor::data(), |i, span| {
            if let Some(field) = self.columns.iter().position(|&column| column == i) {
                spans[field] = span;
            }
        })
        .map_err(problem)?;
        if width != self.width {
            return Err(problem("inconsistent_column_count"));
        }
        let [trip, sequence, stop, arrival, departure] = spans.map(|span| content(row.bytes, span));
        if trip.is_empty() {
            return Err(problem("invalid_stop_identity"));
        }
        let arrival = elapsed(arrival).ok_or_else(|| problem("invalid_service_time"))?;
        let departure = elapsed(departure).ok_or_else(|| problem("invalid_service_time"))?;
        let sequence = unsigned(sequence)
            .filter(|&n| n <= i32::MAX as u64)
            .ok_or_else(|| problem("invalid_stop_sequence"))?;
        if let Some((old_trip, old_sequence)) = &mut self.prior {
            match (old_trip.as_slice(), *old_sequence).cmp(&(trip, sequence)) {
                Ordering::Equal => return Err(problem("duplicate_stop_key")),
                Ordering::Greater => return Err(problem("unordered_stop_key")),
                Ordering::Less => {}
            }
            if old_trip.as_slice() != trip {
                old_trip.clear();
                old_trip.extend_from_slice(trip);
            }
            *old_sequence = sequence;
        } else {
            self.prior = Some((trip.to_vec(), sequence));
        }
        Ok(Some(Stop {
            trip,
            sequence,
            stop,
            arrival,
            departure,
        }))
    }
}

fn compare(before: &Path, after: &Path) -> Result<[u64; 4], Problem> {
    if before.as_os_str() == "-" && after.as_os_str() == "-" {
        return Err(FileError::Io.into());
    }
    let mut before = Source::open(before, "before")?;
    let mut after = Source::open(after, "after")?;
    let (mut left, mut right) = (before.next()?, after.next()?);
    let mut counts = [0; 4];
    loop {
        let category = match (&left, &right) {
            (Some(a), Some(b)) => match a.key().cmp(&b.key()) {
                Ordering::Less => 2,
                Ordering::Greater => 3,
                Ordering::Equal => usize::from(a.value() != b.value()),
            },
            (Some(_), None) => 2,
            (None, Some(_)) => 3,
            (None, None) => return Ok(counts),
        };
        counts[category] += 1;
        if category != 3 {
            left = before.next()?;
        }
        if category != 2 {
            right = after.next()?;
        }
    }
}

fn main() -> ExitCode {
    let [before, after] = match paths(HELP) {
        Ok(paths) => paths,
        Err(status) => return status.into(),
    };
    match compare(&before, &after) {
        Ok([matched, changed, left_only, right_only]) => {
            println!(
                "{{\"matched\":{matched},\"changed\":{changed},\"left_only\":{left_only},\"right_only\":{right_only}}}"
            );
            ExitCode::SUCCESS
        }
        Err(Problem::File(error)) => {
            let (label, status) = error.diagnostic();
            eprintln!("{{\"error\":\"{label}\",\"record\":null}}");
            status.into()
        }
        Err(Problem::Record { side, number, code }) => {
            eprintln!("{{\"error\":\"{code}\",\"side\":\"{side}\",\"record\":{number}}}");
            65.into()
        }
    }
}
