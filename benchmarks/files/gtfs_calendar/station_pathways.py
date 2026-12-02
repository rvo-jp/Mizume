"""Compare a native station audit against the original MBTA GTFS tables."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from statistics import median
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
import zipfile


ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "apps" / "gtfs-pathway-audit" / "prepare.py"
FEEDS = {
    "20250521": "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8",
    "20261120": "10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2",
}


def projected(*args, success=True):
    outcome = subprocess.run([sys.executable, TOOL, *args], capture_output=True, timeout=25)
    if not success:
        assert outcome.returncode == 65 and not outcome.stdout, outcome
        return outcome.stderr.decode().strip()
    assert outcome.returncode == 0 and not outcome.stderr, outcome
    return json.loads(outcome.stdout)


def raw_station(feed, station):
    with zipfile.ZipFile(feed) as archive:
        def rows(name):
            with archive.open(name) as table:
                return list(csv.DictReader(io.TextIOWrapper(table, encoding="utf-8-sig", newline="")))
        stops = rows("stops.txt")
        paths = rows("pathways.txt")
        facilities = {row["facility_id"] for row in rows("facilities.txt")}
    members = {station}
    while True:
        expanded = members | {row["stop_id"] for row in stops if row["parent_station"] in members}
        if expanded == members:
            break
        members = expanded
    raw = {}
    for row in paths:
        from_id, to_id = row["from_stop_id"], row["to_stop_id"]
        if from_id in members and to_id in members:
            facility = row["facility_id"] or None
            assert facility is None or facility in facilities
            key = row["pathway_id"]
            mode = int(row["pathway_mode"])
            raw[(key, False)] = (from_id, to_id, facility, mode)
            if row["is_bidirectional"] == "1":
                raw[(key, True)] = (to_id, from_id, facility, mode)
    return raw


def check_report(report, raw, origin, destination, closed):
    usable = {key: (a, b, facility) for key, (a, b, facility, mode) in raw.items()
              if mode in (1, 5, 6, 7) and (closed is None or facility != closed)}
    distance = {origin: 0}
    fresh = {origin}
    step = 0
    # Scan the original edges in rounds, independently of native adjacency and queue order.
    while fresh:
        next_stops = {b for a, b, _ in usable.values() if a in fresh} - distance.keys()
        step += 1
        distance.update((stop, step) for stop in next_stops)
        fresh = next_stops
    if destination not in distance:
        assert report["result"] == "unreachable", report
        assert report["reachable_stops"] == sorted(distance), report
        return {"status": "unreachable", "reachable_stops": len(distance)}
    assert report["result"] == "reachable", report
    path = report["pathways"]
    assert len(path) == distance[destination], (distance[destination], report)
    current = origin
    for edge in path:
        source, target, facility = usable[(edge["pathway"], edge["reverse"])]
        assert (edge["from"], edge["to"], edge["facility"]) == (source, target, facility), report
        assert current == source, report
        current = target
    assert current == destination, report
    return {"status": "reachable", "steps": len(path),
            "pathways": [edge["pathway"] for edge in path],
            "facilities": [edge["facility"] for edge in path if edge["facility"] is not None]}


def run_real(binary, inputs, destination):
    observed = {}
    old_digest = {}
    for edition, digest in FEEDS.items():
        feed = inputs / f"{edition}.zip"
        report = {}
        for site, endpoints, outages in (
            ("dwnxg", ("door-dwnxg-101arch", "70021"), (None, "998", "869")),
            ("sstat", ("door-sstat-atlantic", "70079"), (None,)),
        ):
            name = f"{edition}-{site}"
            prepared = destination / name
            station = f"place-{site}"
            artifact = projected("prepare", feed, digest, station, prepared)
            graph_hash = artifact["graph_sha256"]
            assert sha256((prepared / "graph.bin").read_bytes()).hexdigest() == graph_hash
            raw = raw_station(feed, station)
            assert artifact["arcs"] == len(raw)
            matches = {}
            for closed in outages:
                args = ["query", binary, prepared, graph_hash, *endpoints]
                if closed is not None:
                    args += ["--closed", closed]
                response = projected(*args)
                assert (response["feed_sha256"], response["graph_sha256"], response["station"]) == (digest, graph_hash, station)
                assert response["scope"] == "station-induced" and response["policy"] == "walk-elevator-fare-gates-v1"
                assert response["cross_boundary_rows_excluded"] == (2 if site == "dwnxg" else 0)
                matches[closed or "ordinary"] = check_report(response, raw, *endpoints, closed)
            reverse = projected("query", binary, prepared, graph_hash, *reversed(endpoints))
            matches["reverse"] = check_report(reverse, raw, *reversed(endpoints), None)
            assert projected("query", binary, prepared, graph_hash, "absent", endpoints[1], success=False) == "stop_not_covered"
            assert projected("query", binary, prepared, graph_hash, *endpoints, "--closed", "absent", success=False) == "facility_not_covered"
            if site in old_digest:
                assert projected("query", binary, prepared, old_digest[site], *endpoints, success=False) == "sha256_mismatch"
            old_digest[site] = graph_hash
            labels = prepared / "labels.json"
            content = labels.read_bytes()
            labels.write_bytes(content + b" ")
            assert projected("query", binary, prepared, graph_hash, *endpoints, success=False) == "labels_sha256_mismatch"
            labels.write_bytes(content)
            report[site] = {"prepared": artifact, "outcomes": matches}
        observed[edition] = report
    for report in observed.values():
        downtown = report["dwnxg"]["outcomes"]
        assert downtown["ordinary"]["steps"] == downtown["998"]["steps"] == 7, downtown
        assert "998" in downtown["ordinary"]["facilities"] and "999" in downtown["998"]["facilities"], downtown
        assert downtown["869"]["status"] == "unreachable", downtown
    older = observed["20250521"]["sstat"]["outcomes"]["ordinary"]
    later = observed["20261120"]["sstat"]["outcomes"]["ordinary"]
    assert older["pathways"] != later["pathways"]
    return observed


def check_native_bounds(binary, working):
    def graph(vertices, facilities, arcs):
        return struct.pack("<4sIII32s", b"MZPA", vertices, len(arcs), facilities, bytes(32)) + b"".join(
            struct.pack("<IIII", *row) for row in arcs)

    data_file = working / "graph"
    output = working / "report"
    def run(data, args=(0, 1, 0), *, source_as_destination=False):
        data_file.write_bytes(data)
        output.write_bytes(b"previous\n")
        previous = output.stat().st_ino
        call = subprocess.run([binary, data_file, data_file if source_as_destination else output,
                               sha256(data).hexdigest(), *map(str, args)], capture_output=True, timeout=10)
        assert not call.stdout and data_file.read_bytes() == data, call
        if call.returncode:
            assert output.stat().st_ino == previous and output.read_bytes() == b"previous\n", call
        return call

    inputs = {
        "trailer": (graph(2, 0, [(0,1,0,1)]) + b"q", b"invalid_graph"),
        "short_header": (graph(2, 0, [])[:-1], b"invalid_graph"),
        "257_vertices": (graph(257, 0, []), b"invalid_graph"),
        "negative_source": (graph(2, 0, [(0xffffffff,1,0,1)]), b"invalid_arcs"),
        "target_at_vertex_count": (graph(2, 0, [(0,2,0,1)]), b"invalid_arcs"),
        "facility_at_count_plus_one": (graph(2, 0, [(0,1,1,1)]), b"invalid_arcs"),
        "unknown_mode": (graph(2, 0, [(0,1,0,8)]), b"invalid_arcs"),
        "decreasing_sources": (graph(2, 0, [(1,0,0,1),(0,1,0,1)]), b"invalid_arcs"),
        "8193_edges": (graph(2, 0, [(0,1,0,1)] * 8193), b"invalid_graph"),
    }
    result = {}
    for name, (data, diagnostic) in inputs.items():
        outcome = run(data)
        assert (outcome.returncode, outcome.stderr) == (65, b'{"error":"' + diagnostic + b'"}\n'), outcome
        result[name] = True

    payload = graph(2, 0, [(0,1,0,1)])
    outcome = run(payload, source_as_destination=True)
    assert (outcome.returncode, outcome.stderr) == (65, b'{"error":"output_input_alias"}\n'), outcome
    result["protect_input_alias"] = True
    fanout = [(source, source + 1, 0, 1) for source in range(255) for _ in range(32)]
    fanout.extend([(255,255,0,1)] * 32)
    outcome = run(graph(256,0,fanout), (0,255,0))
    assert (outcome.returncode, outcome.stderr) == (0, b""), outcome
    assert output.read_text().splitlines() == ["reachable", *map(str, range(0, 255*32, 32))]
    result["256_vertices_8192_arcs"] = True
    return result


def check_projection_bounds(binary, working):
    feed = working / "synthetic.zip"
    station = working / "synthetic-station"

    def write_feed(pathways):
        with zipfile.ZipFile(feed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("stops.txt", "stop_id,location_type,parent_station\ns,1,\na,2,s\nb,0,s\n")
            archive.writestr("facilities.txt", "facility_id\nf\n")
            archive.writestr("pathways.txt",
                "pathway_id,from_stop_id,to_stop_id,facility_id,pathway_mode,is_bidirectional\n" + pathways)
        return sha256(feed.read_bytes()).hexdigest()

    report = {}
    for condition, rows, expected in (
        ("station_as_endpoint", "bad,s,b,,1,0\n", "invalid pathway endpoints: bad"),
        ("bidirectional_exit_gate", "bad,a,b,,7,1\n", "bidirectional exit gate: bad"),
        ("expanded_labels_above_limit",
         "".join(f"{index:04d}{'x'*400},a,b,f,5,1\n" for index in range(4096)),
         "station_labels_capacity_exceeded"),
    ):
        digest = write_feed(rows)
        assert projected("prepare", feed, digest, "s", station, success=False) == expected
        assert not station.exists()
        report[condition] = True

    digest = write_feed("lift,a,b,f,5,1\n")
    artifact = projected("prepare", feed, digest, "s", station)
    graph = artifact["graph_sha256"]
    for start, finish, reverse in (("a", "b", False), ("b", "a", True)):
        trip = projected("query", binary, station, graph, start, finish)
        assert trip["result"] == "reachable" and trip["pathways"] == [
            {"pathway": "lift", "from": start, "to": finish, "reverse": reverse, "facility": "f"}]
        outage = projected("query", binary, station, graph, start, finish, "--closed", "f")
        assert outage["result"] == "unreachable" and outage["reachable_stops"] == [start]
    report["bidirectional_facility_closure"] = True

    incompatible = working / "negative-ordinal"
    incompatible.write_text('#!/bin/sh\nprintf "reachable\\n-1\\n" > "$2"\n')
    incompatible.chmod(0o700)
    assert projected("query", incompatible, station, graph, "a", "b", success=False) == "invalid_native_report"
    report["negative_report_ordinal"] = True
    return report


def compare_time(mizume, control, working):
    prepared = working / "20261120-dwnxg"
    downtown = json.loads((prepared / "labels.json").read_bytes())
    prepared_south = working / "20261120-sstat"
    south = json.loads((prepared_south / "labels.json").read_bytes())
    output = working / "timed-report"
    maximum = working / "graph"
    assert struct.unpack_from("<II", maximum.read_bytes(), 4) == (256, 8192)
    cases = {
        "downtown": (prepared / "graph.bin", downtown["stops"].index("door-dwnxg-101arch"),
                     downtown["stops"].index("70021"), 0),
        "downtown_closed": (prepared / "graph.bin", downtown["stops"].index("door-dwnxg-101arch"),
                            downtown["stops"].index("70021"), downtown["facilities"].index("869") + 1),
        "south_station": (prepared_south / "graph.bin", south["stops"].index("door-sstat-atlantic"),
                          south["stops"].index("70079"), 0),
        "maximum_bounds": (maximum, 0, 255, 0),
    }
    report = {}
    for name, (path, first, last, closed) in cases.items():
        digest = sha256(path.read_bytes()).hexdigest()
        args = [path, output, digest, *map(str, (first, last, closed))]
        times = {"mizume": [], "rust_control": []}
        expected = None
        for repeat in range(45):
            ordered = [("mizume", mizume), ("rust_control", control)]
            if repeat % 2:
                ordered.reverse()
            for label, binary in ordered:
                start = perf_counter_ns()
                result = subprocess.run([binary, *args], capture_output=True, timeout=10)
                duration = perf_counter_ns() - start
                assert (result.returncode, result.stdout, result.stderr) == (0, b"", b""), result
                contents = output.read_bytes()
                if expected is None:
                    expected = contents
                assert contents == expected, (name, binary)
                if repeat >= 4:
                    times[label].append(duration)
        report[name] = {
            "input_bytes": path.stat().st_size,
            "input_sha256": digest,
            "ordinals": [first, last, closed],
            "report_sha256": sha256(expected).hexdigest(),
            "median_ms": {label: round(median(samples) / 1e6, 6) for label, samples in times.items()},
            "paired_mizume_to_rust_ratio": round(
                median(mz / rust for mz, rust in zip(times["mizume"], times["rust_control"], strict=True)), 4),
        }
    return {"warmup_pairs": 4, "measured_pairs": 41, "cases": report}


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("binary", type=Path)
    cli.add_argument("feeds", type=Path)
    cli.add_argument("--compare-with", type=Path, help="Rust control for the same native prepared input")
    args = cli.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="station-pathways-reference-") as temp:
        working = Path(temp)
        real = run_real(binary, args.feeds, working)
        bounds = check_native_bounds(binary, working)
        projection = check_projection_bounds(binary, working)
        report = {"real": real, "native_edge_conditions": bounds, "projection_conditions": projection}
        if args.compare_with:
            control = args.compare_with.resolve()
            independent = working / "rust-control"
            independent.mkdir()
            assert real == run_real(control, args.feeds, independent)
            assert bounds == check_native_bounds(control, working)
            report["comparison"] = compare_time(binary, control, working)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
