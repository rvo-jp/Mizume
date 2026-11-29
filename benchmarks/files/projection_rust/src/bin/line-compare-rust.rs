use file_projection_rust::{FileError, LineCursor, paths};
use std::{path::Path, process::ExitCode};

const HELP: &str =
    "Usage: line-compare LEFT RIGHT\n       line-compare --help\nUse - for one standard input.\n";

fn compare(left: &Path, right: &Path) -> Result<bool, FileError> {
    let is_dash = |path: &Path| path.as_os_str() == "-";
    if is_dash(left) && is_dash(right) {
        return Err(FileError::Io);
    }
    let open = |path: &Path| {
        if is_dash(path) {
            LineCursor::open_stdin()
        } else {
            LineCursor::open(path)
        }
    };
    let mut left = open(left)?;
    let mut right = open(right)?;
    let (mut matched, mut changed, mut left_only, mut right_only) = (0u64, 0u64, 0u64, 0u64);
    let mut position = 0u64;
    let mut first = None;
    loop {
        let a = left.next_row()?;
        let b = right.next_row()?;
        if a.is_none() && b.is_none() {
            break;
        }
        position += 1;
        match (a, b) {
            (Some(a), Some(b)) if a == b => {
                matched += 1;
                continue;
            }
            (Some(_), Some(_)) => changed += 1,
            (Some(_), None) => left_only += 1,
            (None, Some(_)) => right_only += 1,
            (None, None) => unreachable!("the streams both ended"),
        }
        first.get_or_insert(position);
    }
    let at = first.map_or_else(|| "null".to_owned(), |position| position.to_string());
    println!(
        "{{\"matched\":{matched},\"changed\":{changed},\"left_only\":{left_only},\"right_only\":{right_only},\"first_difference\":{at}}}"
    );
    Ok(first.is_some())
}

fn main() -> ExitCode {
    let [left, right] = match paths(HELP) {
        Ok(paths) => paths,
        Err(status) => return status.into(),
    };
    match compare(&left, &right) {
        Ok(changed) => u8::from(changed).into(),
        Err(error) => {
            let (label, status) = error.diagnostic();
            eprintln!("{{\"error\":\"{label}\"}}");
            status.into()
        }
    }
}
