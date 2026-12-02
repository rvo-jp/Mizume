use sha2::{Digest, Sha256};
use std::{
    collections::VecDeque,
    env,
    fs::{self, File, Metadata},
    io::{self, Read, Write},
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::Path,
    process::ExitCode,
};
use tempfile::NamedTempFile;

const HEADER_BYTES: usize = 92;
const ARC_BYTES: usize = 24;
const MAX_VERTICES: usize = 256;
const MAX_ARCS: usize = 8192;
const MAX_LABEL_BYTES: usize = 2 * 1024 * 1024;
const MAX_ID_BYTES: usize = 512;
const MAX_FILE: usize =
    HEADER_BYTES + ARC_BYTES * MAX_ARCS + 4 * (MAX_VERTICES + 2 * MAX_ARCS + 2) + MAX_LABEL_BYTES;
const USAGE: &str =
    "Usage: gtfs-pathway-audit [--check single|scenarios] GRAPH OUTPUT EXPECTED_SHA256 ORIGIN DESTINATION CLOSED_FACILITY_OR_SCENARIOS";

#[derive(Clone, Copy)]
struct Failure(u8, Option<&'static str>);

impl From<io::Error> for Failure {
    fn from(_: io::Error) -> Self {
        Self(74, None)
    }
}

const INVALID_GRAPH: Failure = Failure(65, Some("invalid_graph"));
const INVALID_ARCS: Failure = Failure(65, Some("invalid_arcs"));
const INVALID_QUERY: Failure = Failure(64, Some("id_not_covered"));
const INVALID_LABELS: Failure = Failure(65, Some("invalid_labels"));
const INVALID_SCENARIOS: Failure = Failure(64, Some("invalid_scenarios"));

fn word(bytes: &[u8], offset: usize) -> usize {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap()) as usize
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
    pathway: usize,
    reverse: bool,
}

fn itinerary(facilities: &[&str], request: &[u8], batch: bool) -> Result<Vec<[usize; 2]>, Failure> {
    let lookup = |label: &[u8]| {
        if label.is_empty() {
            Some(0)
        } else {
            facilities
                .binary_search_by(|v| v.as_bytes().cmp(label))
                .ok()
                .map(|index| index + 1)
        }
    };
    if !batch {
        return Ok(vec![[lookup(request).ok_or(INVALID_QUERY)?, 0]]);
    }
    if request.is_empty() || request.len() > 8208 {
        return Err(INVALID_SCENARIOS);
    }
    let rows = request.strip_suffix(b"\n").unwrap_or(request);
    let mut scenarios = Vec::new();
    for row in rows.split(|&byte| byte == b'\n') {
        let Some(split) = row.iter().position(|&byte| byte == b'\t') else {
            return Err(INVALID_SCENARIOS);
        };
        let a = lookup(&row[..split]).ok_or(INVALID_SCENARIOS)?;
        let b = lookup(&row[split + 1..]).ok_or(INVALID_SCENARIOS)?;
        if (b != 0 && (a == 0 || a == b)) || scenarios.len() == 8 {
            return Err(INVALID_SCENARIOS);
        }
        scenarios.push([a, b]);
    }
    Ok(scenarios)
}

fn report(
    bytes: &[u8],
    approval: &str,
    first: &[u8],
    last: &[u8],
    closure: &[u8],
    batch: bool,
) -> Result<Vec<u8>, Failure> {
    let (vertices, arc_count, facility_count, pathway_count, boundary, label_bytes) = (
        word(bytes, 4),
        word(bytes, 8),
        word(bytes, 12),
        word(bytes, 16),
        word(bytes, 20),
        word(bytes, 24),
    );
    if &bytes[..4] != b"MZP2"
        || !(1..=MAX_VERTICES).contains(&vertices)
        || arc_count > MAX_ARCS
        || facility_count > arc_count
        || pathway_count > arc_count
        || boundary > i32::MAX as usize
        || label_bytes > MAX_LABEL_BYTES
    {
        return Err(INVALID_GRAPH);
    }
    let label_count = 1 + vertices + facility_count + pathway_count;
    let data_offset = HEADER_BYTES + ARC_BYTES * arc_count;
    let pool = data_offset + 4 * (label_count + 1);
    if bytes.len() != pool + label_bytes {
        return Err(INVALID_GRAPH);
    }
    let feed = std::str::from_utf8(&bytes[28..92]).map_err(|_| INVALID_LABELS)?;
    if arg_digest(feed).is_none()
        || word(bytes, data_offset) != 0
        || word(bytes, data_offset + 4 * label_count) != label_bytes
    {
        return Err(INVALID_LABELS);
    }
    let mut labels = Vec::with_capacity(label_count);
    for index in 0..label_count {
        let start = word(bytes, data_offset + 4 * index);
        let end = word(bytes, data_offset + 4 * (index + 1));
        if start >= end || end > label_bytes || end - start > MAX_ID_BYTES {
            return Err(INVALID_LABELS);
        }
        let label = &bytes[pool + start..pool + end];
        if label.iter().any(|&byte| byte < 32 || byte == 127) {
            return Err(INVALID_LABELS);
        }
        labels.push(std::str::from_utf8(label).map_err(|_| INVALID_LABELS)?);
    }
    let facility_start = vertices + 1;
    let pathway_start = facility_start + facility_count;
    let stops = &labels[1..facility_start];
    let facilities = &labels[facility_start..pathway_start];
    let pathways = &labels[pathway_start..];
    if [stops, facilities, pathways]
        .iter()
        .any(|part| part.windows(2).any(|pair| pair[0] >= pair[1]))
    {
        return Err(INVALID_LABELS);
    }
    let get_id = |labels: &[&str], arg: &[u8]| {
        labels
            .binary_search_by(|label| label.as_bytes().cmp(arg))
            .map_err(|_| INVALID_QUERY)
    };
    let (first, last) = (get_id(stops, first)?, get_id(stops, last)?);
    let mut arcs = Vec::with_capacity(arc_count);
    let mut first_out = vec![arc_count; vertices + 1];
    let mut next = 0;
    for row in bytes[HEADER_BYTES..data_offset].chunks_exact(ARC_BYTES) {
        let direction = word(row, 20);
        let arc = Arc {
            from: word(row, 0),
            to: word(row, 4),
            facility: word(row, 8),
            mode: word(row, 12),
            pathway: word(row, 16),
            reverse: direction == 1,
        };
        if arc.from >= vertices
            || arc.to >= vertices
            || arc.facility > facility_count
            || !(1..=7).contains(&arc.mode)
            || arc.pathway >= pathway_count
            || direction > 1
            || (arc.mode == 7 && arc.reverse)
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

    let scenarios = itinerary(facilities, closure, batch)?;
    let mut report = Vec::new();
    let resolve = |number| {
        if number == 0 {
            ""
        } else {
            facilities[number - 1]
        }
    };
    if batch {
        writeln!(report,
            "audit-batch\t1\tstation-induced\twalk-elevator-fare-gates-v1\t{feed}\t{approval}\t{}\t{}\t{}\t{boundary}\t{}",
            labels[0], stops[first], stops[last], scenarios.len())?;
    }
    let mut before = vec![None; vertices];
    let mut frontier = VecDeque::with_capacity(vertices);
    let mut path = Vec::with_capacity(vertices);
    for (scenario, [a, b]) in scenarios.into_iter().enumerate() {
        before.fill(None);
        before[first] = Some(arc_count);
        frontier.clear();
        frontier.push_back(first);
        while before[last].is_none() {
            let Some(now) = frontier.pop_front() else {
                break;
            };
            for (index, arc) in arcs
                .iter()
                .enumerate()
                .take(first_out[now + 1])
                .skip(first_out[now])
            {
                if matches!(arc.mode, 1 | 5 | 6 | 7)
                    && (a == 0 || a != arc.facility)
                    && (b == 0 || b != arc.facility)
                    && before[arc.to].is_none()
                {
                    before[arc.to] = Some(index);
                    frontier.push_back(arc.to);
                }
            }
        }
        let found = before[last].is_some();
        let status = if found { "reachable" } else { "unreachable" };
        if batch {
            writeln!(
                report,
                "scenario\t{}\t{}\t{}\t{status}",
                scenario + 1,
                resolve(a),
                resolve(b)
            )?;
        } else {
            writeln!(report,
                "audit\t1\tstation-induced\twalk-elevator-fare-gates-v1\t{feed}\t{approval}\t{}\t{}\t{}\t{}\t{boundary}\t{status}",
                labels[0], stops[first], stops[last], resolve(a))?;
        }
        if found {
            path.clear();
            let mut current = last;
            while current != first {
                let arc = arcs[before[current].unwrap()];
                path.push(arc);
                current = arc.from;
            }
            for arc in path.iter().rev() {
                let direction = if arc.reverse { "reverse" } else { "forward" };
                writeln!(
                    report,
                    "edge\t{}\t{}\t{}\t{}\t{direction}",
                    pathways[arc.pathway],
                    stops[arc.from],
                    stops[arc.to],
                    resolve(arc.facility)
                )?;
            }
        } else {
            for (vertex, reached) in before.iter().enumerate() {
                if reached.is_some() {
                    writeln!(report, "stop\t{}", stops[vertex])?;
                }
            }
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
        let (batch, positional) = match args.as_slice() {
            [flag, mode, rest @ ..] if flag == "--check" && mode == "scenarios" => (true, rest),
            [flag, mode, rest @ ..] if flag == "--check" && mode == "single" => (false, rest),
            [flag, ..] if flag == "--check" => return None,
            rest => (false, rest),
        };
        let [source, output, approval, first, last, closed] = positional else {
            return None;
        };
        let Some((approval, digest)) = approval
            .to_str()
            .and_then(|text| arg_digest(text).map(|digest| (text, digest)))
        else {
            return Some(Err(Failure(64, Some("invalid_sha256"))));
        };
        Some(
            approve(Path::new(source), &digest).and_then(|(bytes, input)| {
                let outcome = report(
                    &bytes,
                    approval,
                    first.as_bytes(),
                    last.as_bytes(),
                    closed.as_bytes(),
                    batch,
                )?;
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
