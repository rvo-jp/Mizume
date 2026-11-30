//! Two controls for validated export with an atomic named-file replacement.
use file_projection_rust::{
    FILE_LIMIT, FileError, StlProblem, open_input, prepare_output, report_stl_result, scan_stl,
};
use std::io::{self, ErrorKind, Read, Seek, Write};
use std::path::Path;
use std::process::ExitCode;

struct StageAsRead<R, W> {
    input: R,
    output: W,
    remaining: u64,
    exceeded: bool,
}

impl<R: Read, W: Write> Read for StageAsRead<R, W> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let count = self.input.read(buffer)?;
        if count as u64 > self.remaining {
            self.exceeded = true;
            return Err(ErrorKind::FileTooLarge.into());
        }
        self.output.write_all(&buffer[..count])?;
        self.remaining -= count as u64;
        Ok(count)
    }
}

fn validate_and_stage(
    mut input: impl Read,
    destination: &Path,
    single_pass: bool,
) -> Result<u64, StlProblem> {
    let mut stage = prepare_output(destination)?;
    let triangles = if single_pass {
        let mut reader = StageAsRead {
            input,
            output: stage.as_file_mut(),
            remaining: FILE_LIMIT,
            exceeded: false,
        };
        let checked = scan_stl(&mut reader);
        if reader.exceeded {
            return Err(StlProblem::File(FileError::Limit));
        }
        checked?
    } else {
        let count = io::copy(&mut input.by_ref().take(FILE_LIMIT), stage.as_file_mut())?;
        if count == FILE_LIMIT && input.read(&mut [0])? != 0 {
            return Err(StlProblem::File(FileError::Limit));
        }
        stage.as_file_mut().rewind()?;
        scan_stl(stage.as_file_mut())?
    };
    stage.persist(destination).map_err(|error| error.error)?;
    Ok(triangles)
}

fn main() -> ExitCode {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let [mode, source, destination] = arguments.as_slice() else {
        return 64.into();
    };
    let single_pass = match mode.to_str() {
        Some("one-pass") => true,
        Some("stage-then-check") => false,
        _ => return 64.into(),
    };
    let destination = Path::new(destination);
    let result = if source == "-" {
        validate_and_stage(io::stdin().lock(), destination, single_pass)
    } else {
        open_input(Path::new(source))
            .map_err(StlProblem::File)
            .and_then(|file| validate_and_stage(file, destination, single_pass))
    };
    report_stl_result(result, false)
}
