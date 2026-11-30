use csv::{ReaderBuilder, StringRecord};
use std::error::Error;
use std::fs::File;
use std::io::{self, BufWriter, Read, Write};
use std::path::Path;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn elapsed(value: &str) -> Result<Option<u64>> {
    if value.is_empty() {
        return Ok(None);
    }
    let mut fields = value.split(':');
    let hours = fields.next().unwrap_or_default();
    let minutes = fields.next().ok_or("missing minute")?;
    let seconds = fields.next().ok_or("missing second")?;
    if hours.is_empty()
        || minutes.len() != 2
        || seconds.len() != 2
        || fields.next().is_some()
        || !hours
            .bytes()
            .chain(minutes.bytes())
            .chain(seconds.bytes())
            .all(|b| b.is_ascii_digit())
    {
        return Err("invalid elapsed time".into());
    }
    let minutes: u64 = minutes.parse()?;
    let seconds: u64 = seconds.parse()?;
    if minutes >= 60 || seconds >= 60 {
        return Err("invalid time digits".into());
    }
    let elapsed = hours
        .parse::<u64>()?
        .checked_mul(3600)
        .and_then(|value| value.checked_add(minutes * 60 + seconds))
        .filter(|&value| value <= i64::MAX as u64 / 1_000_000)
        .ok_or("elapsed time outside DuckDB interval")?;
    Ok(Some(elapsed))
}

fn write_id(output: &mut impl Write, value: &str) -> Result<()> {
    output.write_all(b"\"")?;
    let mut remaining = value.as_bytes();
    while let Some(index) = remaining.iter().position(|&byte| byte == b'"') {
        output.write_all(&remaining[..index])?;
        output.write_all(b"\"\"")?;
        remaining = &remaining[index + 1..];
    }
    output.write_all(remaining)?;
    output.write_all(b"\"")?;
    Ok(())
}

fn write_time(output: &mut impl Write, value: Option<u64>) -> Result<()> {
    if let Some(value) = value {
        write!(output, "{value}")?;
    }
    Ok(())
}

fn project(input: impl Read, mut output: impl Write) -> Result<()> {
    let mut reader = ReaderBuilder::new()
        .buffer_capacity(64 * 1024)
        .from_reader(input);
    let headings = reader.headers()?;
    let column = |name| -> Result<usize> {
        let mut choices = headings
            .iter()
            .enumerate()
            .filter_map(|(index, value)| (value == name).then_some(index));
        let only = choices.next().ok_or("missing column")?;
        if choices.next().is_some() {
            return Err("duplicated column".into());
        }
        Ok(only)
    };
    let trip = column("trip_id")?;
    let sequence = column("stop_sequence")?;
    let stop = column("stop_id")?;
    let arrival = column("arrival_time")?;
    let departure = column("departure_time")?;
    let mut record = StringRecord::new();
    while reader.read_record(&mut record)? {
        if record
            .iter()
            .any(|field| field.bytes().any(|b| matches!(b, b'\t' | b'\r' | b'\n')))
        {
            return Err("invalid containing bytes".into());
        }
        if record[trip].is_empty() {
            return Err("empty trip".into());
        }
        let digits = &record[sequence];
        if !digits.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err("nondecimal stop sequence".into());
        }
        let ordinal: i32 = digits.parse()?;
        let arrives = elapsed(&record[arrival])?;
        let departs = elapsed(&record[departure])?;
        output.write_all(b"stop\t")?;
        write_id(&mut output, &record[trip])?;
        write!(output, "\t{ordinal}\t")?;
        write_id(&mut output, &record[stop])?;
        output.write_all(b"\t")?;
        write_time(&mut output, arrives)?;
        output.write_all(b"\t")?;
        write_time(&mut output, departs)?;
        output.write_all(b"\n")?;
    }
    output.flush()?;
    Ok(())
}

fn main() -> Result<()> {
    let arguments: Vec<_> = std::env::args_os().collect();
    if arguments.len() != 3 {
        return Err("usage: stop-times-rust-control INPUT OUTPUT".into());
    }
    let input = File::open(&arguments[1])?;
    if input.metadata()?.len() > 1_073_741_824 {
        return Err("file exceeds 1 GiB".into());
    }
    let output = Path::new(&arguments[2]);
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut pending = tempfile::NamedTempFile::new_in(parent)?;
    project(
        input,
        BufWriter::with_capacity(64 * 1024, pending.as_file_mut()),
    )?;
    pending
        .persist(output)
        .map_err(|error| io::Error::other(error.error))?;
    Ok(())
}
