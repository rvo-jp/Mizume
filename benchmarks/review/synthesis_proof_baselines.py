"""Compare stored proof lookup during call synthesis across an approved snapshot."""
from argparse import ArgumentParser
from ctypes import CDLL, c_int32
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.migration.migration_transport import host_call
from benchmarks.review.shared_proof_baselines import git_blob_log
from benchmarks.support import GraphEdits, call, commit, git


def fixture(binary, root, count, alternatives):
    graph = root / "dispatch.spg.json"
    edits = GraphEdits()
    result = edits.integer(3)
    function = edits.function("selected", [], result)
    edits.node("c_export", symbol="mizume_selected_result", function=function,
               signature={"params": [], "returns": "i32"})
    observable, = edits.parameters(["observed"])
    expected = edits.binary("equal", edits.read(observable), edits.integer(3))
    predicate = edits.node("function", name="require_three", params=[observable],
                           body=edits.node("block", statements=[]), returns="bool", result=expected)
    edits.node("module", name="public_api", functions=[function, predicate], exports=[function, predicate])
    constants = [3] if alternatives == 1 else [*range(8)]
    implementations = [edits.function(f"implementation_{value}", [], edits.integer(value))
                       for value in constants]
    library = edits.node("module", name="implementations", functions=implementations, exports=implementations)
    for index in range(count):
        edits.function(f"unrelated_{index}", [], edits.integer(index))
    edits.commit(binary, graph)
    git(root, "init", "--quiet")
    approved = commit(root, "Approve results and their postcondition")
    reply, prepared = call(binary, graph, "apply", dict(revision=1, edits=[
        dict(op="replace", id=result, node=dict(kind="hole", ty="i32")),
        dict(op="insert", node=dict(kind="requirement", statement="Keep approved behavior",
             retained=True, targets=[function], preserve_result_from=approved)),
        dict(op="insert", node=dict(kind="requirement", statement="Select the third entry",
             retained=True, targets=[function], postcondition=dict(commit=approved, predicate=predicate))),
    ]))
    if reply["isError"]:
        raise ValueError(prepared)
    return graph, dict(revision=2, edits=[dict(op="complete_call", function=function, library=library)]), {
        "selected": implementations[constants.index(3)], "hole": result, "function": function,
        "proofs": [node["id"] for node in prepared["inserted"]],
    }


def verify(binary, graph, native):
    reply, result = call(binary, graph, "build", dict(artifact="dylib", output=native.name))
    if reply["isError"] or not native.exists():
        raise ValueError(result)
    function = CDLL(str(native)).mizume_selected_result
    function.restype = c_int32
    function.argtypes = ()
    if function() != 3:
        raise ValueError("native caller returned the wrong implementation result")


def measure_case(binaries, trials, count, alternatives, root, log, library_suffix):
    graph, request, ids = fixture(binaries[0], root, count, alternatives)
    before = graph.read_bytes()
    observations = [[], []]
    identical = None
    for trial in range(trials):
        for arm in (trial % 2, 1 - (trial % 2)):
            graph.write_bytes(before)
            log.write_text("")
            result, timing = host_call(binaries[arm], graph, "shell", "apply", request)
            blobs = log.read_text().splitlines()
            finished = result["completed_call"]
            expected = dict(function=ids["function"], hole=ids["hole"], callee=ids["selected"],
                            native_trials=0, equivalence_trials=alternatives,
                            eliminated_by_equivalence=alternatives - 1,
                            postcondition_trials=1, eliminated_by_postcondition=0)
            after = graph.read_bytes()
            state = json.loads(after)
            if (finished != expected or result["verified_result_equivalence"] != ids["proofs"][:1]
                    or result["verified_postconditions"] != ids["proofs"][1:] or len(set(blobs)) != 1
                    or state["nodes"][str(ids["hole"])]["function"] != ids["selected"]):
                raise ValueError((result, blobs))
            key = result, sha256(after).hexdigest()
            if identical is None:
                identical = key
            if key != identical:
                raise ValueError((key, identical))
            observations[arm].append(dict(git_blob_reads=len(blobs), **timing))
        if trial == 0:
            verify(binaries[0], graph, root / f"verified{library_suffix}")
    return dict(alternatives=alternatives, nodes=len(json.loads(before)["nodes"]),
                trials=observations, median_ns=[median(row["wall_ns"] for row in arm) for arm in observations],
                max_rss_median_bytes=[median(row["max_rss_bytes"] for row in arm) for arm in observations],
                snapshot_sha256=identical[1], receipt=identical[0]["completed_call"])


def measure(binaries, count, trials):
    sys = system()
    suffix = ".dylib" if sys == "Darwin" else ".so"
    with TemporaryDirectory(prefix="mizume-candidate-proofs-") as directory:
        root = Path(directory).resolve()
        with git_blob_log(root) as log:
            cases = []
            for alternatives in (1, 8):
                folder = root / str(alternatives)
                folder.mkdir()
                cases.append(measure_case(binaries, trials, count, alternatives, folder, log, suffix))
    return dict(host=f"{sys} {machine()}", binaries=[sha256(b.read_bytes()).hexdigest() for b in binaries],
                repetitions=trials, unrelated_functions=count, cases=cases)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--functions", default=20000, type=int)
    parser.add_argument("--repetitions", default=8, type=int)
    options = parser.parse_args()
    if options.functions < 0 or options.repetitions < 1:
        parser.error("provide a nonnegative function count and at least one repetition")
    report = measure([options.baseline.resolve(), options.candidate.resolve()], options.functions, options.repetitions)
    print(json.dumps(report, indent=2))
