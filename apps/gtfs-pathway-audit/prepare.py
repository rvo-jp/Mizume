"""Prepare approved MBTA pathways and resolve a native report to GTFS IDs."""

import argparse
from collections import namedtuple
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import zipfile


PROJECTOR = "mbta-station-pathways-v1"
POLICY = "walk-elevator-fare-gates-v1"
MAX_FEED = 64 * 1024 * 1024
MAX_TABLE = 2 * 1024 * 1024
GraphHeader = struct.Struct("<4sIII32s")
ArcRecord = struct.Struct("<IIII")
Arc = namedtuple("Arc", "source target pathway reverse facility mode")
MAX_GRAPH = GraphHeader.size + 8192 * ArcRecord.size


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
    vertex_ids = {label: index for index, label in enumerate(vertices)}
    facility_ids = {label: index for index, label in enumerate(labels, 1)}
    meta = {
        "projector": PROJECTOR,
        "feed_sha256": feed_digest,
        "station": station,
        "cross_boundary_rows_excluded": cross_boundary,
        "stops": vertices,
        "facilities": labels,
        "arcs": [{"pathway": edge.pathway, "from": edge.source, "to": edge.target,
                  "reverse": edge.reverse, "facility": edge.facility or None} for edge in arcs],
    }
    metadata = (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(metadata) > MAX_TABLE:
        raise ValueError("station_labels_capacity_exceeded")
    graph = GraphHeader.pack(b"MZPA", len(vertices), len(arcs), len(labels), sha256(metadata).digest())
    graph += b"".join(ArcRecord.pack(vertex_ids[edge.source], vertex_ids[edge.target],
                                   facility_ids.get(edge.facility, 0), edge.mode) for edge in arcs)
    if output.exists() or output.is_symlink():
        raise ValueError("prepared output already exists")
    with tempfile.TemporaryDirectory(prefix=".station-pathways-", dir=output.parent) as temp:
        stage = Path(temp) / "station"
        stage.mkdir()
        (stage / "graph.bin").write_bytes(graph)
        (stage / "labels.json").write_bytes(metadata)
        stage.rename(output)
    return {"graph_sha256": sha256(graph).hexdigest(), "vertices": len(vertices), "arcs": len(arcs),
            "facilities": len(labels), "cross_boundary_rows_excluded": cross_boundary}


def report_rows(data, vertex_count, arc_count):
    if not data.endswith(b"\n"):
        raise ValueError("invalid_native_report")
    status, *rows = data[:-1].decode("ascii").split("\n")
    sizes = {"reachable": arc_count, "unreachable": vertex_count}
    if status not in sizes or len(rows) >= vertex_count:
        raise ValueError("invalid_native_report")
    ordinals = []
    for row in rows:
        if not row.isdecimal() or len(row) > 4:
            raise ValueError("invalid_native_report")
        value = int(row)
        if row != str(value) or value >= sizes[status]:
            raise ValueError("invalid_native_report")
        ordinals.append(value)
    return status, ordinals


def query(binary, prepared, expected, start, finish, closed):
    graph_path = prepared / "graph.bin"
    graph = bounded_bytes(graph_path, MAX_GRAPH)
    graph_digest = approved(graph, expected)
    labels = bounded_bytes(prepared / "labels.json", MAX_TABLE)
    magic, vertex_count, arc_count, facility_count, bound_labels = GraphHeader.unpack_from(graph)
    if magic != b"MZPA" or len(graph) != GraphHeader.size + arc_count * ArcRecord.size:
        raise ValueError("invalid_graph")
    if sha256(labels).digest() != bound_labels:
        raise ValueError("labels_sha256_mismatch")
    meta = json.loads(labels)
    if not isinstance(meta, dict) or meta.get("projector") != PROJECTOR:
        raise ValueError("unknown_projector")
    stops, facilities, arcs = (meta.get(key) for key in ("stops", "facilities", "arcs"))
    if (not isinstance(stops, list) or len(stops) != vertex_count
            or not isinstance(facilities, list) or len(facilities) != facility_count
            or not isinstance(arcs, list) or len(arcs) != arc_count
            or not isinstance(meta.get("station"), str) or not isinstance(meta.get("feed_sha256"), str)):
        raise ValueError("invalid_station_labels")
    if start not in stops or finish not in stops:
        raise ValueError("stop_not_covered")
    if closed is not None and closed not in facilities:
        raise ValueError("facility_not_covered")
    indices = [stops.index(start), stops.index(finish), 0 if closed is None else facilities.index(closed) + 1]
    with tempfile.TemporaryDirectory(prefix="mizume-pathways-query-") as temp:
        # The native process sees the same approved snapshot used to resolve its labels.
        snapshot = Path(temp) / "graph"
        snapshot.write_bytes(graph)
        report = Path(temp) / "report"
        result = subprocess.run([str(binary.resolve()), str(snapshot), str(report), graph_digest, *map(str, indices)],
                                capture_output=True, timeout=20)
        if result.returncode or result.stdout or result.stderr:
            raise ValueError(f"native exit {result.returncode}: {result.stderr.decode(errors='replace').strip()}")
        status, ordinals = report_rows(bounded_bytes(report, 8192), vertex_count, arc_count)
    result = {"feed_sha256": meta["feed_sha256"], "graph_sha256": graph_digest, "station": meta["station"],
              "policy": POLICY, "scope": "station-induced",
              "cross_boundary_rows_excluded": meta.get("cross_boundary_rows_excluded"),
              "from": start, "to": finish, "closed": closed, "result": status}
    if status == "reachable":
        result["pathways"] = [arcs[index] for index in ordinals]
    else:
        result["reachable_stops"] = [stops[index] for index in ordinals]
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True)
    make = commands.add_parser("prepare")
    make.add_argument("feed", type=Path)
    make.add_argument("expected", help="approved feed SHA-256")
    make.add_argument("station")
    make.add_argument("output", type=Path)
    make.set_defaults(action=prepare)
    check = commands.add_parser("query")
    check.add_argument("binary", type=Path)
    check.add_argument("prepared", type=Path)
    check.add_argument("expected", help="approved graph SHA-256")
    check.add_argument("start")
    check.add_argument("finish")
    check.add_argument("--closed")
    check.set_defaults(action=query)
    args = vars(cli.parse_args())
    action = args.pop("action")
    try:
        result = action(**args)
    except (OSError, ValueError, csv.Error, zipfile.BadZipFile, subprocess.TimeoutExpired, struct.error) as error:
        cli.exit(65, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
