"""Fill a new Paeth predictor's tie decisions from the approved PNG contract."""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import check_output, run
import os
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.png_paeth_recovery_controls import CPP, RUST, full_domain
from benchmarks.compatibility.png_paeth_selection import (
    VALUES, approved_program, binding, c_export, choice, decode_predictor, less, ranges, reference,
)
from benchmarks.migration.api_migration import GraphEdits
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


def seed(binary, graph, *, max_value):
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
    return request, holes, normalize


def attempt(binary, root, exhaustive, expected, *, exercise):
    root.mkdir()
    graph = root / "program.spg.json"
    request, holes, wrong_predicate = seed(binary, graph, max_value=1)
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
    actual = c_export(root / output)
    assert all(actual(*inputs) == value for inputs, value in expected.items())
    assert exhaustive(actual) == 0
    result = dict(seconds=seconds, assignments=receipt["assignments"], counterexamples=receipt["counterexamples"],
                  native_artifact_sha256=sha256((root/output).read_bytes()).hexdigest(), proved=True)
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


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("provide a positive number of repetitions")
    binary = args.binary.resolve()
    solver = check_output([os.environ.get("MIZUME_Z3", "z3"), "-version"],
                          text=True, timeout=10).strip()
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        decoder, version = reference(root)
        exhaustive = full_domain(root)
        expected = {inputs:decode_predictor(decoder,*inputs) for inputs in product(VALUES, repeat=3)}
        rows = [attempt(binary, root / f"trial-{index}", exhaustive, expected, exercise=index==0)
                for index in range(args.repetitions)]
        bad = root / "impossible"
        bad.mkdir()
        graph = bad / "program.spg.json"
        request, _, _ = seed(binary, graph, max_value=0)
        snapshot = graph.read_bytes()
        response, error = call(binary, graph, "apply", request)
        assert response["isError"] and error["diagnostics"][0]["code"] == "integer_holes_incompatible", error
        assert graph.read_bytes() == snapshot
        controls = source_tests(root, exhaustive, expected)
    print(json.dumps(dict(host=platform.platform(), libpng=version, solver=solver,
                          mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                          png_checks=len(expected), exhaustive_inputs=256**3,
                          trials=rows, seconds_median=median(row["seconds"] for row in rows),
                          incompatible_preserved=True, source_controls=controls), indent=2))


if __name__ == "__main__":
    main()
