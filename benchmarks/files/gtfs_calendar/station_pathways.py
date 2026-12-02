"""Compare a native station audit against the original MBTA GTFS tables."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import resource
import signal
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
    closed_ids = {closed} if isinstance(closed, str) else set(closed or ())
    usable = {key: (a, b, facility) for key, (a, b, facility, mode) in raw.items()
              if mode in (1, 5, 6, 7) and facility not in closed_ids}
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


def read_report(path):
    payload = path.read_bytes()
    assert payload.endswith(b"\n") and b"\r" not in payload and b"\0" not in payload
    first, *witnesses = payload[:-1].decode().split("\n")
    kind, version, scope, policy, feed, approved, station, origin, destination, closed, boundary, result = first.split("\t")
    assert (kind, version, scope, policy) == ("audit", "1", "station-induced", "walk-elevator-fare-gates-v1")
    details = {"feed_sha256": feed, "graph_sha256": approved, "station": station, "from": origin, "to": destination,
               "closed": closed or None, "cross_boundary_rows_excluded": int(boundary), "result": result}
    return {**details, **read_witnesses(result, witnesses)}


def read_witnesses(result, witnesses):
    if result == "reachable":
        rows = []
        for witness in witnesses:
            marker, pathway, start, end, facility, direction = witness.split("\t")
            assert marker == "edge" and direction in ("forward", "reverse")
            rows.append({"pathway": pathway, "from": start, "to": end, "facility": facility or None,
                         "reverse": direction == "reverse"})
        return {"pathways": rows}
    assert result == "unreachable"
    stops = []
    for witness in witnesses:
        marker, stop = witness.split("\t")
        assert marker == "stop"
        stops.append(stop)
    return {"reachable_stops": stops}


def check_projection(path, raw, station, digest):
    data = path.read_bytes()
    kind, vertices, edges, facilities, pathways, _, text_size, stamp = struct.unpack_from("<4s6I64s", data)
    assert kind == b"MZP2" and stamp.decode() == digest
    entries = 1 + vertices + facilities + pathways
    positions = struct.unpack_from(f"<{entries + 1}I", data, 92 + 24 * edges)
    assert positions[0] == 0 and positions[-1] == text_size > 0
    text = data[-text_size:]
    labels = [text[a:b].decode() for a, b in zip(positions, positions[1:])]
    stops = labels[1:1 + vertices]
    equipment = [None, *labels[1 + vertices:1 + vertices + facilities]]
    ids = labels[1 + vertices + facilities:]
    assert labels[0] == station
    assert set(stops) == {endpoint for a, b, _, _ in raw.values() for endpoint in (a, b)}
    assert set(equipment[1:]) == {facility for _, _, facility, _ in raw.values() if facility is not None}
    assert set(ids) == {pathway for pathway, _ in raw}
    unpacked = {}
    for start, end, facility, mode, route, reverse in struct.iter_unpack("<6I", data[92:92 + 24 * edges]):
        assert reverse in (0, 1)
        key = (ids[route], bool(reverse))
        assert key not in unpacked
        unpacked[key] = stops[start], stops[end], equipment[facility], mode
    assert unpacked == raw


def native_run(binary, source, output, digest, origin, destination, closed=None, expected=(0, b""), preexec=None):
    outcome = subprocess.run([binary, source, output, digest, origin, destination, closed or ""],
                             capture_output=True, timeout=15, preexec_fn=preexec)
    assert (outcome.returncode, outcome.stdout, outcome.stderr) == (expected[0], b"", expected[1]), outcome
    if expected[0] == 0:
        return read_report(output)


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
            graph = destination / f"{name}.mzp"
            station = f"place-{site}"
            artifact = projected(feed, digest, station, graph)
            graph_hash = artifact["graph_sha256"]
            assert sha256(graph.read_bytes()).hexdigest() == graph_hash
            raw = raw_station(feed, station)
            assert artifact["arcs"] == len(raw)
            check_projection(graph, raw, station, digest)
            selected = destination / f"{name}.tsv"
            matches = {}
            for closed in outages:
                response = native_run(binary, graph, selected, graph_hash, *endpoints, closed)
                assert (response["feed_sha256"], response["graph_sha256"], response["station"]) == (digest, graph_hash, station)
                assert (response["from"], response["to"], response["closed"]) == (*endpoints, closed)
                assert response["cross_boundary_rows_excluded"] == (2 if site == "dwnxg" else 0)
                matches[closed or "ordinary"] = check_report(response, raw, *endpoints, closed)
            reverse = native_run(binary, graph, selected, graph_hash, *reversed(endpoints))
            matches["reverse"] = check_report(reverse, raw, *reversed(endpoints), None)
            old = selected.stat().st_ino, selected.read_bytes()
            absent = (64, b'{"error":"id_not_covered"}\n')
            native_run(binary, graph, selected, graph_hash, "absent", endpoints[1], expected=absent)
            native_run(binary, graph, selected, graph_hash, *endpoints, "absent", expected=absent)
            if site in old_digest:
                assert old_digest[site] != graph_hash
                mismatch = (65, b'{"error":"sha256_mismatch"}\n')
                native_run(binary, graph, selected, old_digest[site], *endpoints, expected=mismatch)
            old_digest[site] = graph_hash
            assert old == (selected.stat().st_ino, selected.read_bytes())
            report[site] = {"prepared": artifact, "input_bytes": graph.stat().st_size, "outcomes": matches}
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


def bundle(vertices=("a", "b"), facilities=(), pathways=("p",), arcs=((0, 1, 0, 1, 0, 0),), *,
           station="s", stamp=b"1"*64):
    positions = [0]
    payload = bytearray()
    for value in (station, *vertices, *facilities, *pathways):
        payload.extend(value if isinstance(value, bytes) else value.encode())
        positions.append(len(payload))
    head = struct.pack("<4s6I64s", b"MZP2", len(vertices), len(arcs), len(facilities), len(pathways),
                       0, len(payload), stamp)
    edges = b"".join(struct.pack("<6I", *row) for row in arcs)
    return head + edges + struct.pack(f"<{len(positions)}I", *positions) + payload


def check_native_bounds(binary, working):
    source = working / "synthetic.mzp"
    output = working / "report.tsv"

    def run(data, args=("a", "b", None), diagnostic=None, same=False):
        source.write_bytes(data)
        output.write_bytes(b"old\n")
        before = output.stat().st_ino
        expected = (65, b'{"error":"' + diagnostic.encode() + b'"}\n') if diagnostic else (0, b"")
        result = native_run(binary, source, source if same else output, sha256(data).hexdigest(), *args, expected=expected)
        assert source.read_bytes() == data
        if diagnostic:
            assert output.stat().st_ino == before and output.read_bytes() == b"old\n"
        return result

    valid = bundle()
    offset_byte = 92 + 24
    offset_zero = valid[:offset_byte] + b"\x01" + valid[offset_byte+1:]
    offset_order = bytearray(valid)
    struct.pack_into("<I", offset_order, offset_byte + 8, 0xffffffff)
    tests = {
        "ordinal_format_rejected": (b"MZPA" + bytes(180), "invalid_graph"),
        "trailing_data": (valid + b"q", "invalid_graph"),
        "short_header": (valid[:91], "invalid_graph"),
        "257_vertices": (bundle(vertices=tuple(f"v{i:03}" for i in range(257))), "invalid_graph"),
        "malformed_feed_sha": (bundle(stamp=b"?"*64), "invalid_labels"),
        "nonzero_initial_offset": (offset_zero, "invalid_labels"),
        "out_of_bounds_offset": (bytes(offset_order), "invalid_labels"),
        "empty_label": (bundle(station=""), "invalid_labels"),
        "unsupported_utf8": (bundle(station=b"\xc0\x80"), "invalid_labels"),
        "separator_in_pathway": (bundle(pathways=("p\tpath",)), "invalid_labels"),
        "overlong_id": (bundle(station="s"*513), "invalid_labels"),
        "unsorted_ids": (bundle(vertices=("b", "a")), "invalid_labels"),
        "duplicate_ids": (bundle(vertices=("a", "a")), "invalid_labels"),
        "target_at_stop_count": (bundle(arcs=((0, 2, 0, 1, 0, 0),)), "invalid_arcs"),
        "bad_pathway_index": (bundle(arcs=((0, 1, 0, 1, 1, 0),)), "invalid_arcs"),
        "invalid_direction": (bundle(arcs=((0, 1, 0, 1, 0, 2),)), "invalid_arcs"),
        "reverse_exit_gate": (bundle(arcs=((0, 1, 0, 7, 0, 1),)), "invalid_arcs"),
        "unsorted_sources": (bundle(arcs=((1, 0, 0, 1, 0, 0), (0, 1, 0, 1, 0, 0))), "invalid_arcs"),
        "8193_arcs": (bundle(arcs=((0,1,0,1,0,0),)*8193), "invalid_graph"),
    }
    result = {}
    for name, (data, diagnostic) in tests.items():
        run(data, diagnostic=diagnostic)
        result[name] = True
    run(valid, diagnostic="output_input_alias", same=True)
    result["input_alias"] = True
    previous = output.stat().st_ino
    native_run(binary, working / "nonexistent.mzp", output, "wrong-format", "a", "b",
               expected=(64, b'{"error":"invalid_sha256"}\n'))
    assert output.stat().st_ino == previous and output.read_bytes() == b"old\n"
    result["invalid_approval_before_open"] = True

    def fail_write():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))

    files = sorted(path.name for path in working.iterdir())
    native_run(binary, source, output, sha256(valid).hexdigest(), "a", "b", expected=(74, b""), preexec=fail_write)
    assert output.stat().st_ino == previous and output.read_bytes() == b"old\n"
    assert files == sorted(path.name for path in working.iterdir())
    result["late_write_failure_keeps_output"] = True

    payload = bundle(vertices=("a", "駅"), facilities=("e",), pathways=("乗換",),
                     arcs=((0,1,1,5,0,0),(1,0,1,5,0,1)), station="停車場")
    for start, finish, reverse in (("a", "駅", False), ("駅", "a", True)):
        trip = run(payload, (start, finish, None))
        assert trip["station"] == "停車場" and trip["pathways"] == [
            {"pathway": "乗換", "from": start, "to": finish, "facility": "e", "reverse": reverse}]
        outage = run(payload, (start, finish, "e"))
        assert outage["result"] == "unreachable" and outage["reachable_stops"] == [start]
    result["utf8_ids_and_both_directions"] = True

    vertices = tuple(f"v{i:03}" for i in range(256))
    pathways = tuple(f"p{i:04}" for i in range(8192))
    arcs = tuple((i//32, (i//32 + 1) % 256, 0, 1, i, 0) for i in range(8192))
    maximum = bundle(vertices=vertices, pathways=pathways, arcs=arcs)
    trip = run(maximum, ("v000", "v255", None))
    assert [edge["pathway"] for edge in trip["pathways"]] == [pathways[i * 32] for i in range(255)]
    result["256_vertices_8192_arcs"] = True
    (working / "maximum.mzp").write_bytes(maximum)
    return result


def check_prepare(binary, working):
    feed = working / "synthetic.zip"
    graph = working / "prepared.mzp"

    def write_feed(pathways):
        with zipfile.ZipFile(feed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("stops.txt", "stop_id,location_type,parent_station\ns,1,\na,2,s\nb,0,s\n")
            archive.writestr("facilities.txt", "facility_id\nf\n")
            archive.writestr("pathways.txt",
                "pathway_id,from_stop_id,to_stop_id,facility_id,pathway_mode,is_bidirectional\n" + pathways)
        return sha256(feed.read_bytes()).hexdigest()

    checked = {}
    for condition, rows, expected in (
        ("station_as_endpoint", "bad,s,b,,1,0\n", "invalid pathway endpoints: bad"),
        ("bidirectional_exit_gate", "bad,a,b,,7,1\n", "bidirectional exit gate: bad"),
        ("overlong_original_id", f"{'x'*513},a,b,f,5,1\n", "id_incompatible_with_station_report"),
    ):
        digest = write_feed(rows)
        assert projected(feed, digest, "s", graph, success=False) == expected
        assert not graph.exists()
        checked[condition] = True
    digest = write_feed("".join(f"{index:04d}{'x'*400},a,b,f,5,1\n" for index in range(4096)))
    artifact = projected(feed, digest, "s", graph)
    before = graph.stat().st_ino, graph.read_bytes()
    assert artifact["arcs"] == 8192 and artifact["pathways"] == 4096
    report = native_run(binary, graph, working / "large-label-report.tsv", artifact["graph_sha256"], "b", "a")
    assert report["result"] == "reachable" and report["pathways"] == [
        {"pathway": "0000" + "x"*400, "from": "b", "to": "a", "facility": "f", "reverse": True}]
    assert projected(feed, digest, "s", graph, success=False)
    assert before == (graph.stat().st_ino, graph.read_bytes())
    checked["same_path_label_shared_for_two_arcs"] = True
    checked["prepare_does_not_replace_existing_graph"] = True
    return checked


def compare_time(mizume, control, working):
    output = working / "timed-report.tsv"
    cases = {
        "downtown": ("20261120-dwnxg", "door-dwnxg-101arch", "70021", ""),
        "downtown_closed": ("20261120-dwnxg", "door-dwnxg-101arch", "70021", "869"),
        "south_station": ("20261120-sstat", "door-sstat-atlantic", "70079", ""),
        "maximum_bounds": ("maximum", "v000", "v255", ""),
    }
    report = {}
    for name, (key, *query) in cases.items():
        path = working / f"{key}.mzp"
        digest = sha256(path.read_bytes()).hexdigest()
        args = [path, output, digest, *query]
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
            "input_bytes": path.stat().st_size, "input_sha256": digest, "query": query,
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
        report = {"real": real, "native_edge_conditions": bounds, "projection_conditions": check_prepare(binary, working)}
        if args.compare_with:
            control = args.compare_with.resolve()
            independent = working / "rust-control"
            independent.mkdir()
            assert real == run_real(control, args.feeds, independent)
            assert bounds == check_native_bounds(control, independent)
            report["comparison"] = compare_time(binary, control, working)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
