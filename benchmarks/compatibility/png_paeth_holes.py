"""Fill a new Paeth predictor's tie decisions from the approved PNG contract."""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import platform
from shutil import which
from statistics import median
from subprocess import check_output, run
import os
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.png_paeth_recovery_controls import CPP, RUST, full_domain
from benchmarks.compatibility.png_paeth_selection import (
    VALUES, approved_program, binding, c_export, choice, decode_predictor, less, ranges, reference,
)
from benchmarks.migration.api_migration import GraphEdits
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.native.native_process import solver_tracker
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


def seed(binary, graph, *, max_value, require_unique_result=False):
    normalize, absolute, predicate, approved = approved_program(binary, graph)
    base = json.loads(graph.read_bytes())
    edit = GraphEdits(base["revision"], base["next_id"])
    params = edit.parameters(["left", "above", "upper_left"])
    block = []
    (left, above, diagonal), distances = ranges(edit, block, params, normalize, absolute, True)
    a, b, c = distances
    holes = []

    def prioritized(left, right):
        hole = edit.node("hole", ty="i32")
        holes.append(hole)
        include_ties = edit.binary("equal", hole, edit.integer(1))
        tied = edit.binary("equal", edit.read(left), edit.read(right))
        return edit.binary("or", less(edit, left, right), edit.binary("and", tied, include_ties))

    out = binding(edit, block, "predictor", edit.read(diagonal))
    block.append(choice(edit, prioritized(b, c), [edit.node("set", binding=out, value=edit.read(above))]))
    best_left = edit.binary("and", prioritized(a, b), prioritized(a, c))
    block.append(choice(edit, best_left, [edit.node("set", binding=out, value=edit.read(left))]))
    function = edit.node("function", name="paeth", params=params, returns="i32",
                         body=edit.node("block", statements=block), result=edit.read(out))
    edit.node("module", name="output", functions=[function], exports=[function])
    exported = edit.node("c_export", symbol="paeth", function=function, arity=3)
    edit.node("requirement", statement="Return the zero grayscale predictor", targets=[exported],
              retained=True, inputs=[0, 0, 0], expected_result=0)
    edit.commit(binary, graph)
    before = json.loads(git(graph.parent, "show", f"{approved}:{graph.name}"))
    assert str(function) not in before["nodes"]
    request = dict(revision=2, edits=[dict(op="complete_integer_holes", function=function,
                                          predicate=predicate, reference_commit=approved, holes=holes,
                                          min=0, max=max_value)])
    if require_unique_result:
        request["edits"][0]["require_unique_result"] = True
    return request, holes, normalize


def attempt(binary, root, exhaustive, expected, *, exercise, require_unique_result=False,
            time_publication=False):
    root.mkdir()
    graph = root / "program.spg.json"
    request, holes, wrong_predicate = seed(binary, graph, max_value=1,
                                          require_unique_result=require_unique_result)
    original = graph.read_bytes()
    if exercise:
        bad = dict(request, edits=[dict(request["edits"][0], predicate=wrong_predicate)])
        response, error = call(binary, graph, "apply", bad)
        assert response["isError"] and error["diagnostics"][0]["code"] == "invalid_integer_hole_predicate", error
        assert graph.read_bytes() == original
    start = monotonic()
    report = checked(binary, graph, "apply", request)
    seconds = monotonic() - start
    receipt = report["completed_integer_holes"]
    requirement = receipt["requirement"]
    assert report["verified_postconditions"] == [requirement]
    state = json.loads(graph.read_bytes())
    rule = state["nodes"][str(requirement)]["postcondition"]
    assert rule == dict(commit=receipt["reference_commit"], predicate=receipt["predicate"])
    assert state["nodes"][str(requirement)]["retained"]
    output = library_name("paeth")
    released = checked(binary, graph, "deliver", dict(revision=3, edits=[], output=output, artifact="dylib"))
    assert released["verified_postconditions"] == [requirement]
    published = monotonic()
    actual = c_export(root / output)
    assert all(actual(*inputs) == value for inputs, value in expected.items())
    assert exhaustive(actual) == 0
    result = dict(seconds=seconds, assignments=receipt["assignments"], counterexamples=receipt["counterexamples"],
                  native_artifact_sha256=sha256((root/output).read_bytes()).hexdigest(), proved=True)
    if time_publication:
        result.update(publication_seconds=published - start - seconds,
                      independent_check_seconds=monotonic() - published)
    if require_unique_result:
        assert receipt["unique_result"] is True
        result["unique_result"] = True
    if exercise:
        payload = graph.read_bytes()
        moves = [dict(op="replace", id=hole, node=dict(kind="i32", value=value))
                 for hole, value in zip(holes, [0,0,0], strict=True)]
        mismatch, details = call(binary, graph, "apply", dict(revision=3, verify=True, edits=moves))
        assert mismatch["isError"] and graph.read_bytes() == payload, details
        assert any(diag.get("postcondition", {}).get("status") == "violated"
                   for diag in details["diagnostics"]), details
        result["later_regression_rejected"] = True
    return result


def source_tests(root, exhaustive, expected):
    outputs = []
    for name, extension, text, command in (
        ("cpp", "cpp", CPP, ["clang++","-std=c++20","-O2", *SHARED_COMPILER_OPTIONS]),
        ("rust", "rs", RUST, ["rustc","--edition=2024","--crate-type=cdylib","-O"]),
    ):
        source = root / f"{name}.{extension}"
        source.write_text(text)
        library = root / library_name(name)
        run([*command, source, "-o", library], check=True, capture_output=True, timeout=30)
        actual = c_export(library)
        assert exhaustive(actual) == 0
        assert all(actual(*inputs)==value for inputs,value in expected.items())
        outputs.append(name)
    return outputs


def compare_versions(root, binaries, solver, exhaustive, expected, repeats, *, require_unique_result):
    root.mkdir()
    tracker = solver_tracker(root)
    trials, launches = [[], []], []
    expected_receipt = None
    for index in range(repeats):
        for arm in (index % 2, 1 - index % 2):
            trial = attempt(binaries[arm], root / f"trial-{index}-{arm}", exhaustive, expected, exercise=False,
                            require_unique_result=require_unique_result)
            receipt = {key:value for key, value in trial.items() if key != "seconds"}
            expected_receipt = expected_receipt or receipt
            assert receipt == expected_receipt
            trials[arm].append(trial["seconds"])
    for arm, binary in enumerate(binaries):
        log = root / f"solver-{arm}.log"
        with patch.dict(os.environ, dict(MIZUME_Z3=str(tracker), MIZUME_SOLVER_BINARY=solver,
                                        MIZUME_SOLVER_LOG=str(log))):
            trial = attempt(binary, root / f"trace-{arm}", exhaustive, expected, exercise=False,
                            require_unique_result=require_unique_result)
        assert {key:value for key, value in trial.items() if key != "seconds"} == expected_receipt
        launches.append(len(log.read_text().splitlines()))
    return dict(binary_sha256=[sha256(binary.read_bytes()).hexdigest() for binary in binaries],
                seconds=trials, median_seconds=[median(rows) for rows in trials],
                solver_launches_for_apply_and_deliver=launches, **expected_receipt)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--before", type=Path, help="Compare synthesis time and solver launches with this binary.")
    parser.add_argument("--require-unique-result", action="store_true", help="Verify uniqueness over the permitted values.")
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("provide a positive number of repetitions")
    binary = args.binary.resolve()
    solver_path = os.environ.get("MIZUME_Z3") or which("z3")
    if not solver_path:
        parser.error("provide Z3 in PATH or MIZUME_Z3")
    solver_path = str(Path(solver_path).resolve())
    solver = check_output([solver_path, "-version"],
                          text=True, timeout=10).strip()
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        decoder, version = reference(root)
        exhaustive = full_domain(root)
        expected = {inputs:decode_predictor(decoder,*inputs) for inputs in product(VALUES, repeat=3)}
        runs = 1 if args.before else args.repetitions
        rows = [attempt(binary, root / f"trial-{index}", exhaustive, expected, exercise=index==0,
                        require_unique_result=args.require_unique_result)
                for index in range(runs)]
        bad = root / "impossible"
        bad.mkdir()
        graph = bad / "program.spg.json"
        request, _, _ = seed(binary, graph, max_value=0, require_unique_result=args.require_unique_result)
        snapshot = graph.read_bytes()
        response, error = call(binary, graph, "apply", request)
        assert response["isError"] and error["diagnostics"][0]["code"] == "integer_holes_incompatible", error
        assert graph.read_bytes() == snapshot
        controls = source_tests(root, exhaustive, expected)
        if args.before:
            comparison = compare_versions(root / "comparison", [args.before.resolve(), binary],
                                          solver_path, exhaustive, expected, args.repetitions,
                                          require_unique_result=args.require_unique_result)
    extra = {"comparison": comparison} if args.before else {}
    print(json.dumps(dict(host=platform.platform(), libpng=version, solver=solver,
                          mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                          png_checks=len(expected), exhaustive_inputs=256**3,
                          trials=rows, seconds_median=median(row["seconds"] for row in rows),
                          incompatible_preserved=True, source_controls=controls, **extra), indent=2))


if __name__ == "__main__":
    main()
