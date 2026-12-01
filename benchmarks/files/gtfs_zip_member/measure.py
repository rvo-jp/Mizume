"""Measure a strict pinned decoder on two independently parsed MBTA archives."""

from argparse import ArgumentParser
from contextlib import contextmanager
from csv import DictReader
from io import TextIOWrapper
import json
import os
from pathlib import Path
from resource import RLIMIT_FSIZE, getrlimit, setrlimit
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch
from zipfile import ZipFile

from benchmarks.native.native_process import measured
from .replay import COMPARE, EXPECTED, MBTA_SHA256, MEMBER, deliver, digest


def time_value(field):
    if not field:
        return None
    hour, minute, second = map(int, field.split(":"))
    return 3600 * hour + 60 * minute + second


def rows(stream):
    previous = None
    for row in DictReader(stream):
        key = row["trip_id"], int(row["stop_sequence"])
        assert previous is None or previous < key
        previous = key
        yield key, (row["stop_id"], time_value(row["arrival_time"]), time_value(row["departure_time"]))


def independent_counts(paths):
    counts = dict.fromkeys(EXPECTED, 0)
    with ZipFile(paths[0]) as left, ZipFile(paths[1]) as right:
        sizes = [left.getinfo(MEMBER).file_size, right.getinfo(MEMBER).file_size]
        with TextIOWrapper(left.open(MEMBER), encoding="utf-8-sig", newline="") as l_stream:
            with TextIOWrapper(right.open(MEMBER), encoding="utf-8-sig", newline="") as r_stream:
                l_rows, r_rows = rows(l_stream), rows(r_stream)
                l_row, r_row = next(l_rows, None), next(r_rows, None)
                while l_row is not None or r_row is not None:
                    if r_row is None or (l_row is not None and l_row[0] < r_row[0]):
                        counts["left_only"] += 1
                        l_row = next(l_rows, None)
                    elif l_row is None or r_row[0] < l_row[0]:
                        counts["right_only"] += 1
                        r_row = next(r_rows, None)
                    else:
                        counts["matched" if l_row[1] == r_row[1] else "changed"] += 1
                        l_row, r_row = next(l_rows, None), next(r_rows, None)
    return counts, sizes


@contextmanager
def file_cap(capacity):
    old = getrlimit(RLIMIT_FSIZE)
    setrlimit(RLIMIT_FSIZE, (capacity, old[1]))
    try:
        yield
    finally:
        setrlimit(RLIMIT_FSIZE, old)


def trial(arguments, expected):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        status, usage = measured(arguments, stdout=stdout, stderr=stderr, timeout=45)
        stderr.seek(0)
        stdout.seek(0)
        assert status == 0 and not stderr.read() and json.load(stdout) == expected, arguments
    return dict(cpu_ms=1000 * (usage["user_seconds"] + usage["system_seconds"]),
                wall_ms=usage["wall_ns"] / 1_000_000, peak_rss_bytes=usage["max_rss_bytes"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("pin")
    parser.add_argument("rust", type=Path)
    parser.add_argument("input", nargs=2, type=Path)
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    assert args.rounds > 0 and tuple(map(digest, args.input)) == MBTA_SHA256
    expected, decoded_sizes = independent_counts(args.input)
    assert expected == EXPECTED
    cap = 64 << 20
    assert min(decoded_sizes) > cap
    with TemporaryDirectory(prefix="mizume-gtfs-zip-measure-") as temporary:
        work = Path(temporary).resolve()
        with patch.dict(os.environ, {
            "MIZUME_NATIVE_ARCHIVES": str(args.archives.resolve()),
            "MIZUME_APPROVED_ZIP_LINE_ARCHIVE": args.pin,
        }):
            executable, graph, receipt = deliver(args.compiler, work / "mizume", args.pin)
        commands = [[executable, *COMPARE, *args.input], [args.rust, *args.input]]
        timings = [[], []]
        with file_cap(cap):
            for round_index in range(args.rounds + 1):
                for index in (round_index % 2, 1 - round_index % 2):
                    observed = trial(commands[index], expected)
                    if round_index:
                        timings[index].append(observed)
        records = {}
        for name, command, values in zip(("mizume", "rust_rawzip"), commands, timings):
            records[name] = dict(binary_sha256=digest(command[0]), runs=values,
                                 median={key: median(v[key] for v in values) for key in values[0]})
        print(json.dumps(dict(input_sha256=MBTA_SHA256, expanded_bytes=decoded_sizes, file_cap_bytes=cap,
                              counts=expected, decoder=receipt["zip_line_decoder"],
                              graph_sha256=digest(graph), runs=records), indent=2))


if __name__ == "__main__":
    main()
