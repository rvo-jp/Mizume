"""Check ordered outage scenarios against the original MBTA station graphs."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import resource
import signal
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.files.gtfs_calendar.station_pathways import (
    FEEDS, bundle, check_report, native_run, projected, raw_station, read_witnesses,
)

SITES = {
    "dwnxg": ("door-dwnxg-101arch", "70021", "998", "999"),
    "sstat": ("door-sstat-atlantic", "70079", "901", "918"),
}


def read_batch(payload):
    assert payload.endswith(b"\n") and b"\r" not in payload and b"\0" not in payload
    first, *lines = payload[:-1].decode().split("\n")
    tag, version, scope, policy, feed, approval, station, origin, destination, boundary, count = first.split("\t")
    assert (tag, version, scope, policy) == ("audit-batch", "1", "station-induced", "walk-elevator-fare-gates-v1")
    header = dict(feed_sha256=feed, graph_sha256=approval, station=station,
                  origin=origin, destination=destination, excluded=int(boundary))
    items = []
    for row in lines:
        if row.startswith("scenario\t"):
            tag, position, a, b, result = row.split("\t")
            assert position == str(1 + len(items))
            items.append((tuple(v for v in (a, b) if v), result, []))
        else:
            assert items, row
            items[-1][2].append(row)
    assert len(items) == int(count) > 0
    return header, [
        {"closed": closed, "result": state, **read_witnesses(state, rows)} for closed, state, rows in items]


def scenario_argument(sets):
    return "\n".join("\t".join((*closed, *("" for _ in range(2 - len(closed))))) for closed in sets)


def execute(binary, graph, output, digest, origin, destination, spec, expected=(0, b""), preexec=None):
    start = perf_counter_ns()
    outcome = subprocess.run(
        [binary, "--check", "scenarios", graph, output, digest, origin, destination, spec],
        capture_output=True, timeout=15, preexec_fn=preexec)
    elapsed = perf_counter_ns() - start
    assert (outcome.returncode, outcome.stdout, outcome.stderr) == (expected[0], b"", expected[1]), outcome
    if expected[0]:
        return None, elapsed
    return read_batch(output.read_bytes()), elapsed


def run_real(binary, feeds, working):
    observations = {}
    for edition, approved_feed in FEEDS.items():
        raw_zip = feeds / f"{edition}.zip"
        for site, (origin, destination, a, b) in SITES.items():
            station = f"place-{site}"
            graph = working / f"{edition}-{site}.mzp"
            candidate = projected(raw_zip, approved_feed, station, graph)
            output = working / f"{edition}-{site}.tsv"
            digest = candidate["graph_sha256"]
            raw = raw_station(raw_zip, station)
            selections = ((), (a,), (b,), (a,b))
            response, _ = execute(binary, graph, output, digest, origin, destination, scenario_argument(selections))
            header, reports = response
            assert header == dict(feed_sha256=approved_feed, graph_sha256=digest, station=station,
                                  origin=origin, destination=destination, excluded=2 if site == "dwnxg" else 0)
            results = {}
            individual = working / f"{edition}-{site}-single.tsv"
            for closures, report in zip(selections, reports, strict=True):
                assert report["closed"] == closures
                outcome = check_report(report, raw, origin, destination, closures)
                if len(closures) <= 1:
                    direct = native_run(binary, graph, individual, digest, origin, destination,
                                        closures[0] if closures else None)
                    assert {k:v for k,v in report.items() if k != "closed"} == {
                        k:v for k,v in direct.items() if k in {"result", "pathways", "reachable_stops"}}
                    assert outcome["status"] == "reachable"
                else:
                    assert outcome["status"] == "unreachable"
                results["+".join(closures) or "ordinary"] = outcome
            assert results[f"{a}+{b}"]["reachable_stops"] == (
                39 if site == "dwnxg" else (61 if edition == "20250521" else 112))
            observations[f"{edition}-{site}"] = {
                "graph_sha256": digest, "input_bytes": graph.stat().st_size, "results": results,
            }
    return observations


def limits(binary, working):
    data = bundle(vertices=("a","b"), facilities=("lift","ramp"), pathways=("p","q"),
        arcs=((0,1,1,5,0,0),(0,1,2,1,1,0)))
    graph = working / "limits.mzp"
    graph.write_bytes(data)
    digest = sha256(data).hexdigest()
    output = working / "limits.tsv"
    ok_cases = ((), ("lift",), ("ramp",), ("lift","ramp"), ("ramp","lift"), ("lift",), (), ("ramp",))
    spec = scenario_argument(ok_cases)
    result, _ = execute(binary, graph, output, digest, "a", "b", spec + "\n")
    before = output.stat().st_ino, output.read_bytes()
    header, records = result
    assert [row["closed"] for row in records] == list(ok_cases)
    assert records[3]["result"] == records[4]["result"] == "unreachable"
    assert records[3]["reachable_stops"] == records[4]["reachable_stops"] == ["a"]
    checked = {"eight_scenarios_input_order": True, "reversed_pair_same_reachability": True}
    cases = {
        "empty": "", "empty_row": "\t\n\nlift\t", "no_separator": "lift",
        "second_only": "\tlift", "duplicate_facility": "lift\tlift", "more_than_two": "lift\tramp\tlift",
        "unknown_last_facility": "\t\nlift\tmissing", "more_than_eight": spec + "\n\t",
        "too_many_bytes": "x" * 8209,
    }
    for name, candidate in cases.items():
        execute(binary, graph, output, digest, "a", "b", candidate, (64, b'{"error":"invalid_scenarios"}\n'))
        assert before == (output.stat().st_ino, output.read_bytes())
        checked[name] = True
    found = sorted(path.name for path in working.iterdir())

    def limit_output():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (64,64))

    execute(binary, graph, output, digest, "a", "b", spec, (74,b""), limit_output)
    assert before == (output.stat().st_ino, output.read_bytes())
    assert found == sorted(path.name for path in working.iterdir())
    checked["late_write_preserves_report"] = True

    high_a, high_b = "é" * 256, "λ" * 256
    data = bundle(vertices=("a","b"), facilities=(high_a, high_b), pathways=("p","q"),
        arcs=((0,1,1,5,0,0),(0,1,2,1,1,0)))
    graph.write_bytes(data)
    digest = sha256(data).hexdigest()
    maximum = scenario_argument(((high_a, high_b),) * 8) + "\n"
    assert len(maximum.encode()) == 8208
    (_, results), _ = execute(binary, graph, output, digest, "a", "b", maximum)
    assert len(results) == 8 and all(item == {
        "closed": (high_a, high_b), "result": "unreachable", "reachable_stops": ["a"]} for item in results)
    checked["maximum_utf8_scenario_text"] = True
    return checked


def compare_time(binary, control, working, observed):
    results = {}
    output = working / "compare.tsv"
    for site, (origin, destination, a, b) in SITES.items():
        artifact = f"20261120-{site}"
        graph = working / f"{artifact}.mzp"
        digest = observed[artifact]["graph_sha256"]
        selections = ((), (a,), (b,), (a,b))
        all_cases = scenario_argument(selections)
        modes = ["one_batch", "four_invocations"]
        if control is not None:
            modes.append("rust_batch")
        times = {mode: [] for mode in modes}
        for index in range(34):
            batch_reports = {}
            order = modes[index % len(modes):] + modes[:index % len(modes)]
            for mode in order:
                if mode == "four_invocations":
                    records = []
                    elapsed = 0
                    for planned in selections:
                        result, duration = execute(binary, graph, output, digest, origin, destination,
                                                   scenario_argument((planned,)))
                        header, [record] = result
                        records.append(record)
                        elapsed += duration
                    batch_reports[mode] = header, records
                else:
                    result, elapsed = execute(binary if mode=="one_batch" else control, graph, output,
                                              digest, origin, destination, all_cases)
                    batch_reports[mode] = result
                if index >= 4:
                    times[mode].append(elapsed)
            assert all(value == batch_reports["one_batch"] for value in batch_reports.values())
        results[site] = {mode: round(median(times[mode]) / 1e6, 6) for mode in modes}
    return {"warmup":4,"measured":30,"median_ms":results}


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("binary", type=Path)
    cli.add_argument("feeds", type=Path)
    cli.add_argument("--measure", action="store_true")
    cli.add_argument("--compare-with", type=Path)
    args = cli.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="station-outages-") as folder:
        work = Path(folder)
        observed = run_real(binary, args.feeds, work)
        checked = limits(binary, work)
        report = {"real": observed, "limits": checked}
        if args.measure:
            reference = args.compare_with.resolve() if args.compare_with else None
            if reference:
                assert checked == limits(reference, work)
            report["paired_elapsed"] = compare_time(binary, reference, work, observed)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
