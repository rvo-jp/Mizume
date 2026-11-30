use crate::{FILE_LIMIT, FileError};
use std::io::{self, BufReader, ErrorKind, Read};
use std::process::ExitCode;

pub struct Invalid {
    reason: &'static str,
    triangle: Option<u64>,
    value: Option<u64>,
}

pub enum Problem {
    Content(Invalid),
    File(FileError),
}

impl From<io::Error> for Problem {
    fn from(_: io::Error) -> Self {
        Self::File(FileError::Io)
    }
}

fn invalid(reason: &'static str, triangle: Option<u64>, value: Option<u64>) -> Problem {
    Problem::Content(Invalid {
        reason,
        triangle,
        value,
    })
}

fn read_block(reader: &mut impl Read, block: &mut [u8]) -> io::Result<usize> {
    let mut used = 0;
    while used < block.len() {
        match reader.read(&mut block[used..]) {
            Ok(0) => break,
            Ok(count) => used += count,
            Err(error) if error.kind() == ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
    Ok(used)
}

pub fn scan(input: impl Read) -> Result<u64, Problem> {
    let mut reader = BufReader::with_capacity(32 * 1024, input.take(FILE_LIMIT + 1));
    let mut header = [0u8; 84];
    if read_block(&mut reader, &mut header)? != header.len() {
        return Err(invalid("truncated_header", None, None));
    }
    let triangles = u64::from(u32::from_le_bytes(header[80..].try_into().unwrap()));
    if triangles > (FILE_LIMIT - 84) / 50 {
        return Err(invalid("declared_triangle_limit", None, None));
    }
    let mut facet = [0u8; 50];
    for triangle in 1..=triangles {
        match read_block(&mut reader, &mut facet)? {
            0 => return Err(invalid("missing_triangle", Some(triangle), None)),
            50 => {}
            _ => return Err(invalid("truncated_triangle", Some(triangle), None)),
        }
        for (index, word) in facet[..48].chunks_exact(4).enumerate() {
            let value = f32::from_le_bytes(word.try_into().unwrap());
            if !value.is_finite() {
                return Err(invalid(
                    "non_finite_value",
                    Some(triangle),
                    Some((index + 1) as u64),
                ));
            }
        }
    }
    if read_block(&mut reader, &mut facet[..1])? != 0 {
        return Err(invalid("trailing_bytes", None, None));
    }
    Ok(triangles)
}

fn nullable(value: Option<u64>) -> String {
    value.map_or_else(|| "null".to_owned(), |value| value.to_string())
}

pub fn report_stl_result(result: Result<u64, Problem>, report_success: bool) -> ExitCode {
    match result {
        Ok(triangles) => {
            if report_success {
                println!("{{\"triangles\":{triangles}}}");
            }
            ExitCode::SUCCESS
        }
        Err(Problem::Content(problem)) => {
            eprintln!(
                "{{\"error\":\"{}\",\"triangle\":{},\"value\":{}}}",
                problem.reason,
                nullable(problem.triangle),
                nullable(problem.value),
            );
            65.into()
        }
        Err(Problem::File(problem)) => {
            let (diagnostic, status) = problem.diagnostic();
            eprintln!("{{\"error\":\"{diagnostic}\"}}");
            status.into()
        }
    }
}
