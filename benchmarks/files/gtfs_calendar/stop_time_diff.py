"""Reproduce the two-input stop-time comparison on independently decoded GTFS."""

from argparse import ArgumentParser
import csv
from hashlib import file_digest
import json
from pathlib import Path
from resource import RUSAGE_CHILDREN, getrusage
from shutil import copyfileobj
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT

from .mbta_import import verified_archive
from .stop_time_projection import elapsed


COMPONENT = ROOT / "apps/gtfs-stop-times/stop-times.component.json"
FIELDS = ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time")


def observations(path, *, ordered=True):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        head = handle.readline()
        if not head.endswith("\n"):
            raise ValueError(f"{path.name}: missing or unterminated header")
        header, = csv.reader([head], strict=True)
        if any(header.count(name) != 1 for name in FIELDS):
            raise ValueError(f"{path.name}: missing or repeated required header")
        trip, sequence, stop, arrival, departure = map(header.index, FIELDS)
        prior_key = None
        for record, line in enumerate(handle, 2):
            if not line.endswith("\n"):
                raise ValueError(f"{path.name}: unterminated record {record}")
            row, = csv.reader([line], strict=True)
            if len(row) != len(header) or not row[trip] or not row[sequence].isascii() \
                    or not row[sequence].isdecimal() or any("\t" in value for value in row):
                raise ValueError(f"{path.name}: invalid stop record {record}")
            number = int(row[sequence])
            if number > 2**31 - 1:
                raise ValueError(f"{path.name}: out of range sequence at record {record}")
            key = (row[trip], number)
            if ordered and prior_key is not None and prior_key >= key:
                raise ValueError(f"{path.name}: unordered or duplicate key at record {record}")
            prior_key = key
            yield key, (row[stop], elapsed(row[arrival]), elapsed(row[departure]))


def count_differences(before, after):
    counts = dict(matched=0, changed=0, left_only=0, right_only=0)
    left, right = next(before, None), next(after, None)
    while left is not None or right is not None:
        if right is None or (left is not None and left[0] < right[0]):
            counts["left_only"] += 1
            left = next(before, None)
        elif left is None or right[0] < left[0]:
            counts["right_only"] += 1
            right = next(after, None)
        else:
            counts["matched" if left[1] == right[1] else "changed"] += 1
            left, right = next(before, None), next(after, None)
    return counts


def compare_paths(before, after):
    previous_limit = csv.field_size_limit(1 << 20)
    try:
        return count_differences(observations(before), observations(after))
    finally:
        csv.field_size_limit(previous_limit)


def describe(path, checksum):
    with path.open("rb") as source:
        return dict(archive_sha256=checksum, member_bytes=path.stat().st_size,
                    member_sha256=file_digest(source, "sha256").hexdigest())


def extract(path, checksum, target):
    with verified_archive(path, checksum) as archive, archive.open("stop_times.txt") as source, \
            target.open("xb") as destination:
        copyfileobj(source, destination)
    return describe(target, checksum)


def run_checked(command, directory, expected):
    def cpu_seconds():
        usage = getrusage(RUSAGE_CHILDREN)
        return usage.ru_utime + usage.ru_stime

    prior = cpu_seconds()
    started = perf_counter()
    candidate = run(command, cwd=directory, capture_output=True, timeout=120, check=True)
    wall = perf_counter() - started
    cpu = cpu_seconds() - prior
    measured = json.loads(candidate.stdout)
    if measured != expected or candidate.stderr:
        raise ValueError((expected, measured, candidate.stderr))
    return dict(wall_seconds=round(wall, 4), cpu_seconds=round(cpu, 4))


def strict_calibration(directory, rust, commands, expected, rounds):
    component = json.loads(COMPONENT.read_bytes())
    controls = directory / "control"
    controls.mkdir()
    receipts = []
    for node in component["nodes"].values():
        argv = node.get("argv", [])
        if argv[:2] != ["--mode", "compare"]:
            continue
        for name, contents in node["files"]["setup"].items():
            (controls / name).write_text(contents, encoding="utf-8")
        streams = node["streams"]
        process = run([rust, *argv[2:]], cwd=controls, input=streams.get("stdin", "").encode(),
                      capture_output=True, timeout=8)
        if ((process.returncode, process.stdout, process.stderr) !=
                (node["exit_code"], streams["stdout"].encode(), streams["stderr"].encode())):
            raise ValueError((node["statement"], process))
        for name, contents in node["files"]["expect"].items():
            if (controls / name).read_bytes() != contents.encode():
                raise ValueError(f"Rust control modified {name}")
        receipts.append(node["statement"])
    if not receipts:
        raise ValueError("no comparison controls to run")
    trials = []
    for attempt in range(rounds + 1):
        order = tuple(commands) if attempt % 2 == 0 else tuple(reversed(commands))
        for program in order:
            measurement = run_checked(commands[program], directory, expected)
            if attempt != 0:
                trials.append(dict(round=attempt, program=program, **measurement))
    medians = {program: {field: median(row[field] for row in trials if row["program"] == program)
                         for field in ("wall_seconds", "cpu_seconds")}
               for program in commands}
    return dict(controls=receipts, medians=medians, trials=trials)


def compare(directory, executable, before, after, *, rust=None, rounds=5):
    left = directory / "before.csv"
    right = directory / "after.csv"
    inputs = [extract(Path(spec[0]), spec[1], target)
              for spec, target in zip((before, after), (left, right))]
    started = perf_counter()
    expected = compare_paths(left, right)
    oracle_seconds = perf_counter() - started
    mizume = [executable, "--mode", "compare", left, right]
    if rust is None:
        measurements = {"mizume": run_checked(mizume, directory, expected)}
    else:
        measurements = strict_calibration(directory, rust, {"mizume": mizume, "rust": [rust, left, right]},
                                          expected, rounds)
        with rust.open("rb") as program:
            measurements["rust_sha256"] = file_digest(program, "sha256").hexdigest()
    return dict(before=inputs[0], after=inputs[1], counts=expected,
                python_seconds=round(oracle_seconds, 4), **measurements)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=lambda path: Path(path).resolve(strict=True))
    for name in ("before", "after"):
        parser.add_argument("--" + name, required=True, nargs=2, metavar=("ARCHIVE", "SHA256"))
    parser.add_argument("--rust", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with TemporaryDirectory(prefix="mizume-stop-time-diff-") as temporary:
        root = Path(temporary).resolve()
        receipt = publish_component(args.binary, root / "comparison.spg.json", COMPONENT)
        result = compare(root, root / COMPONENT.parent.name, args.before, args.after,
                         rust=args.rust, rounds=args.rounds)
        result["artifact_sha256"] = receipt["artifact"]["sha256"]
        result["retained_native_requirements"] = len(receipt["verified_requirements"])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
