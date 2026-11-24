"""Run independent native file-processing CLI tests in isolated directories."""

from dataclasses import dataclass
from pathlib import Path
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
STAGES = ("initial", "change", "repair")


@dataclass(frozen=True)
class Case:
    name: str
    data: Optional[bytes]
    destination: str = "absent"
    arguments: Optional[tuple[str, ...]] = None
    measured: bool = False

    def outcome(self, output):
        original = OUTPUT_BEFORE if self.destination == "existing" else None
        if self.arguments is not None and len(self.arguments) != 2:
            return EXIT_USAGE, original
        if self.data is None:
            return EXIT_IO, original
        if output is None:
            return EXIT_DATA, original
        if self.destination == "directory":
            return EXIT_IO, None
        return 0, output


def case_passed(row):
    return not row.get("timeout") and row["exit"] == row["expected_exit"] and all(
        row[key] for key in ("matches_output", "input_preserved", "clean_directory", "stdout_empty")
    )


def exercise(executable, directory, case, outcome, filenames):
    input_file = directory / filenames[0]
    if case.data is not None:
        input_file.write_bytes(case.data)
    output = directory / filenames[1]
    if case.destination == "existing":
        output.write_bytes(OUTPUT_BEFORE)
    elif case.destination == "directory":
        output.mkdir()
        (output / "sentinel").write_bytes(OUTPUT_BEFORE)

    arguments = filenames if case.arguments is None else case.arguments
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [executable, *arguments], cwd=directory, stdin=subprocess.DEVNULL,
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
    row["passed"] = case_passed(row)
    return row, elapsed


def grade(executable, workspace, workload, filenames, repetitions):
    results, timings = [], []
    for case, outcome in workload:
        with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
            result, _ = exercise(executable, Path(folder), case, outcome, filenames)
        if case.measured and result["passed"]:
            for _ in range(repetitions):
                with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
                    repeated, elapsed = exercise(executable, Path(folder), case, outcome, filenames)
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
