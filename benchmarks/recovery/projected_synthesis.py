"""Measure contract-guided synthesis and publication with independently graded outputs."""
from argparse import ArgumentParser
from ctypes import CDLL
from itertools import product
import json
import os
from pathlib import Path
from random import Random
from subprocess import check_output
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.png.png_paeth_holes import seed
from benchmarks.compatibility.png.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png.png_paeth_selection import VALUES, c_export, decode_predictor, reference
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, prepare_upstream_index
from benchmarks.migration.retained_preflight import digest
from benchmarks.native.native_format import library_name
from benchmarks.native.native_process import solver_tracker
from benchmarks.support import GraphEdits, call, commit, git


def low_bits(edit, binding, bits):
    high = edit.binary("logical_shift_right", edit.read(binding), edit.integer(bits))
    restored = edit.binary("rotate_left", high, edit.integer(bits))
    return edit.binary("subtract", edit.read(binding), restored)


def color_index(edit, channels, normalize, coefficients):
    ready = [edit.node("call", function=normalize, args=[edit.read(channel)]) for channel in channels]
    terms = [edit.binary("multiply", channel, coefficient)
             for channel, coefficient in zip(ready, coefficients, strict=True)]
    weighted = edit.binary("add", edit.binary("add", *terms[:2]), edit.binary("add", *terms[2:]))
    state = edit.node("let", name="weighted", ty="i32", value=weighted)
    return edit.node("block", statements=[state]), low_bits(edit, state, 6)


def qoi_fixture(binary, graph, upstream):
    e = GraphEdits()
    raw, = e.parameters(["raw"])
    normalize = e.function("normalize_component", [raw], low_bits(e, raw, 8))
    channels = ["red", "green", "blue", "alpha"]
    params = e.parameters([*channels, "answer"])
    body, result = color_index(e, params[:4], normalize, [e.integer(value) for value in (3, 5, 7, 11)])
    predicate = e.node("function", name="spec_qoi_index", params=params, returns="bool", body=body,
                       result=e.binary("equal", result, e.read(params[-1])))
    e.node("module", name="oracle", functions=[predicate, normalize], exports=[predicate, normalize])
    e.commit(binary, graph)
    git(graph.parent, "init", "--quiet")
    approved = commit(graph.parent, "Approve the QOI index calculation")
    e = GraphEdits(1, e.next_id)
    params = e.parameters(channels)
    holes = [e.node("hole", ty="i32") for _ in params]
    body, result = color_index(e, params, normalize, holes)
    function = e.node("function", name="index", params=params, returns="i32", body=body, result=result)
    e.node("module", name="color_index", functions=[function], exports=[function])
    exported = e.node("c_export", function=function, symbol="color_index", arity=4)
    origin = (0, 0, 0, 0)
    e.node("requirement", statement="Keep the black transparent index", targets=[exported],
           retained=True, inputs=list(origin), expected_result=upstream(*origin))
    e.commit(binary, graph)
    return dict(revision=2, edits=[dict(op="complete_integer_holes", function=function, holes=holes,
                reference_commit=approved, predicate=predicate, min=0, max=15, require_unique_result=True)])


def paeth_fixture(binary, graph, _upstream):
    request, _, _ = seed(binary, graph, max_value=1, require_unique_result=True)
    return request


def trial(binary, root, fixture, symbol, grader, upstream, solver, tracker, unrelated=0):
    root.mkdir()
    graph = root / "program.spg.json"
    request = fixture(binary, graph, upstream)
    if unrelated:
        state = json.loads(graph.read_bytes())
        edits = GraphEdits(state["revision"], state["next_id"])
        for index in range(unrelated):
            edits.function(f"unrelated_{index}", [], edits.integer(index))
        edits.commit(binary, graph)
        request["revision"] = state["revision"] + 1
    saved = graph.read_bytes()
    node_count = len(json.loads(saved)["nodes"])
    output = root / library_name(symbol)
    log = root / "solver.log"
    with patch.dict(os.environ, MIZUME_Z3=str(tracker), MIZUME_SOLVER_BINARY=str(solver),
                    MIZUME_SOLVER_LOG=str(log)):
        started = monotonic()
        response, report = call(binary, graph, "apply", request)
        seconds = monotonic() - started
        launches = len(log.read_text().splitlines()) if log.exists() else 0
        measurement = dict(apply_seconds=seconds, apply_solver_launches=launches,
                           graph_bytes=len(saved), node_count=node_count)
        if response["isError"]:
            diagnostics = report["diagnostics"]
            assert [d["code"] for d in diagnostics] == ["integer_holes_unresolved"], report
            assert graph.read_bytes() == saved and not output.exists()
            return dict(status="unresolved", diagnostics=diagnostics, **measurement)
        receipt = report["completed_integer_holes"]
        assert receipt["unique_result"], report
        assert report["verified_postconditions"] == [receipt["requirement"]], report
        started = monotonic()
        response, release = call(binary, graph, "deliver",
                                 dict(revision=report["revision"], edits=[], artifact="dylib", output=output.name))
        measurement["delivery_seconds"] = monotonic() - started
        measurement["delivery_solver_launches"] = len(log.read_text().splitlines()) - launches
        if response["isError"]:
            assert [d["code"] for d in release["diagnostics"]] == ["postcondition_unresolved"], release
            assert not output.exists()
            return dict(status="unresolved_publication", diagnostics=release["diagnostics"], **measurement)
    assert release["artifact"]["status"] == "published" and release["artifact"]["sha256"] == digest(output)
    return dict(status="published", assignments=receipt["assignments"], counterexamples=receipt["counterexamples"],
                native_sha256=digest(output), graph_sha256=digest(graph), independent_checks=grader(output), **measurement)


def measure(binaries, upstream, solver, repeats, unrelated):
    with TemporaryDirectory(prefix="mizume-projected-synthesis-") as directory:
        root = Path(directory).resolve()
        tracker = solver_tracker(root)
        paeth, libpng_version = reference(root)
        exhaustive = full_domain(root)
        paeth_cases = {values: decode_predictor(paeth, *values) for values in product(VALUES, repeat=3)}
        qoi_work = root / "qoi"
        qoi_work.mkdir()
        qoi, header_sha256 = prepare_upstream_index(upstream, qoi_work)
        rng = Random(22)
        cases = list(product([0, 1, 63, 64, 127, 128, 255, 256, -1, -256], repeat=4))
        cases += [tuple(rng.getrandbits(32) for _ in range(4)) for _ in range(8192)]

        def grade_paeth(output):
            native = c_export(output)
            assert exhaustive(native) == 0 and all(native(*values) == value for values, value in paeth_cases.items())
            return {"libpng": len(paeth_cases), "exhaustive_byte_inputs": 256**3}

        def grade_qoi(output):
            native = native_function(CDLL(str(output)), "color_index")
            assert all(native(*values) == qoi(*values) for values in cases)
            return {"qoi": len(cases)}

        trials = []
        with patch.dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00+00:00",
                        GIT_COMMITTER_DATE="2026-01-01T00:00:00+00:00"):
            for index in range(repeats):
                for offset in range(len(binaries)):
                    arm = (index + offset) % len(binaries)
                    for name, fixture, grader in (
                        ("paeth", paeth_fixture, grade_paeth), ("color_index", qoi_fixture, grade_qoi),
                    ):
                        result = trial(binaries[arm], root / f"{index}-{arm}-{name}", fixture, name,
                                       grader, qoi, solver, tracker, unrelated)
                        trials.append(dict(repetition=index, arm=arm, case=name, **result))
    return dict(solver=check_output([solver, "-version"], text=True).strip(), libpng=libpng_version,
                qoi=QOI_COMMIT, header_sha256=header_sha256, binary_sha256=[digest(binary) for binary in binaries],
                trials=trials)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs="+", type=Path)
    parser.add_argument("--qoi", type=Path, required=True)
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--unrelated", type=int, default=0)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    if args.unrelated < 0:
        parser.error("--unrelated must be nonnegative")
    print(json.dumps(measure([p.resolve() for p in args.binaries], args.qoi.resolve(),
                             args.z3.resolve(), args.repetitions, args.unrelated), indent=2))


if __name__ == "__main__":
    main()
