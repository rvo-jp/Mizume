"""Compare actual output reports and verification cost with the earlier native driver."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import random
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT


SIZES = (0, 1, 64, 4096, 8209)


def make_project(binary, project):
    e = GraphEdits()
    output = e.node("parameter", name="output", ty="byte_output")
    last = e.binary("size_subtract", e.node("view_len", view=e.read(output)), e.node("size", value=1))
    result = e.node("view_write_byte", view=e.read(output), index=last, value=e.integer(90))
    function = e.node("function", name="write_last_byte", params=[output], returns="bool",
                      body=e.node("block", statements=[]), result=result)
    e.node("module", name="writer", functions=[function], exports=[function])
    intentional = {}
    for n in SIZES:
        initial = [33] * n
        for accepted in (True, False) if n else (True,):
            expected = (initial[:-1] + [90]) if n and accepted else initial
            case = e.node("requirement", statement="Locate an incorrect output byte",
                          targets=[function], retained=True, expected_result=bool(n),
                          inputs=[{"output": {"initial": initial, "expected": expected}}])
            if not accepted:
                intentional[case] = (n-1, 33, 90)
    e.commit(binary, project)
    return intentional


def run_check(binary, project, intentional):
    started = monotonic()
    process = subprocess.run([binary, "call", project, "verify", "{}"], cwd=project.parent,
                             capture_output=True, check=True, timeout=90)
    elapsed = monotonic() - started
    result = json.loads(process.stdout)
    failures = {}
    for check in result["function_checks"]:
        if check["passed"]:
            continue
        difference, = [item["first_difference"] for item in check["outputs"] if "first_difference" in item]
        failures[check["requirement"]] = (difference["index"], difference["expected"], difference["actual"])
    if failures != intentional or len(result["function_checks"]) != 2 * len(SIZES) - 1:
        raise ValueError("verification did not reproduce the exact expected errors", result)
    return result, elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="binary with the former handwritten comparison")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binaries = {"previous": args.before.resolve(), "bundled_spg": args.binary.resolve()}
    rng = random.Random(0)
    with TemporaryDirectory(prefix="mizume-fixture-diagnostics-") as work:
        graph = Path(work).resolve() / "fixtures.spg.json"
        intentional = make_project(binaries["previous"], graph)
        initial = graph.read_bytes()
        timings = {arm: [] for arm in binaries}
        canonical_report = None
        for index in range(6):
            arms = list(binaries)
            rng.shuffle(arms)
            for arm in arms:
                observed, duration = run_check(binaries[arm], graph, intentional)
                if index:
                    timings[arm].append(round(duration, 6))
                if canonical_report is None:
                    canonical_report = observed
                elif canonical_report != observed:
                    raise ValueError("the processors reported different native acceptance results")
        if graph.read_bytes() != initial:
            raise ValueError("native verification changed the stored contract")
    report = {
        "environment": platform.platform(),
        "processors": {arm: sha256(binary.read_bytes()).hexdigest() for arm, binary in binaries.items()},
        "cases": 2 * len(SIZES) - 1,
        "bytes_per_fixture": SIZES,
        "observed_failures": intentional,
        "seconds": timings,
        "median_seconds": {arm: median(samples) for arm, samples in timings.items()},
    }
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
