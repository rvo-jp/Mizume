"""Compare the two prepared station-audit command workflows."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

from benchmarks.files.gtfs_calendar.station_pathways import read_report


def compare(v1_tool, v1, v2, inputs):
    trials = {}
    for station, start, end, closed in (
            ("dwnxg", "door-dwnxg-101arch", "70021", "998"),
            ("sstat", "door-sstat-atlantic", "70079", "")):
        original = inputs / (station + "-old")
        upgraded = inputs / (station + "-new.mzp")
        report = inputs / (station + "-report.tsv")
        direct = sha256(upgraded.read_bytes()).hexdigest()
        old = sha256((original / "graph.bin").read_bytes()).hexdigest()
        cmds = {
            "ordinal_with_python": [sys.executable, v1_tool, "query", v1, original, old, start, end]
                + (["--closed", closed] if closed else []),
            "standalone": [v2, upgraded, report, direct, start, end, closed],
        }
        assert subprocess.run(cmds["standalone"], env={}, check=True, capture_output=True, timeout=10).stdout == b""
        normalized = {"from", "to", "closed", "feed_sha256", "cross_boundary_rows_excluded",
                      "station", "result", "pathways", "reachable_stops"}
        by_case = {name: [] for name in cmds}
        for pair in range(28):
            order = list(cmds) if pair % 2 == 0 else list(reversed(cmds))
            compared = {}
            for label in order:
                before = perf_counter_ns()
                run = subprocess.run(cmds[label], capture_output=True, timeout=10)
                elapsed = perf_counter_ns() - before
                assert run.returncode == 0 and run.stderr == b"", run
                if label == "standalone":
                    assert run.stdout == b""
                    details = read_report(report)
                    assert details["graph_sha256"] == direct
                else:
                    details = json.loads(run.stdout)
                    assert details["graph_sha256"] == old
                compared[label] = {name: value for name, value in details.items() if name in normalized}
                if pair >= 3:
                    by_case[label].append(elapsed)
            assert compared["standalone"] == compared["ordinal_with_python"], compared
        trials[station] = {
            "read_inputs": {
                "ordinal_graph_bytes": (original / "graph.bin").stat().st_size,
                "ordinal_label_bytes": (original / "labels.json").stat().st_size,
                "standalone_prepared_bytes": upgraded.stat().st_size,
            },
            "command_elapsed_median_ms": {k: round(median(x) / 1e6, 6) for k,x in by_case.items()},
            "standalone_to_ordinal_elapsed_median_ratio": round(median(
                a/b for a,b in zip(by_case["standalone"],by_case["ordinal_with_python"],strict=True)), 4),
        }

    return {"startup_and_report_included": True, "preparation_excluded": True,
            "warmup_pairs": 3, "measured_pairs": 25, "cases": trials}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("ordinal_projector", type=Path)
    cli.add_argument("ordinal_binary", type=Path)
    cli.add_argument("standalone_binary", type=Path)
    cli.add_argument("inputs", type=Path, help="prepared dwnxg-old/sstat-old and dwnxg-new.mzp/sstat-new.mzp")
    args = cli.parse_args()
    print(json.dumps(compare(args.ordinal_projector, args.ordinal_binary.resolve(),
                             args.standalone_binary.resolve(), args.inputs), indent=2))


if __name__ == "__main__":
    main()
