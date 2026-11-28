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
from benchmarks.compatibility.qoi.qoi_record_proof import checked
from benchmarks.file_folds.solver_budget import write_solver_shim
from benchmarks.migration.retained_preflight import approved, digest
from benchmarks.native.native_ci_pressure import pressure
from benchmarks.support import GraphEdits, call, commit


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


def with_direct_read(root, binary):
    graph, _, proposal, holes, requirement = fixture(root, binary)
    state = json.loads(graph.read_bytes())
    target, = state["nodes"][str(requirement)]["targets"]
    function = state["nodes"][str(target)]
    param = function["params"][0]
    edits = GraphEdits(revision=state["revision"], next_id=state["next_id"])
    # Preserve runtime behavior while making one use of the raw input visible.
    zero = edits.binary("subtract", edits.read(param), edits.read(param))
    result = edits.binary("add", function["result"], zero)
    edits.requests.append(dict(op="replace", id=target, node=dict(function, result=result)))
    edits.commit(binary, graph)
    plan = commit(graph.parent, "Approve the equivalent full-width representation")
    return graph, plan, dict(proposal, revision=state["revision"] + 1), holes, requirement

def measure_build_pressure(binaries, solver, zstandard, jobs, repetitions, *, full_width=False):
    with TemporaryDirectory(prefix="mizume-paeth-ci-pressure-") as temporary:
        root = Path(temporary).resolve()
        prepare = with_direct_read if full_width else fixture
        graph, _, proposal, holes, requirement = prepare(root / "seed", binaries[0])
        change = dict(op="replace", id=holes[1], node=dict(kind="i32", value=0))
        result = checked(binaries[0], graph, "apply", dict(revision=proposal["revision"], edits=[change]))
        plan = commit(graph.parent, "Approve the native-equivalent Paeth tie choice")
        proposal["revision"] = result["revision"]
        grade = {"fixture": (graph, plan, proposal, holes, requirement), "exhaustive": full_domain(root)}
        runs = []
        for index in range(repetitions):
            for offset in range(len(binaries)):
                arm = (index + offset) % len(binaries)
                profiles = (0, jobs) if (index + offset) % 2 else (jobs, 0)
                for workers in profiles:
                    folder = root / f"{index}-{arm}-{workers}"
                    with pressure(workers, zstandard, root) as completed:
                        row = trial(binaries[arm], folder, solver, grade, "release", 0)
                    runs.append(dict(arm=arm, repetition=index, workers=workers, compilations=sum(completed), **row))
    return dict(host=f"{system()} {machine()}", z3=check_output([solver, "-version"], text=True).strip(),
                binary_sha256=[digest(binary) for binary in binaries], trials=runs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs="+", help="baseline then one or more candidates")
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--zstd-source", type=Path, help="use actual compiles of this extracted Zstandard source")
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--full-width", action="store_true", help="retain a raw read that prevents input projection")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    binaries = [binary.resolve() for binary in args.binaries]
    solver = args.z3.resolve()
    if args.zstd_source:
        if len(binaries) < 2 or args.jobs < 1:
            parser.error("build pressure requires at least two binaries and a positive worker count")
        result = measure_build_pressure(binaries, solver, args.zstd_source.resolve(), args.jobs,
                                        args.repetitions, full_width=args.full_width)
    else:
        if args.full_width:
            parser.error("--full-width requires --zstd-source")
        if len(binaries) != 2:
            parser.error("the solver pause comparison requires exactly two binaries")
        result = measure(binaries, solver, args.repetitions)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
