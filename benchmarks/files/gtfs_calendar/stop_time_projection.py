"""Compare native stop-time projection with Python and Rust on verified inputs."""

from argparse import ArgumentParser
import csv
import json
from pathlib import Path
import re
from shutil import copyfileobj
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter

from .mbta_import import digest, verified_archive


TIME = re.compile(r"([0-9]+):([0-5][0-9]):([0-5][0-9])")


def elapsed(text):
    if not text:
        return ""
    match = TIME.fullmatch(text)
    if match is None:
        raise ValueError(f"invalid time: {text!r}")
    hours, minutes, seconds = map(int, match.groups())
    value = hours * 3600 + minutes * 60 + seconds
    if value > (2**63 - 1) // 1_000_000:
        raise OverflowError(f"invalid time: {text!r}")
    return str(value)


def identity(text):
    return '"' + text.replace('"', '""') + '"'


def reference(source, result):
    with source.open(encoding="utf-8-sig", newline="") as handle, \
            result.open("x", encoding="utf-8", newline="\n", buffering=65_536) as output:
        rows = csv.reader(handle, strict=True)
        header = next(rows)
        fields = ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time")
        if any(header.count(name) != 1 for name in fields):
            raise ValueError("required columns are missing or repeated")
        trip, sequence, stop, arrival, departure = [header.index(name) for name in fields]
        count = 0
        for row in rows:
            if len(row) != len(header) or not row[trip]:
                raise ValueError(f"invalid stop record {count + 2}")
            output.write(f"stop\t{identity(row[trip])}\t{int(row[sequence])}\t{identity(row[stop])}\t"
                         f"{elapsed(row[arrival])}\t{elapsed(row[departure])}\n")
            count += 1
    return count


def quote_all(source, result):
    with source.open(encoding="utf-8-sig", newline="") as handle, \
            result.open("x", encoding="utf-8", newline="") as output:
        rows = csv.reader(handle, strict=True)
        csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(rows)


def compare(trials, source, expected_sha256, directory, repetitions):
    results = {}
    for index in range(repetitions):
        order = trials if index % 2 == 0 else list(reversed(trials))
        for name, executable in order:
            output = directory / f"{name}.tsv"
            started = perf_counter()
            process = run([executable, source, output], capture_output=True, timeout=120, check=True)
            elapsed_seconds = perf_counter() - started
            if process.stdout or process.stderr or digest(output) != expected_sha256:
                raise ValueError(f"{name} produced different observations")
            output.unlink()
            results.setdefault(name, []).append(elapsed_seconds)
    return {name: {"seconds": samples, "median_seconds": median(samples)}
            for name, samples in results.items()}


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("projector", "rust"):
        parser.add_argument("--" + name, required=True, type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--archive", action="append", required=True, nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--quote-all", action="store_true")
    args = parser.parse_args()
    if args.repetitions <= 0:
        parser.error("--repetitions must be positive")
    evidence = {}
    for name, digest_hex in args.archive:
        archive = Path(name).resolve(strict=True)
        with TemporaryDirectory(prefix="mizume-stop-time-projection-") as temporary:
            directory = Path(temporary)
            source, expected = [directory / name for name in ("source.csv", "expected.tsv")]
            with verified_archive(archive, digest_hex) as feed, feed.open("stop_times.txt") as handle, \
                    source.open("xb") as output:
                copyfileobj(handle, output)
            started = perf_counter()
            count = reference(source, expected)
            python_seconds = perf_counter() - started
            expected_sha256 = digest(expected)
            trials = [("mizume", args.projector), ("rust_csv", args.rust)]
            evidence[archive.name] = {
                "archive_sha256": digest_hex, "source_sha256": digest(source),
                "input_bytes": source.stat().st_size, "rows": count,
                "observed_sha256": expected_sha256, "python_seconds": python_seconds,
                "original": compare(trials, source, expected_sha256, directory, args.repetitions),
            }
            if args.quote_all:
                quoted = directory / "quoted.csv"
                quote_all(source, quoted)
                evidence[archive.name]["quoted"] = {
                    "input_bytes": quoted.stat().st_size, "source_sha256": digest(quoted),
                    **compare(trials, quoted, expected_sha256, directory, args.repetitions),
                }
    print(json.dumps({**evidence, "executables": {
        "mizume": digest(args.projector), "rust_csv": digest(args.rust),
    }}, indent=2))


if __name__ == "__main__":
    main()
