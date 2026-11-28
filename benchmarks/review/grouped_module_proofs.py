"""Compare repeated exact return checks through the ordinary retained module proof."""
from argparse import ArgumentParser
from ctypes import CDLL, c_int32
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from platform import machine, system
from shutil import which
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, exchange, git

VALUES = (-2**31, -1_000_000, -7, 0, 7, 1_000_000, 2**31-1)


def source_graph(binary, path, count, *, different):
    e = GraphEdits()
    helpers = []
    constants = []
    for op, offset in (("add", 41), ("subtract", 7)):
        value, = e.parameters(["x"])
        literal = e.integer(offset)
        result = e.binary(op, e.read(value), literal)
        helpers.append(e.function(op, [value], result))
        constants.append(literal)
    available = []
    for index in range(count):
        value, = e.parameters(["x"])
        left = e.node("call", function=helpers[0], args=[e.read(value)])
        if different and index in (1, 2):
            result = left
        else:
            right = e.node("call", function=helpers[1], args=[e.read(value)])
            result = e.binary("add", e.binary("add", left, right), e.integer(index))
        available.append(e.function(f"f_{index}", [value], result))
    scope = e.node("module", name="calculation", functions=[*helpers, *available], exports=available)
    for index, public in enumerate(available):
        e.node("c_export", symbol=f"f_{index}", function=public, arity=1)
    e.commit(binary, path)
    return scope, constants, available, e.next_id


def candidate(binary, root, count, scenario):
    root.mkdir()
    project = root / "project.spg.json"
    scope, constants, available, next_id = source_graph(binary, project, count, different=scenario=="different")
    git(root, "init", "--quiet")
    git(root, "add", project.name)
    git(root, "commit", "--quiet", "-m", "Approve the module")
    reference = git(root, "rev-parse", "HEAD").stdout.strip()
    old = project.read_bytes()
    edits = GraphEdits(1, next_id)
    if scenario != "unchanged":
        for identifier, number in zip(constants, (50, 16), strict=True):
            edits.requests.append(dict(op="replace", id=identifier, node=dict(kind="i32", value=number)))
    requirement = edits.node("requirement", statement="Preserve the module's original returns",
                             targets=[scope], retained=True, preserve_result_from=reference)
    edits.commit(binary, project)
    return project, old, requirement, available


def check(binary, project, count, scenario, requirement, available):
    strict = scenario == "different"
    before = project.read_bytes()
    traffic, events, results = exchange(binary, project, [("verify", dict(strict=strict, summary=True))])
    result, = results
    assert project.read_bytes() == before
    assert events[0]["result"]["isError"] == strict, result
    if strict:
        issue, = result["diagnostics"]
        assert issue["code"] == "result_equivalence_failed"
        row = issue["result_equivalence"]
        assert row["requirement"] == requirement and row["function"] == available[1]
        x, = row["inputs"]
        assert (row["baseline_result"], row["candidate_result"]) == (
            c_int32(x+41).value, c_int32(x+50).value)
    else:
        summary = result["result_equivalence_summary"]
        assert summary == dict(total=count, equivalent=count, different=0, unresolved=0, samples=[]), result
    return result, traffic["seconds"]*1000


def built(binary, source, output):
    event, body = call(binary, source, "build", dict(artifact="dylib", output=output))
    assert not event["isError"], body
    return source.with_name(output)


def native(binary, project, original, count):
    reference = project.with_name("original.spg.json")
    reference.write_bytes(original)
    old = CDLL(str(built(binary, reference, library_name("before"))))
    current = CDLL(str(built(binary, project, library_name("after"))))
    for i in range(count):
        functions = [getattr(image, f"f_{i}") for image in (old, current)]
        for function in functions:
            function.argtypes, function.restype = (c_int32,), c_int32
        for value in VALUES:
            expected = c_int32(2*value + 34 + i).value
            assert [function(value) for function in functions] == [expected, expected]
    return count * len(VALUES)


def measure(binaries, root, count, scenario, repetitions):
    project, original, requirement, available = candidate(binaries["separate"], root, count, scenario)
    results = {name: [] for name in binaries}
    expected = None
    for repeat in range(repetitions):
        order = tuple(results) if repeat % 2 == 0 else tuple(reversed(results))
        for arm in order:
            result, ms = check(binaries[arm], project, count, scenario, requirement, available)
            if expected is None:
                expected = result
            assert result == expected, (arm, scenario, result)
            results[arm].append(ms)
    solver = environ.get("MIZUME_Z3") or which("z3")
    wrapper = root / "count-solver"
    wrapper.write_text('#!/bin/sh\nprintf "1\\n" >> "$MIZUME_MODULE_PROOF_CALLS"\n'
                       'exec "$MIZUME_MODULE_PROOF_SOLVER" "$@"\n')
    wrapper.chmod(0o700)
    counts = {}
    for arm, binary in binaries.items():
        log = root / f"{arm}.calls"
        with patch.dict(environ, dict(MIZUME_Z3=str(wrapper), MIZUME_MODULE_PROOF_CALLS=str(log),
                                      MIZUME_MODULE_PROOF_SOLVER=solver)):
            assert check(binary, project, count, scenario, requirement, available)[0] == expected
        counts[arm] = len(log.read_text().splitlines()) if log.exists() else 0
    independent = {}
    if scenario == "compensating":
        for arm, binary in binaries.items():
            place = root / arm
            place.mkdir()
            source = place / "project.spg.json"
            source.write_bytes(project.read_bytes())
            independent[arm] = native(binary, source, original, count)
    return dict(count=count, scenario=scenario, medians_ms={a:median(rows) for a,rows in results.items()},
                trials_ms=results, solver_invocations=counts, independent_native_pairs=independent)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("separate", type=Path)
    parser.add_argument("grouped", type=Path)
    parser.add_argument("--boundaries", type=int, nargs="+", default=[200, 1000])
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if any(count < 3 or count > 1500 for count in args.boundaries) or args.repetitions < 1:
        parser.error("provide at least 3 and at most 1500 exports with positive repetitions")
    if not (environ.get("MIZUME_Z3") or which("z3")):
        parser.error("provide Z3")
    binaries = {mode:getattr(args,mode).resolve() for mode in ("separate","grouped")}
    with TemporaryDirectory(prefix="mizume-grouped-module-") as directory:
        root = Path(directory).resolve()
        outcomes = [measure(binaries, root / f"{count}-{scenario}", count, scenario, args.repetitions)
                    for count in args.boundaries for scenario in ("unchanged", "compensating", "different")]
    print(json.dumps(dict(host=f"{system()}-{machine()}", outcomes=outcomes,
                          binaries={mode:sha256(path.read_bytes()).hexdigest() for mode,path in binaries.items()}),
                     indent=2))


if __name__ == "__main__":
    main()
