"""Independent native CLI grader for the TSV file-processing benchmark."""

import argparse
from dataclasses import dataclass
from functools import lru_cache
import io
import json
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time
from typing import Optional


MAX_BYTES = 8 * 1024 * 1024
OUTPUT_BEFORE = b"previous output\n"
EXIT_USAGE = 64
EXIT_DATA = 65
EXIT_IO = 74
KEYS = b"ABCD"
ROW = re.compile(rb"([A-D])\t(0|[1-9][0-9]{0,2})")
STAGES = ("initial", "change", "repair")
TASKS = ("tsv-sum", "tsv-count")


def expected(data, *, task, stage):
    if len(data) > MAX_BYTES:
        return None
    totals = dict.fromkeys(KEYS, 0)
    for line in io.BytesIO(data):
        if line.endswith(b"\n"):
            line = line[:-1]
            if stage != "initial" and line.endswith(b"\r"):
                line = line[:-1]
        match = ROW.fullmatch(line)
        if match is None:
            return None
        key, amount = match.groups()
        totals[key[0]] += int(amount) if task == "tsv-sum" else 1
    return b"".join(bytes([key]) + f"\t{total}\n".encode("ascii") for key, total in totals.items())


@dataclass(frozen=True)
class Case:
    name: str
    data: Optional[bytes]
    destination: str = "absent"
    arguments: tuple[str, ...] = ("input.tsv", "output.tsv")
    measured: bool = False

    @lru_cache(maxsize=256)
    def outcomes(self, task, stage):
        original = OUTPUT_BEFORE if self.destination == "existing" else None
        if len(self.arguments) != 2:
            return EXIT_USAGE, original
        if self.data is None:
            return EXIT_IO, original
        output = expected(self.data, task=task, stage=stage)
        if output is None:
            return EXIT_DATA, original
        if self.destination == "directory":
            return EXIT_IO, None
        return 0, output


@lru_cache(maxsize=1)
def cases():
    return (
        Case("no_arguments", b"A\t1\n", arguments=()),
        Case("extra_argument", b"A\t1\n", "existing", ("input.tsv", "output.tsv", "extra")),
        Case("empty", b""),
        Case("mixed_keys", b"D\t9\nA\t12\nB\t0\nA\t8\n", "existing"),
        Case("unterminated_final_row", b"C\t999"),
        Case("hundreds", b"D\t100\nA\t999\nD\t99\n"),
        Case("crlf_and_lf", b"A\t4\r\nD\t50\nD\t7\r\nB\t21", "existing"),
        Case("bare_cr", b"A\t1\r", "existing"),
        Case("invalid_key", b"E\t3\n"),
        Case("blank_row", b"B\t9\n\n"),
        Case("bad_separator", b"D 7\n"),
        Case("leading_zero", b"B\t007\n", "existing"),
        Case("negative_value", b"D\t-1\n", "existing"),
        Case("out_of_range", b"A\t2\nD\t1000\n", "existing"),
        Case("embedded_nul", b"C\t2\x00\n", "existing"),
        Case("non_ascii", b"C\t\xff\n"),
        Case("missing_input", None, "existing"),
        Case("output_is_directory", b"A\t9\n", "directory"),
        Case("input_limit", b"A\t0\n" * (MAX_BYTES // 4)),
        Case("oversize_input", b"A\t0\n" * (MAX_BYTES // 4) + b"A", "existing"),
        Case("throughput", b"A\t999\nC\t100\nB\t0\nD\t87\n" * 120_000, measured=True),
    )


def exercise(executable, directory, case, outcome):
    input_file = directory / "input.tsv"
    if case.data is not None:
        input_file.write_bytes(case.data)
    output = directory / "output.tsv"
    if case.destination == "existing":
        output.write_bytes(OUTPUT_BEFORE)
    elif case.destination == "directory":
        output.mkdir()
        (output / "sentinel").write_bytes(OUTPUT_BEFORE)

    started = time.perf_counter()
    try:
        process = subprocess.run(
            [executable, *case.arguments], cwd=directory, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=2,
        )
    except subprocess.TimeoutExpired:
        return {"name": case.name, "passed": False, "timeout": True}, None
    elapsed = time.perf_counter() - started

    wanted_exit, wanted_output = outcome
    if case.destination == "directory":
        matches_output = (
            not output.is_symlink() and output.is_dir()
            and set(p.name for p in output.iterdir()) == {"sentinel"}
            and not (output / "sentinel").is_symlink()
            and (output / "sentinel").is_file()
            and (output / "sentinel").read_bytes() == OUTPUT_BEFORE
        )
    elif wanted_output is None:
        matches_output = not output.exists() and not output.is_symlink()
    else:
        matches_output = (not output.is_symlink() and output.is_file()
                          and output.stat().st_size == len(wanted_output)
                          and output.read_bytes() == wanted_output)
    expected_entries = set()
    if case.data is not None:
        expected_entries.add(input_file.name)
    if wanted_output is not None or case.destination == "directory":
        expected_entries.add(output.name)
    clean = {entry.name for entry in directory.iterdir()} == expected_entries
    input_preserved = (
        not input_file.is_symlink() and input_file.is_file()
        and input_file.stat().st_size == len(case.data) and input_file.read_bytes() == case.data
        if case.data is not None else not input_file.exists()
    )
    row = {
        "name": case.name, "exit": process.returncode, "expected_exit": wanted_exit,
        "matches_output": matches_output, "input_preserved": input_preserved,
        "clean_directory": clean, "stdout_empty": not process.stdout,
    }
    row["passed"] = process.returncode == wanted_exit and all(
        row[name] for name in ("matches_output", "input_preserved", "clean_directory", "stdout_empty")
    )
    return row, elapsed


def grade(executable, workspace, *, task, stage, repetitions=7):
    results, timings = [], []
    for case in cases():
        outcome = case.outcomes(task, stage)
        with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
            result, _ = exercise(executable, Path(folder), case, outcome)
        if case.measured and result["passed"]:
            for _ in range(repetitions):
                with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
                    repeated, elapsed = exercise(executable, Path(folder), case, outcome)
                if not repeated["passed"]:
                    result = {**repeated, "failed_during_timing": True}
                    timings.clear()
                    break
                timings.append(elapsed)
        results.append(result)
    return {
        "cases": results, "passed": all(row["passed"] for row in results),
        "native_median_seconds": statistics.median(timings) if timings else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--task", choices=TASKS, default=TASKS[0])
    parser.add_argument("--stage", choices=STAGES, default=STAGES[0])
    args = parser.parse_args()
    executable = args.executable.resolve()
    if not executable.is_file():
        parser.error("executable does not exist")
    with tempfile.TemporaryDirectory(prefix="coctra-tsv-grade-") as workspace:
        result = grade(executable, Path(workspace), task=args.task, stage=args.stage)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
