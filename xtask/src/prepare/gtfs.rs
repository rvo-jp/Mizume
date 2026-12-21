use crate::support::{bounded, digest, new_file};
use anyhow::{Context, Result, ensure};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    fs::File,
    path::Path,
};

const TABLE_LIMIT: u64 = 2 << 20;

fn table<const N: usize>(
    archive: &rawzip::ZipSliceArchive<Vec<u8>>,
    name: &str,
    fields: [&str; N],
) -> Result<BTreeMap<String, [String; N]>> {
    let mut entries = archive.entries();
    let mut selected = None;
    while let Some(entry) = entries.next_entry()? {
        if entry.file_path().as_ref() == name.as_bytes() {
            ensure!(selected.is_none(), "duplicate archive entry: {name}");
            selected = Some(entry);
        }
    }
    let member = selected.with_context(|| format!("missing archive entry: {name}"))?;
    ensure!(
        member.uncompressed_size_hint() <= TABLE_LIMIT,
        "input exceeds byte limit: {name}"
    );
    let entry = archive.get_entry(member.wayfinder())?;
    let header = entry.local_header();
    ensure!(
        header.file_path().as_ref() == name.as_bytes()
            && header.compression_method() == member.compression_method(),
        "inconsistent local archive header: {name}"
    );
    let data = match member.compression_method() {
        rawzip::CompressionMethod::STORE => {
            bounded(entry.verifying_reader(entry.data()), TABLE_LIMIT)?
        }
        rawzip::CompressionMethod::DEFLATE => {
            let expanded = flate2::bufread::DeflateDecoder::new(entry.data());
            bounded(entry.verifying_reader(expanded), TABLE_LIMIT)?
        }
        _ => anyhow::bail!("unsupported compression method: {name}"),
    };
    let data = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&data);
    check_quotes(data).with_context(|| format!("invalid CSV in {name}"))?;
    let mut reader = csv::Reader::from_reader(data);
    let header = reader.headers()?;
    ensure!(
        header.iter().collect::<HashSet<_>>().len() == header.len(),
        "duplicate header: {name}"
    );
    let indexes = fields
        .iter()
        .map(|field| {
            header
                .iter()
                .position(|value| &value == field)
                .with_context(|| format!("missing {field} in {name}"))
        })
        .collect::<Result<Vec<_>>>()?;
    let mut rows = BTreeMap::new();
    for row in reader.records() {
        let row = row?;
        let values = std::array::from_fn(|i| row[indexes[i]].to_owned());
        ensure!(
            !values[0].is_empty() && rows.insert(values[0].clone(), values).is_none(),
            "empty or duplicate {} in {name}",
            fields[0]
        );
    }
    Ok(rows)
}

// The CSV reader handles records and UTF-8. Reject unterminated fields and
// trailing bytes after a closing quote before using its permissive decoder.
fn check_quotes(data: &[u8]) -> Result<()> {
    enum Field {
        Start,
        Text,
        Quoted,
        Closed,
    }

    use Field::*;
    let mut field = Start;
    for &byte in data {
        field = match (field, byte) {
            (Start | Closed, b'"') => Quoted,
            (Quoted, b'"') => Closed,
            (Quoted, _) => Quoted,
            (_, b',' | b'\r' | b'\n') => Start,
            (Closed, _) => anyhow::bail!("expected separator after a quoted field"),
            _ => Text,
        };
    }
    ensure!(!matches!(field, Quoted), "unterminated quoted field");
    Ok(())
}

fn station_root<'a>(
    input: &'a str,
    stops: &'a BTreeMap<String, [String; 3]>,
    known: &mut HashMap<&'a str, &'a str>,
) -> Result<&'a str> {
    let mut current = input;
    let mut visited = HashSet::new();
    while !current.is_empty() {
        if let Some(&root) = known.get(current) {
            current = root;
            break;
        }
        let [_, kind, parent] = stops
            .get(current)
            .with_context(|| format!("unknown stop: {current}"))?;
        ensure!(visited.insert(current), "cyclic stop hierarchy: {input}");
        if kind == "1" {
            break;
        }
        current = parent;
    }
    known.extend(visited.into_iter().map(|stop| (stop, current)));
    Ok(current)
}

#[derive(Ord, PartialOrd, Eq, PartialEq)]
struct Arc<'a> {
    source: &'a str,
    target: &'a str,
    pathway: &'a str,
    reverse: bool,
    facility: &'a str,
    mode: u32,
}

pub fn gtfs(feed: &Path, expected: &str, station: &str, output: &Path) -> Result<()> {
    let source = bounded(File::open(feed)?, 64 << 20)?;
    let feed_digest = digest(&source);
    ensure!(
        feed_digest.eq_ignore_ascii_case(expected),
        "sha256_mismatch"
    );
    let archive = rawzip::ZipArchive::from_slice(source)?;
    let stops = table(
        &archive,
        "stops.txt",
        ["stop_id", "location_type", "parent_station"],
    )?;
    let facilities = table(&archive, "facilities.txt", ["facility_id"])?;
    let pathways = table(
        &archive,
        "pathways.txt",
        [
            "pathway_id",
            "from_stop_id",
            "to_stop_id",
            "facility_id",
            "pathway_mode",
            "is_bidirectional",
        ],
    )?;
    ensure!(
        stops.get(station).is_some_and(|row| row[1] == "1"),
        "station_not_in_feed"
    );
    let mut roots = HashMap::new();
    let mut arcs = Vec::new();
    let mut cross_boundary = 0;
    for [pathway, source, target, facility, mode, direction] in pathways.values() {
        ensure!(
            source != target
                && [source, target].iter().all(|endpoint| {
                    stops
                        .get(*endpoint)
                        .is_some_and(|row| matches!(row[1].as_str(), "" | "0" | "2" | "3" | "4"))
                }),
            "invalid pathway endpoints: {pathway}"
        );
        ensure!(
            facility.is_empty() || facilities.contains_key(facility),
            "unknown pathway facility: {pathway}"
        );
        ensure!(
            matches!(mode.as_str(), "1" | "2" | "3" | "4" | "5" | "6" | "7")
                && matches!(direction.as_str(), "0" | "1"),
            "invalid pathway mode or direction: {pathway}"
        );
        ensure!(
            mode != "7" || direction != "1",
            "bidirectional exit gate: {pathway}"
        );
        let source_here = station_root(source, &stops, &mut roots)? == station;
        let target_here = station_root(target, &stops, &mut roots)? == station;
        if !source_here || !target_here {
            cross_boundary += u32::from(source_here != target_here);
            continue;
        }
        let mode = mode.parse()?;
        arcs.push(Arc {
            source,
            target,
            pathway,
            reverse: false,
            facility,
            mode,
        });
        if direction == "1" {
            arcs.push(Arc {
                source: target,
                target: source,
                pathway,
                reverse: true,
                facility,
                mode,
            });
        }
    }
    ensure!(!arcs.is_empty(), "no_station_pathways");
    arcs.sort_unstable();
    let vertices = arcs
        .iter()
        .flat_map(|edge| [edge.source, edge.target])
        .collect::<BTreeSet<_>>();
    let facilities = arcs
        .iter()
        .map(|edge| edge.facility)
        .filter(|label| !label.is_empty())
        .collect::<BTreeSet<_>>();
    let pathways = arcs
        .iter()
        .map(|edge| edge.pathway)
        .collect::<BTreeSet<_>>();
    ensure!(
        vertices.len() <= 256 && arcs.len() <= 8192,
        "station_capacity_exceeded"
    );

    let mut labels = Vec::new();
    let mut offsets = vec![0];
    for label in std::iter::once(station)
        .chain(vertices.iter().copied())
        .chain(facilities.iter().copied())
        .chain(pathways.iter().copied())
    {
        ensure!(
            (1..=512).contains(&label.len()) && !label.bytes().any(|b| b < 32 || b == 127),
            "id_incompatible_with_station_report"
        );
        labels.extend_from_slice(label.as_bytes());
        offsets.push(labels.len() as u32);
    }
    ensure!(
        labels.len() as u64 <= TABLE_LIMIT,
        "station_labels_capacity_exceeded"
    );
    let vertex_ids: BTreeMap<_, _> = vertices.iter().copied().zip(0u32..).collect();
    let facility_ids: BTreeMap<_, _> = facilities.iter().copied().zip(1u32..).collect();
    let pathway_ids: BTreeMap<_, _> = pathways.iter().copied().zip(0u32..).collect();
    let mut graph = b"MZP2".to_vec();
    append_numbers(
        &mut graph,
        [
            vertices.len() as u32,
            arcs.len() as u32,
            facilities.len() as u32,
            pathways.len() as u32,
            cross_boundary,
            labels.len() as u32,
        ],
    );
    graph.extend_from_slice(feed_digest.as_bytes());
    for edge in &arcs {
        append_numbers(
            &mut graph,
            [
                vertex_ids[edge.source],
                vertex_ids[edge.target],
                facility_ids.get(edge.facility).copied().unwrap_or(0),
                edge.mode,
                pathway_ids[edge.pathway],
                u32::from(edge.reverse),
            ],
        );
    }
    append_numbers(&mut graph, offsets);
    graph.extend_from_slice(&labels);
    new_file(output, &graph)?;
    println!(
        "{}",
        serde_json::json!({
            "graph_sha256": digest(&graph), "feed_sha256": feed_digest, "vertices": vertices.len(),
            "arcs": arcs.len(), "facilities": facilities.len(), "pathways": pathways.len(),
            "cross_boundary_rows_excluded": cross_boundary,
        })
    );
    Ok(())
}

fn append_numbers(bytes: &mut Vec<u8>, values: impl IntoIterator<Item = u32>) {
    for value in values {
        bytes.extend_from_slice(&value.to_le_bytes());
    }
}
