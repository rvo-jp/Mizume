"""Compare verified native lookup with projection, sort and old native merge."""

from argparse import ArgumentParser
from collections import defaultdict
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic_ns

from benchmarks.native.native_process import measured


def calculate(command, stdout):
    with TemporaryFile() as stderr:
        status, usage = measured(command, stdout=stdout, stderr=stderr, timeout=30)
        stderr.seek(0)
        diagnostics = stderr.read()
        if status != 0:
            raise RuntimeError(f"{command[0]} exited {status}: {diagnostics!r}")
        return 1000 * (usage["user_seconds"] + usage["system_seconds"]), diagnostics


def stage(args, files, expected, *, is_ordered):
    with TemporaryDirectory(prefix="gtfs-route-staging-", dir=args.workspace) as temporary:
        directory = Path(temporary)
        trips = directory / "trips"
        stops = directory / "stops"
        sorted_stops = directory / "sorted-stops"
        start = monotonic_ns()
        with trips.open("xb") as output:
            trip_cpu, diagnostics = calculate(
                ["/usr/bin/env", "MIZUME_SORT_PREP=trips", args.normalizer, *files], output
            )
            assert not diagnostics
        with stops.open("xb") as output:
            stop_cpu, ordering = calculate(
                ["/usr/bin/env", "MIZUME_SORT_PREP=stop_times", args.normalizer, *files], output
            )
            assert ordering == (b"ordered\n" if is_ordered else b"unordered\n"), ordering

        sort_cpu = 0
        if not is_ordered:
            with sorted_stops.open("xb") as output:
                sort_cpu, diagnostics = calculate(
                    ["/usr/bin/env", "LC_ALL=C", "/usr/bin/sort", "-S", "64M",
                     "-T", directory, stops],
                    output,
                )
                assert not diagnostics
        with TemporaryFile() as report:
            merge_cpu, diagnostics = calculate(
                [args.merge, trips, stops if is_ordered else sorted_stops], report
            )
            elapsed = (monotonic_ns() - start) / 1_000_000
            report.seek(0)
            assert not diagnostics and json.load(report) == expected
        return dict(
            cpu_ms=trip_cpu + stop_cpu + sort_cpu + merge_cpu,
            wall_ms=elapsed,
            staged_bytes=sum(file.stat().st_size for file in directory.iterdir()),
            left_ms=trip_cpu,
            right_ms=stop_cpu,
            sort_ms=sort_cpu,
            merge_ms=merge_cpu,
        )


def direct(command, expected):
    with TemporaryFile() as report:
        start = monotonic_ns()
        cpu, diagnostics = calculate(command, report)
        elapsed = (monotonic_ns() - start) / 1_000_000
        report.seek(0)
        assert not diagnostics and json.load(report) == expected
    return dict(cpu_ms=cpu, wall_ms=elapsed, staged_bytes=0)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("normalizer", type=Path)
    parser.add_argument("merge", type=Path)
    parser.add_argument("native", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")

    feeds = json.loads(args.inventory.read_bytes())
    results = {}
    for name in ("mbta_20250521", "cta"):
        feed = feeds[name]
        directory = args.workspace / name
        files = [directory / "trips.txt", directory / "stop_times.txt", feed["route"]]
        expected = dict(matched=feed["matched_route_rows"], rows=feed["stop_time_rows"])
        is_ordered = feed["stop_time_trip_order_inversions"] == 0
        options = [
            ("staged", lambda: stage(args, files, expected, is_ordered=is_ordered)),
            ("bounded_index", lambda: direct([args.native, *files], expected)),
            ("rust_hash", lambda: direct(
                ["/usr/bin/env", "MIZUME_CONTROL_INDEX=hash", args.rust, *files], expected
            )),
        ]
        trials = defaultdict(list)
        for run in range(args.rounds + 1):
            offset = run % len(options)
            for label, operation in options[offset:] + options[:offset]:
                observation = operation()
                if run:
                    trials[label].append(observation)
        summaries = {
            label: {metric: median(row[metric] for row in samples) for metric in samples[0]}
            for label, samples in trials.items()
        }
        results[name] = dict(counts=expected, trials=trials, medians=summaries)
        print(name, summaries, flush=True)
        args.output.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
