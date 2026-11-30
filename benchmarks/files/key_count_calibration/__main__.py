"""Reproduce the original key lookup timing with already published executables."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfileobj
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.gtfs_calendar.mbta_import import verified_archive


def check(label, command, expected):
    result = run(["/usr/bin/time", "-lp", *command], capture_output=True, timeout=120)
    output = result.stderr.decode(errors="replace")
    if result.returncode or result.stdout != expected:
        raise ValueError((label, result.returncode, result.stdout[:200], output))
    times = re.search(r"^real (\S+)\nuser (\S+)\nsys (\S+)\n", output, re.M)
    memory = re.search(r"^\s*(\d+)  maximum resident set size", output, re.M)
    if times is None or memory is None:
        raise ValueError(output)
    wall, user, system = map(float, times.groups())
    return dict(method=label, wall_seconds=wall, cpu_seconds=user + system,
                max_rss_bytes=int(memory[1]), output_sha256=sha256(expected).hexdigest())


def equivalent_keys(source):
    with source.open(encoding="utf-8-sig", newline="") as file:
        counts = Counter(row["stop_id"].encode().replace(b'"', b'""')
                         for row in csv.DictReader(file, strict=True))
    return b"".join(key + f"\t{count}\n".encode() for key, count in sorted(counts.items()))


def trial(args, work, rust):
    results = {}
    trials = []
    for index, (archive, checksum) in enumerate(args.feed):
        source = work / f"stop-times-{index}.csv"
        with verified_archive(Path(archive), checksum) as zipped:
            with zipped.open("stop_times.txt") as original, source.open("xb") as target:
                copyfileobj(original, target)
        expected = equivalent_keys(source)
        candidates = [
            ("sorted", [args.sorted_exe, source, "-", "stop_id"], expected),
            ("cached", [args.cached_exe, source, "-", "stop_id"], expected),
            ("validation_only", [args.validation_exe, source, "-", "stop_id"], b""),
            ("rust", [rust, source, "stop_id"], expected),
            ("duckdb", [args.node, Path(__file__).with_name("duckdb_count.cjs"),
                        args.importer, source, "stop_id"], expected),
        ]
        observed = defaultdict(list)
        for round_number in range(6):
            start = round_number % len(candidates)
            ordered = candidates[start:] + candidates[:start]
            if round_number % 2:
                ordered.reverse()
            for candidate in ordered:
                result = check(*candidate)
                if round_number != 0:
                    trials.append(dict(archive_sha256=checksum, round=round_number, **result))
                    observed[result["method"]].append(result)
        results[checksum] = {
            label: {key: median(result[key] for result in items)
                    for key in ("wall_seconds", "cpu_seconds", "max_rss_bytes")}
            for label, items in observed.items()
        }
    return {"medians": results, "trials": trials}


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("sorted-exe", "cached-exe", "validation-exe", "node", "importer"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(strict=True), required=True)
    parser.add_argument("--feed", nargs=2, metavar=("ARCHIVE", "SHA256"), action="append", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-key-calibration-") as temporary:
        work = Path(temporary).resolve()
        target = work / "target"
        manifest = Path(__file__).parent / "control/Cargo.toml"
        run(["cargo", "build", "--locked", "--release", "--manifest-path", manifest,
             "--target-dir", target], check=True)
        result = trial(args, work, target / "release/key-count-control")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
