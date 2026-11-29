use crate::FileError;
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
    let args: Vec<_> = env::args_os().skip(1).collect();
    let help = "Usage: csv-redact INPUT OUTPUT COLUMN\n       csv-redact --help\n";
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
        Some(key) => redact(Path::new(input), Path::new(output), key),
        None => Err(CsvFailure {
            code: 64,
            label: "invalid_key_utf8",
            record: None,
        }),
    };
    match result {
        Ok(masked) => {
            println!("{{\"masked\":{masked}}}");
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
