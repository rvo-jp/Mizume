"""Measure solver suspension and synthesis time using the Paeth release contract."""
from argparse import ArgumentParser
import json
from pathlib import Path
from platform import machine, system
from shutil import copytree
from subprocess import check_output
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.png.png_paeth_holes import seed
from benchmarks.compatibility.png.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png.png_paeth_selection import c_export
from benchmarks.compatibility.png.png_plan_selection import fixture
from benchmarks.file_folds.solver_budget import write_solver_shim
from benchmarks.migration.retained_preflight import approved, digest
from benchmarks.support import call


def trial(binary, folder, solver, grade, action, pause):
    source, plan, proposal, _, requirement = grade["fixture"]
    graph = folder / source.name
    if action == "release":
        copytree(source.parent, folder)
        policy = approved(folder, artifact="dylib", plan_from=plan)
        request = proposal
    else:
        folder.mkdir()
        request, _, _ = seed(binary, graph, max_value=1)
        policy = ""
    unchanged = graph.read_bytes()
    wrapper = write_solver_shim(folder)
    if pause:
        (folder / "suspend").touch()
    with patch.dict("os.environ", {
        "MIZUME_RELEASE_POLICY": str(policy), "MIZUME_Z3": str(wrapper),
        "MIZUME_TEST_Z3": str(solver), "MIZUME_TEST_Z3_BEFORE_PAUSE": "0.02",
        "MIZUME_TEST_Z3_PAUSE": str(pause),
    }):
        started = monotonic()
        response, report = call(binary, graph, "deliver" if action == "release" else "apply", request)
        seconds = monotonic() - started
    output = folder / proposal["output"]
    trace = folder / "solver.jsonl"
    checks = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
    if response["isError"]:
        diagnostic, = report["diagnostics"]
        expected = "postcondition_unresolved" if action == "release" else "integer_holes_unresolved"
        assert diagnostic["code"] == expected, report
        assert not output.exists() and graph.read_bytes() == unchanged
        return dict(status=expected, reason=diagnostic.get("postcondition", {}).get("reason"),
                    seconds=seconds, checks=checks)
    if action == "release":
        assert report["verified_postconditions"] == [requirement]
        assert report["artifact"]["status"] == "published"
        assert report["artifact"]["sha256"] == digest(output)
        assert graph.read_bytes() == unchanged
    else:
        assert report["completed_integer_holes"]["assignments"]
        response, build = call(binary, graph, "build", dict(artifact="dylib", output=output.name))
        assert not response["isError"] and build["status"] == "built", build
    assert grade["exhaustive"](c_export(output)) == 0
    return dict(status="completed" if action == "synthesis" else "published", seconds=seconds,
                artifact_sha256=digest(output), checks=checks, independent_inputs=256**3)


def measure(binaries, solver, repetitions):
    profiles = [("release", 0), ("release", 1.05), ("release", 2.3), ("synthesis", 0)]
    with TemporaryDirectory(prefix="mizume-paeth-solver-") as temporary:
        root = Path(temporary).resolve()
        grade = {"fixture":fixture(root / "seed", binaries[0]), "exhaustive":full_domain(root)}
        runs = []
        for index in range(repetitions):
            for arm in (index % 2, 1 - index % 2):
                for action, pause in profiles:
                    folder = root / f"{index}-{arm}-{action}-{pause}"
                    row = trial(binaries[arm], folder, solver, grade, action, pause)
                    if action == "release" and pause > 2:
                        assert row["status"] == "postcondition_unresolved", row
                        assert row["reason"] == "solver_timeout", row
                    elif action == "release" and pause:
                        assert any(c["suspended"] for c in row["checks"]), row
                    runs.append(dict(repetition=index, arm=arm, action=action, pause_seconds=pause, **row))
    return dict(host=f"{system()} {machine()}", z3=check_output([solver, "-version"], text=True).strip(),
                binary_sha256=[digest(binary) for binary in binaries], trials=runs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2, help="baseline then candidate")
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    result = measure([binary.resolve() for binary in args.binaries], args.z3.resolve(), args.repetitions)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
