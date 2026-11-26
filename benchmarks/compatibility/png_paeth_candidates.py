"""Choose the PNG predictor from four valid-on-samples implementations."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.png_paeth_decision import add_example, request
from benchmarks.compatibility.png_paeth_selection import (
    SAVED, VALUES, approved_program, c_export, decode_predictor, implementation, reference,
)
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.literal_repair_replay import call


CONTROL = """
#include <stdlib.h>

int candidate(int left, int above, int diagonal, int mask) {
    int gradient = left + above - diagonal;
    int a = abs(gradient - left), b = abs(gradient - above), c = abs(gradient - diagonal);
    int result = diagonal;
    if (b < c || (b == c && !(mask & 1))) result = above;
    if (a <= b && (a < c || (a == c && !(mask & 2)))) result = left;
    return result;
}

int max_outcomes(void) {
    int result = 0;
    for (int left = 0; left < 256; ++left) {
        for (int above = 0; above < 256; ++above) {
            for (int diagonal = 0; diagonal < 256; ++diagonal) {
                int choices[4];
                int distinct = 0;
                for (int mask = 0; mask < 4; ++mask) {
                    int current = candidate(left, above, diagonal, mask);
                    int seen = 0;
                    for (int prior = 0; prior < mask; ++prior) seen |= choices[prior] == current;
                    choices[mask] = current;
                    distinct += !seen;
                }
                if (distinct > result) result = distinct;
            }
        }
    }
    return result;
}
"""


def control(root):
    source = root / "control.c"
    library = root / library_name("control")
    source.write_text(CONTROL)
    run(["clang", "-std=c17", "-O2", *SHARED_COMPILER_OPTIONS, source, "-o", library],
        check=True, capture_output=True, timeout=30)
    loaded = ctypes.CDLL(str(library))
    loaded.candidate.argtypes = [ctypes.c_int] * 4
    loaded.candidate.restype = ctypes.c_int
    loaded.max_outcomes.restype = ctypes.c_int
    return loaded.candidate, loaded.max_outcomes


def candidates(binary, graph, external, independent):
    normalize, absolute, _, _ = approved_program(binary, graph)
    initial = json.loads(graph.read_bytes())
    e = GraphEdits(initial["revision"], initial["next_id"])
    implementations = [implementation(e, f"tie_policy_{mask}", normalize, absolute,
                                      bool(mask & 1), strict_left=bool(mask & 2)) for mask in range(4)]
    library = e.node("module", name="predictions", functions=implementations, exports=implementations)
    arguments = e.parameters(("left", "above", "upper_left"))
    target = e.function("paeth", arguments, e.node("hole", ty="i32"))
    e.node("module", name="api", functions=[target], exports=[target])
    boundary = e.node("c_export", symbol="paeth", function=target, arity=3)
    for inputs in SAVED:
        expected = decode_predictor(external, *inputs)
        if any(independent(*inputs, mask) != expected for mask in range(4)):
            raise ValueError("the original fixtures must leave all four candidates open")
        for function in (target, boundary):
            e.node("requirement", statement="Keep the prior grayscale fixture", targets=[function],
                   retained=True, inputs=list(inputs), expected_result=expected)
    e.commit(binary, graph)
    return dict(op="complete_call", function=target, library=library), implementations, initial["revision"] + 1


def ambiguous(binary, graph, arguments):
    before = graph.read_bytes()
    envelope, report = call(binary, graph, "apply", arguments)
    [diagnostic] = report["diagnostics"]
    if not envelope["isError"] or diagnostic["code"] != "ambiguous_synthesis" or graph.read_bytes() != before:
        raise ValueError(("an unresolved choice must not be committed", report))
    return diagnostic["call_synthesis"]


def evaluate(binary, prior, root):
    oracle, version = reference(root)
    independent, max_outcomes = control(root)
    start = monotonic()
    maximum = max_outcomes()
    enumeration_seconds = monotonic() - start
    if maximum != 2:
        raise ValueError("the four policies must yield at most two distinguishable values per input")

    graph = root / "paeth.spg.json"
    solve, implementations, revision = candidates(binary, graph, oracle, independent)
    if prior:
        baseline = ambiguous(prior, graph, dict(revision=revision, edits=[solve]))
        if baseline["passing"] != implementations or "computed_example" in baseline:
            raise ValueError(("unexpected baseline", baseline))
    retained = []
    active = implementations
    decisions = []
    for expected_size in (2, 1):
        start = monotonic()
        evidence = ambiguous(binary, graph, dict(revision=revision, edits=[*retained, solve]))
        query_seconds = monotonic() - start
        witness = evidence["computed_example"]
        raw = witness["inputs"]
        inputs = [value & 255 for value in raw]
        observed = {item["function"]: item["actual"] for item in witness["returns"]}
        if evidence["passing"] != active or set(observed) != set(active):
            raise ValueError((active, evidence))
        if observed != {identifier: independent(*inputs, implementations.index(identifier)) for identifier in active}:
            raise ValueError(("the native candidate results disagree with the C controls", witness))
        expected = decode_predictor(oracle, *inputs)
        active = [identifier for identifier in active if observed[identifier] == expected]
        if len(active) != expected_size:
            raise ValueError(("the question did not divide the candidate set", expected, evidence))
        group = max(list(observed.values()).count(result) for result in observed.values())
        if group != expected_size or (len(observed) > 2 and witness.get("max_remaining") != group):
            raise ValueError(("unexpected maximum remaining", group, witness))
        decisions.append(dict(native_input=raw, libpng_input=inputs, observation=expected,
                              candidate_results=observed, largest_group=group,
                              query_seconds=round(query_seconds,6)))
        retained.append(add_example(solve["function"], raw, expected))

    result = checked(binary, graph, "deliver", request(revision, [*retained, solve]))
    if (result["artifact"]["status"] != "published"
            or result["completed_call"]["callee"] != implementations[0]
            or len(result["inserted"]) != 2):
        raise ValueError(("unexpected published result", result))
    native = c_export(root / library_name("paeth"))
    cases = list(product(VALUES, repeat=3))
    if any(native(*case) != decode_predictor(oracle, *case) for case in cases):
        raise ValueError("the published C API disagreed with the libpng fixtures")
    return dict(libpng=version, fixed_initial_cases=len(SAVED), initial_candidates=implementations,
                processor_sha256=sha256(binary.read_bytes()).hexdigest(),
                prior_processor_sha256=sha256(prior.read_bytes()).hexdigest() if prior else None,
                decisions=decisions, chosen_candidate=active[0], native_observations=len(cases),
                c_control=dict(exhaustive_inputs=256**3, maximum_outcomes=maximum,
                               seconds=round(enumeration_seconds,6)))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--before", type=Path)
    parser.add_argument("--z3", type=Path, required=True)
    args = parser.parse_args()
    with (TemporaryDirectory(prefix="mizume-png-candidates-") as temporary,
          patch.dict(os.environ, {"MIZUME_Z3":str(args.z3.resolve())})):
        report = evaluate(args.binary.resolve(), args.before.resolve() if args.before else None,
                          Path(temporary).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
