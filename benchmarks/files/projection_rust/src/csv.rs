use crate::FileError;
use csv_core::{ReadFieldResult, Reader};
use std::{env, path::Path, process::ExitCode};

#[derive(Clone, Copy)]
pub struct CsvFailure {
    pub code: u8,
    pub label: &'static str,
    pub record: Option<u64>,
}

impl From<FileError> for CsvFailure {
    fn from(error: FileError) -> Self {
        let (code, label) = match error {
            FileError::Limit => (65, "limit_reached"),
            FileError::Io => (74, "io_failed"),
        };
        Self {
            code,
            label,
            record: None,
        }
    }
}

impl From<std::io::Error> for CsvFailure {
    fn from(error: std::io::Error) -> Self {
        match error.kind() {
            std::io::ErrorKind::InvalidData if error.to_string() == "invalid_utf8" => Self {
                code: 65,
                label: "invalid_utf8",
                record: None,
            },
            std::io::ErrorKind::FileTooLarge => FileError::Limit.into(),
            _ => FileError::Io.into(),
        }
    }
}

pub fn csv_cli(redact: impl FnOnce(&Path, &Path, &str) -> Result<u64, CsvFailure>) -> ExitCode {
    csv_file_cli("csv-redact", "masked", redact)
}

pub fn csv_file_cli(
    name: &str,
    report_field: &str,
    process: impl FnOnce(&Path, &Path, &str) -> Result<u64, CsvFailure>,
) -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let help = format!("Usage: {name} INPUT OUTPUT COLUMN\n       {name} --help\n");
    let (input, output, column) = match args.as_slice() {
        [flag] if flag == "--help" => {
            print!("{help}");
            return ExitCode::SUCCESS;
        }
        [input, output, column]
            if args
                .iter()
                .all(|arg| !arg.as_encoded_bytes().starts_with(b"-")) =>
        {
            (input, output, column)
        }
        [flag, input, output, column] if flag == "--" => (input, output, column),
        _ => {
            eprint!("{help}");
            return ExitCode::from(64);
        }
    };
    let result = match column.to_str() {
        Some(key) => process(Path::new(input), Path::new(output), key),
        None => Err(CsvFailure {
            code: 64,
            label: "invalid_key_utf8",
            record: None,
        }),
    };
    match result {
        Ok(count) => {
            println!("{{\"{report_field}\":{count}}}");
            ExitCode::SUCCESS
        }
        Err(CsvFailure {
            code,
            label,
            record,
        }) => {
            let line = record.map_or_else(|| "null".to_owned(), |value| value.to_string());
            eprintln!("{{\"error\":\"{label}\",\"record\":{line}}}");
            ExitCode::from(code)
        }
    }
}

pub fn header_column(mut row: &[u8], key: &[u8]) -> Result<usize, &'static str> {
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
