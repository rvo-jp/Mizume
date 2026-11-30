"""Measure staged stop-time comparison and observed temporary-space usage."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path
import resource
from statistics import median
from shutil import which
import sqlite3
from subprocess import check_output
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from benchmarks.support import ROOT, capture_process


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def observe(command, directory):
    monitored = Event()
    high_water = [0]

    def watch():
        while not monitored.is_set():
            sizes = []
            for path in directory.rglob("*"):
                try:
                    if path.is_file():
                        sizes.append(path.stat().st_size)
                except FileNotFoundError:
                    pass
            high_water[0] = max(high_water[0], sum(sizes))
            monitored.wait(0.02)

    watch_thread = Thread(target=watch)
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    watch_thread.start()
    try:
        status, output, error, elapsed = capture_process(command, ROOT, timeout=180)
    finally:
        monitored.set()
        watch_thread.join()
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if status != 0 or error or list(directory.iterdir()):
        raise ValueError((status, error.decode(errors="replace"), list(directory.iterdir())))
    return {
        "counts": json.loads(output), "wall_seconds": elapsed,
        "cpu_seconds": (usage_after.ru_utime - usage_before.ru_utime
                        + usage_after.ru_stime - usage_before.ru_stime),
        "sampled_scratch_bytes": high_water[0],
    }


def trial(projector, codec, before, after, directory, mode):
    module = {
        "existing": "compare_unsorted",
        "staged": "compare_bounded",
        "compressed": "compare_bounded",
        "sqlite": "sqlite_stop_counts",
    }[mode]
    command = [sys.executable, "-m", f"benchmarks.files.gtfs_calendar.{module}",
               "--scratch", directory, before, after]
    if mode != "sqlite":
        command.extend(("--projector", projector))
    if mode == "compressed":
        command.extend(("--codec", codec))
    return observe(command, directory)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("projector", "codec", "before", "after"):
        parser.add_argument(name, type=lambda folder: Path(folder).resolve(strict=True))
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--expect", type=json.loads)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    modes = ("existing", "staged", "compressed", "sqlite")
    records = {mode: [] for mode in modes}
    expected = args.expect
    for number in range(args.trials + 1):
        order = modes if number % 2 == 0 else modes[::-1]
        for mode in order:
            with TemporaryDirectory(prefix="mizume-sort-trial-", dir=args.scratch) as folder:
                row = trial(args.projector, args.codec, args.before, args.after, Path(folder), mode)
            if expected is None:
                expected = row["counts"]
            if expected != row["counts"]:
                raise ValueError((mode, expected, row))
            if number:
                records[mode].append(row)
    print(json.dumps({
        "projector_sha256": digest(args.projector),
        "codec_sha256": digest(args.codec),
        "sort": check_output(["sort", "--version"], text=True).splitlines()[0],
        "sort_sha256": digest(Path(which("sort"))),
        "sqlite_version": sqlite3.sqlite_version,
        "inputs": {side: {"sha256": digest(input_), "bytes": input_.stat().st_size}
                   for side, input_ in (("before", args.before), ("after", args.after))},
        "expected": expected, "sampling_interval_seconds": 0.02,
        "observations": records,
        "medians": {mode: {metric: median(row[metric] for row in rows)
                          for metric in ("wall_seconds", "cpu_seconds", "sampled_scratch_bytes")}
                    for mode, rows in records.items()},
    }, indent=2))


if __name__ == "__main__":
    main()
