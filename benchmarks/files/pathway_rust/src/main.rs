use sha2::{Digest, Sha256};
use std::{
    collections::VecDeque,
    env,
    fs::{self, File, Metadata},
    io::{self, Read, Write},
    os::unix::fs::MetadataExt,
    path::Path,
    process::ExitCode,
};
use tempfile::NamedTempFile;

const HEADER_BYTES: usize = 48;
const ARC_BYTES: usize = 16;
const MAX_VERTICES: usize = 256;
const MAX_ARCS: usize = 8192;
const MAX_FILE: usize = HEADER_BYTES + ARC_BYTES * MAX_ARCS;
const USAGE: &str =
    "Usage: gtfs-pathway-audit GRAPH OUTPUT EXPECTED_SHA256 FIRST LAST CLOSED_FACILITY";

#[derive(Clone, Copy)]
struct Failure(u8, Option<&'static str>);

impl From<io::Error> for Failure {
    fn from(_: io::Error) -> Self {
        Self(74, None)
    }
}

const INVALID_GRAPH: Failure = Failure(65, Some("invalid_graph"));
const INVALID_ARCS: Failure = Failure(65, Some("invalid_arcs"));
const INVALID_QUERY: Failure = Failure(64, Some("invalid_query"));

fn word(bytes: &[u8], offset: usize) -> usize {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap()) as usize
}

fn arg_size(value: &str) -> Option<usize> {
    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    value.parse().ok()
}

fn arg_digest(value: &str) -> Option<[u8; 32]> {
    if value.len() != 64 || !value.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return None;
    }
    let mut result = [0; 32];
    for (index, byte) in result.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&value[2 * index..2 * index + 2], 16).ok()?;
    }
    Some(result)
}

fn approve(path: &Path, expected: &[u8; 32]) -> Result<(Vec<u8>, Metadata), Failure> {
    let mut input = File::open(path)?;
    let metadata = input.metadata()?;
    if !metadata.is_file() {
        return Err(Failure(74, None));
    }
    if !(HEADER_BYTES as u64..=MAX_FILE as u64).contains(&metadata.len()) {
        return Err(INVALID_GRAPH);
    }
    let mut bytes = vec![0; metadata.len() as usize];
    input.read_exact(&mut bytes)?;
    if Sha256::digest(&bytes)[..] != expected[..] {
        return Err(Failure(65, Some("sha256_mismatch")));
    }
    Ok((bytes, metadata))
}

#[derive(Clone, Copy)]
struct Arc {
    from: usize,
    to: usize,
    facility: usize,
    mode: usize,
}

fn report(bytes: &[u8], first: usize, last: usize, closed: usize) -> Result<Vec<u8>, Failure> {
    let (vertices, arc_count, facility_count) = (word(bytes, 4), word(bytes, 8), word(bytes, 12));
    if &bytes[..4] != b"MZPA"
        || !(1..=MAX_VERTICES).contains(&vertices)
        || arc_count > MAX_ARCS
        || facility_count > MAX_ARCS
        || bytes.len() != HEADER_BYTES + ARC_BYTES * arc_count
    {
        return Err(INVALID_GRAPH);
    }
    if first >= vertices || last >= vertices || closed > facility_count {
        return Err(INVALID_QUERY);
    }
    let mut arcs = Vec::with_capacity(arc_count);
    let mut first_out = vec![arc_count; vertices + 1];
    let mut next = 0;
    for row in bytes[HEADER_BYTES..].chunks_exact(ARC_BYTES) {
        let arc = Arc {
            from: word(row, 0),
            to: word(row, 4),
            facility: word(row, 8),
            mode: word(row, 12),
        };
        if arc.from >= vertices
            || arc.to >= vertices
            || arc.facility > facility_count
            || !(1..=7).contains(&arc.mode)
            || arc.from + 1 < next
        {
            return Err(INVALID_ARCS);
        }
        if next <= arc.from {
            first_out[next..=arc.from].fill(arcs.len());
            next = arc.from + 1;
        }
        arcs.push(arc);
    }

    let mut before = vec![None; vertices];
    before[first] = Some(arc_count);
    let mut frontier = VecDeque::from([first]);
    while before[last].is_none() {
        let Some(now) = frontier.pop_front() else {
            break;
        };
        for index in first_out[now]..first_out[now + 1] {
            let arc = arcs[index];
            if matches!(arc.mode, 1 | 5 | 6 | 7)
                && (closed == 0 || closed != arc.facility)
                && before[arc.to].is_none()
            {
                before[arc.to] = Some(index);
                frontier.push_back(arc.to);
            }
        }
    }
    let mut report = Vec::new();
    if before[last].is_none() {
        writeln!(report, "unreachable")?;
        for (vertex, reached) in before.iter().enumerate() {
            if reached.is_some() {
                writeln!(report, "{vertex}")?;
            }
        }
    } else {
        writeln!(report, "reachable")?;
        let mut path = Vec::new();
        let mut current = last;
        while current != first {
            let index = before[current].unwrap();
            path.push(index);
            current = arcs[index].from;
        }
        for index in path.iter().rev() {
            writeln!(report, "{index}")?;
        }
    }
    Ok(report)
}

fn publish(path: &Path, input: &Metadata, report: &[u8]) -> Result<(), Failure> {
    let root = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temporary = NamedTempFile::new_in(root)?;
    temporary.write_all(report)?;
    match fs::symlink_metadata(path) {
        Ok(meta) if !meta.is_file() => return Err(Failure(65, Some("output_not_regular"))),
        Ok(meta) if (meta.dev(), meta.ino()) == (input.dev(), input.ino()) => {
            return Err(Failure(65, Some("output_input_alias")));
        }
        Ok(_) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    temporary
        .into_temp_path()
        .persist(path)
        .map_err(|error| Failure::from(error.error))?;
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--help" {
        println!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    let result = (|| {
        let [source, output, digest, first, last, closed] = args.as_slice() else {
            return None;
        };
        let digest = arg_digest(digest.to_str()?)?;
        let (first, last, closed) = (
            arg_size(first.to_str()?)?,
            arg_size(last.to_str()?)?,
            arg_size(closed.to_str()?)?,
        );
        Some(
            approve(Path::new(source), &digest).and_then(|(bytes, input)| {
                let outcome = report(&bytes, first, last, closed)?;
                publish(Path::new(output), &input, &outcome)
            }),
        )
    })();
    match result {
        None => {
            eprintln!("{USAGE}");
            ExitCode::from(64)
        }
        Some(Ok(())) => ExitCode::SUCCESS,
        Some(Err(Failure(code, diagnostic))) => {
            if let Some(name) = diagnostic {
                eprintln!("{{\"error\":\"{name}\"}}");
            }
            ExitCode::from(code)
        }
    }
}
