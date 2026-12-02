"""Prepare an approved station graph from the MBTA GTFS archive."""

import argparse
from collections import namedtuple
import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import zipfile


MAX_FEED = 64 * 1024 * 1024
MAX_TABLE = 2 * 1024 * 1024
MAX_ID_BYTES = 512
GraphHeader = struct.Struct("<4s6I64s")
ArcRecord = struct.Struct("<6I")
Arc = namedtuple("Arc", "source target pathway reverse facility mode")


def bounded_bytes(path, limit):
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise ValueError(f"input exceeds {limit} bytes: {path.name}")
    return value


def approved(data, expected):
    digest = sha256(data).hexdigest()
    if digest != expected.lower():
        raise ValueError("sha256_mismatch")
    return digest


def table(archive, name, required, key):
    names = [entry for entry in archive.infolist() if entry.filename == name]
    if len(names) != 1 or names[0].file_size > MAX_TABLE:
        raise ValueError(f"expected one bounded {name}")
    with archive.open(names[0]) as source:
        data = source.read(MAX_TABLE + 1)
    if len(data) > MAX_TABLE:
        raise ValueError(f"input exceeds {MAX_TABLE} bytes: {name}")
    stream = io.StringIO(data.decode("utf-8-sig"), newline="")
    rows = csv.DictReader(stream, strict=True)
    fields = rows.fieldnames or []
    if len(set(fields)) != len(fields) or not set(required) <= set(fields):
        raise ValueError(f"invalid header in {name}")
    keyed = {}
    for row in rows:
        if None in row or None in row.values() or not row[key] or row[key] in keyed:
            raise ValueError(f"invalid or duplicate {key} in {name}: line {rows.line_num}")
        keyed[row[key]] = row
    return keyed


def prepare(feed, expected, station, output):
    source = bounded_bytes(feed, MAX_FEED)
    feed_digest = approved(source, expected)
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        stops = table(archive, "stops.txt", ("stop_id", "location_type", "parent_station"), "stop_id")
        facilities = table(archive, "facilities.txt", ("facility_id",), "facility_id")
        rows = table(archive, "pathways.txt",
                     ("pathway_id", "from_stop_id", "to_stop_id", "facility_id", "pathway_mode", "is_bidirectional"),
                     "pathway_id")

    if station not in stops or stops[station]["location_type"] != "1":
        raise ValueError("station_not_in_feed")
    stations = {}

    def root(stop):
        visited = set()
        current = stop
        while current:
            if current in stations:
                current = stations[current]
                break
            if current in visited or current not in stops:
                raise ValueError(f"unknown or cyclic stop hierarchy: {stop}")
            visited.add(current)
            row = stops[current]
            if row["location_type"] == "1":
                break
            current = row["parent_station"]
        for item in visited:
            stations[item] = current
        return current

    arcs = []
    cross_boundary = 0
    for pathway, row in rows.items():
        source_id, target_id = row["from_stop_id"], row["to_stop_id"]
        facility = row["facility_id"]
        raw_mode, direction = row["pathway_mode"], row["is_bidirectional"]
        if source_id == target_id or any(
            endpoint not in stops or stops[endpoint]["location_type"] not in ("", "0", "2", "3", "4")
            for endpoint in (source_id, target_id)
        ):
            raise ValueError(f"invalid pathway endpoints: {pathway}")
        if facility and facility not in facilities:
            raise ValueError(f"unknown pathway facility: {pathway}")
        if raw_mode not in ("1", "2", "3", "4", "5", "6", "7") or direction not in ("0", "1"):
            raise ValueError(f"invalid pathway mode or direction: {pathway}")
        if raw_mode == "7" and direction == "1":
            raise ValueError(f"bidirectional exit gate: {pathway}")
        roots = (root(source_id), root(target_id))
        if roots != (station, station):
            cross_boundary += roots.count(station) == 1
            continue
        arcs.append(Arc(source_id, target_id, pathway, False, facility, int(raw_mode)))
        if direction == "1":
            arcs.append(Arc(target_id, source_id, pathway, True, facility, int(raw_mode)))

    if not arcs:
        raise ValueError("no_station_pathways")
    arcs.sort()
    vertices = sorted({edge.source for edge in arcs} | {edge.target for edge in arcs})
    labels = sorted({edge.facility for edge in arcs if edge.facility})
    if len(vertices) > 256 or len(arcs) > 8192:
        raise ValueError("station_capacity_exceeded")

    pathways = sorted({edge.pathway for edge in arcs})
    packed_labels = bytearray()
    offsets = [0]
    for label in (station, *vertices, *labels, *pathways):
        encoded = label.encode("utf-8")
        if not 1 <= len(encoded) <= MAX_ID_BYTES or any(byte < 32 or byte == 127 for byte in encoded):
            raise ValueError("id_incompatible_with_station_report")
        packed_labels.extend(encoded)
        offsets.append(len(packed_labels))
    if len(packed_labels) > MAX_TABLE:
        raise ValueError("station_labels_capacity_exceeded")

    vertex_ids = {label: index for index, label in enumerate(vertices)}
    facility_ids = {label: index for index, label in enumerate(labels, 1)}
    pathway_ids = {label: index for index, label in enumerate(pathways)}
    graph = GraphHeader.pack(b"MZP2", len(vertices), len(arcs), len(labels), len(pathways),
                             cross_boundary, len(packed_labels), feed_digest.encode("ascii"))
    graph += b"".join(ArcRecord.pack(vertex_ids[edge.source], vertex_ids[edge.target],
                                   facility_ids.get(edge.facility, 0), edge.mode,
                                   pathway_ids[edge.pathway], edge.reverse) for edge in arcs)
    graph += struct.pack(f"<{len(offsets)}I", *offsets) + packed_labels
    with tempfile.TemporaryDirectory(prefix=".station-pathways-", dir=output.parent) as temp:
        stage = Path(temp) / "station"
        stage.write_bytes(graph)
        os.link(stage, output)
    return {"graph_sha256": sha256(graph).hexdigest(), "feed_sha256": feed_digest, "vertices": len(vertices),
            "arcs": len(arcs), "facilities": len(labels), "pathways": len(pathways),
            "cross_boundary_rows_excluded": cross_boundary}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("feed", type=Path)
    cli.add_argument("expected", help="approved feed SHA-256")
    cli.add_argument("station")
    cli.add_argument("output", type=Path, help="new graph file")
    args = cli.parse_args()
    try:
        result = prepare(**vars(args))
    except (OSError, ValueError, csv.Error, zipfile.BadZipFile, struct.error) as error:
        cli.exit(65, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
