"""Compare native backends with identical SPGs and alternating execution order."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
import time

from benchmarks.files import file_cli
from benchmarks.files import hex_decode
from benchmarks.files import rle_decode
from benchmarks.files import tsv
from benchmarks.support import ROOT, submit
from benchmarks.agents.compare import version


def order(pair):
    return ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")


def timed_executables(folder, executables, filenames, workload):
    timings = {arm: [] for arm in executables}
    [(case, expected)] = [item for item in workload if item[0].measured]
    for pair in range(16):
        for arm in order(pair):
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                row, elapsed = file_cli.exercise(executables[arm], Path(tmp), case, expected, filenames)
            if not row["passed"]:
                raise ValueError(f"{arm} failed timed run {pair}")
            timings[arm].append(1000 * elapsed)
    return timings


def compare(folder, binaries, example, filenames, workload):
    source = folder / "program.spg.json"
    commands = map(json.loads, (ROOT / "examples" / example).read_text().splitlines())
    submit(binaries["baseline"], source, [op for op in commands if op["op"] not in {"compile", "verify"}])
    seed_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    results = {arm: {"build_ms": [], "run_ms": []} for arm in binaries}
    executables = {}
    for pair in range(4):
        for arm in order(pair):
            executable = folder / f"{arm}-{pair}"
            started = time.perf_counter()
            submit(binaries[arm], source, [{"op": "compile", "output": str(executable)}])
            results[arm]["build_ms"].append(1000 * (time.perf_counter() - started))
            executables[arm] = executable
    for arm, executable in executables.items():
        verification, = submit(binaries[arm], source, [{"op": "verify"}])
        checks = verification["checks"]
        grade = file_cli.grade(executable, folder, workload, filenames, repetitions=0)
        if not grade["passed"] or not checks or not all(check["passed"] for check in checks):
            raise ValueError(f"{arm} failed native or persisted checks")
        results[arm].update(native_cases=len(grade["cases"]), persisted_checks=len(checks),
                            executable_bytes=executable.stat().st_size)
    timings = timed_executables(folder, executables, filenames, workload)
    for arm, measurements in timings.items():
        results[arm]["run_ms"] = measurements
    for arm in results.values():
        arm["median_build_ms"] = statistics.median(arm["build_ms"])
        arm["median_run_ms"] = statistics.median(arm["run_ms"])
    if hashlib.sha256(source.read_bytes()).hexdigest() != seed_hash:
        raise ValueError("benchmark modified the committed SPG")
    return {"spg_sha256": seed_hash, **results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in order(0):
        parser.add_argument("--" + arm, type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    binaries = vars(args)
    report = {"clang": version(["clang", "--version"]),
              "binaries": {arm: hashlib.sha256(path.read_bytes()).hexdigest() for arm, path in binaries.items()},
              "tasks": {}}
    for example, filenames, workload in (
        ("rle.jsonl", rle_decode.FILENAMES, rle_decode.workload("repair")),
        ("hex.jsonl", hex_decode.FILENAMES, hex_decode.workload("repair")),
        ("tsv.jsonl", tsv.FILENAMES, tsv.workload("tsv-sum", "change")),
    ):
        with tempfile.TemporaryDirectory(prefix="mizume-backend-") as folder:
            result = compare(Path(folder), binaries, example, filenames, workload)
        report["tasks"][example] = result
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
