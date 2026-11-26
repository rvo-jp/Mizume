"""Ask for a specific PNG tie decision and publish it in one transaction."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.compatibility.png_paeth_selection import VALUES, c_export, decode_predictor, reference, set_up
from benchmarks.qoi.qoi_record_proof import checked


def add_example(target, numbers, expected):
    return dict(op="insert", node=dict(kind="requirement", targets=[target], retained=True,
                        statement="Apply PNG priority when candidates disagree",
                        inputs=numbers, expected_result=expected))


def request(revision, edits):
    return dict(revision=revision, edits=edits, artifact="dylib", output=library_name("paeth"), receipt="summary")


def payload_bytes(*requests):
    return sum(len(json.dumps(row, separators=(",", ":")).encode()) for row in requests)


def run_case(binary, root, oracle):
    graph = root/"paeth.spg.json"
    correct, wrong, library, target, *_ = set_up(binary, graph, oracle)
    initial = graph.read_bytes()
    solve = dict(op="complete_call", function=target, library=library)
    query = dict(revision=2, edits=[solve])

    start = monotonic()
    answer, failure = call(binary, graph, "apply", query)
    question_seconds = monotonic() - start
    [diagnostic] = failure["diagnostics"]
    ambiguity = diagnostic["call_synthesis"]
    if (not answer["isError"] or diagnostic["code"] != "ambiguous_synthesis"
            or set(ambiguity["passing"]) != {correct,wrong} or graph.read_bytes() != initial):
        raise ValueError(failure)
    observation = ambiguity["computed_example"]
    numbers = observation["inputs"]
    grayscale = [value & 255 for value in numbers]
    outputs = {row["function"]: row["actual"] for row in observation["returns"]}
    expected = decode_predictor(oracle,*grayscale)
    if set(outputs) != {correct,wrong} or outputs[correct] != expected or outputs[wrong] == expected:
        raise ValueError(observation)

    # No implementation can produce this out-of-range choice. A failed
    # submission must save neither the proposed criterion nor an artifact.
    rejected = request(2,[add_example(target,numbers,expected+256),solve])
    answer, failure = call(binary,graph,"deliver",rejected)
    if (not answer["isError"] or failure["diagnostics"][0]["code"] != "no_satisfying_call"
            or graph.read_bytes() != initial or (root/library_name("paeth")).exists()):
        raise ValueError(failure)

    accepted = request(2,[add_example(target,numbers,expected),solve])
    start = monotonic()
    published = checked(binary,graph,"deliver",accepted)
    publish_seconds = monotonic()-start
    [insertion] = published["inserted"]
    retained = json.loads(graph.read_bytes())["nodes"][str(insertion["id"])]
    if (published["artifact"]["status"] != "published" or insertion["edit"] != 0
            or published["completed_call"]["callee"] != correct or not retained["retained"]
            or retained["expected_result"] != expected or retained["inputs"] != numbers):
        raise ValueError(published)
    program = c_export(root/library_name("paeth"))
    cases = list(product(VALUES,repeat=3))
    if any(program(*case) != decode_predictor(oracle,*case) for case in cases):
        raise ValueError("published program disagreed with libpng")

    # Compare the same eventual human answer with separate staging and
    # completion calls, as required before the atomic operation was available.
    manual = root/"manual"
    manual.mkdir()
    other_graph = manual/graph.name
    other_graph.write_bytes(initial)
    with patch.dict(os.environ,{"MIZUME_Z3":str(manual/"unavailable")}):
        reply, unresolved = call(binary,other_graph,"apply",query)
    [unresolved_diagnostic] = unresolved["diagnostics"]
    if (not reply["isError"] or unresolved_diagnostic["code"] != "ambiguous_synthesis"
            or "computed_example" in unresolved_diagnostic["call_synthesis"]):
        raise ValueError(unresolved)
    stage = dict(revision=2,edits=[add_example(target,numbers,expected)])
    finish = request(3,[solve])
    checked(binary,other_graph,"apply",stage)
    comparator = checked(binary,other_graph,"deliver",finish)
    if comparator["completed_call"]["callee"] != correct or comparator["artifact"]["status"] != "published":
        raise ValueError(comparator)
    return dict(raw_input=numbers,libpng_input=grayscale,accepted=expected,rejected=outputs[wrong],
                independent_observations=len(cases),question_seconds=round(question_seconds,6),
                publish_seconds=round(publish_seconds,6),calls_after_answer=1,
                separate_calls_after_answer=2,tool_argument_bytes=payload_bytes(query,accepted),
                separate_argument_bytes=payload_bytes(query,stage,finish))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    parser.add_argument("--repetitions",type=int,default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-png-decision-") as directory:
        root = Path(directory).resolve()
        oracle,version = reference(root)
        trials = []
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            for i in range(args.repetitions):
                run = root/str(i)
                run.mkdir()
                trials.append(run_case(binary,run,oracle))
    report = dict(libpng=version,mizume_sha256=sha256(binary.read_bytes()).hexdigest(),trials=trials,
                  median_seconds={key:round(median(row[key] for row in trials),6)
                                  for key in ("question_seconds","publish_seconds")})
    print(json.dumps(report,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
