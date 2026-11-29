use jsonl_rust::{FileError, lines, open_input};
use serde::de::{DeserializeSeed, Deserializer, IgnoredAny, MapAccess, Visitor};
use serde_json::value::RawValue;
use std::{
    env,
    ffi::OsStr,
    fmt,
    io::{BufWriter, Write},
    path::Path,
    process::ExitCode,
};
use tempfile::NamedTempFile;

const HELP: &str = "Usage: jsonl-get INPUT OUTPUT KEY\n       jsonl-get --help\n";

struct Key<'a>(&'a str);

impl<'de> DeserializeSeed<'de> for Key<'_> {
    type Value = bool;
    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<bool, D::Error> {
        decoder.deserialize_str(self)
    }
}

impl<'de> Visitor<'de> for Key<'_> {
    type Value = bool;
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON object key")
    }
    fn visit_str<E: serde::de::Error>(self, name: &str) -> Result<bool, E> {
        Ok(name == self.0)
    }
}

struct Select<'a>(&'a str);

impl<'de> DeserializeSeed<'de> for Select<'_> {
    type Value = Option<&'de RawValue>;
    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        decoder.deserialize_map(self)
    }
}

impl<'de> Visitor<'de> for Select<'_> {
    type Value = Option<&'de RawValue>;
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON object")
    }
    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut found = None;
        let mut duplicate = false;
        while let Some(matching_key) = map.next_key_seed(Key(self.0))? {
            if matching_key && found.is_none() {
                found = Some(map.next_value::<&RawValue>()?);
            } else {
                duplicate |= matching_key;
                map.next_value::<IgnoredAny>()?;
            }
        }
        Ok(if duplicate { None } else { found })
    }
}

fn member<'a>(line: &'a [u8], key: Option<&str>) -> Option<&'a str> {
    let text = std::str::from_utf8(line).ok()?;
    let mut decoder = serde_json::Deserializer::from_str(text);
    let found = Select(key?).deserialize(&mut decoder).ok()?;
    decoder.end().ok()?;
    found.map(RawValue::get)
}

fn extract(input: &Path, output: &Path, key: Option<&str>) -> Result<(u64, u64), FileError> {
    let input = open_input(input)?;
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temporary = NamedTempFile::new_in(parent)?;
    let mut writer = BufWriter::with_capacity(16_384, temporary.as_file_mut());
    let mut extracted = 0;
    let mut skipped = 0;
    lines(input, |row, newline| {
        if let Some(value) = member(row, key) {
            writer.write_all(value.as_bytes())?;
            if newline {
                writer.write_all(b"\n")?;
            }
            extracted += 1;
        } else {
            skipped += 1;
        }
        Ok(true)
    })?;
    writer.flush()?;
    drop(writer);
    temporary.persist(output).map_err(|_| FileError::Io)?;
    Ok((extracted, skipped))
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let (input, output, key) = match args.as_slice() {
        [flag] if flag == OsStr::new("--help") => {
            print!("{HELP}");
            return ExitCode::SUCCESS;
        }
        [input, output, key]
            if [input, output, key]
                .iter()
                .all(|arg| !arg.as_encoded_bytes().starts_with(b"-")) =>
        {
            (input, output, key)
        }
        [delimiter, input, output, key] if delimiter == OsStr::new("--") => (input, output, key),
        _ => {
            eprint!("{HELP}");
            return ExitCode::from(64);
        }
    };
    match extract(Path::new(input), Path::new(output), key.to_str()) {
        Ok((extracted, skipped)) => {
            println!("{{\"extracted\":{extracted},\"skipped\":{skipped},\"error\":null}}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            let (code, label) = match error {
                FileError::Limit => (65, "limit_reached"),
                FileError::Io => (74, "io_failed"),
            };
            eprintln!("{{\"extracted\":0,\"skipped\":0,\"error\":\"{label}\"}}");
            ExitCode::from(code)
        }
    }
}
