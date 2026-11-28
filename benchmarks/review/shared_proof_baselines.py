"""Compare catalog verify when two independent proofs share an approved Git snapshot."""
from argparse import ArgumentParser
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
from shlex import quote
from shutil import which
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.migration.migration_transport import host_call
from benchmarks.support import GraphEdits, call, commit, git


def fixture(binary, root, count):
    graph = root / "contracts.spg.json"
    edits = GraphEdits()
    value = edits.integer(3)
    function = edits.function("value", [], value)
    observable, = edits.parameters(["observed"])
    condition = edits.binary("equal", edits.read(observable), edits.integer(3))
    predicate = edits.node("function", name="returns_three", params=[observable],
                           body=edits.node("block", statements=[]), returns="bool", result=condition)
    edits.node("module", name="api", functions=[function, predicate], exports=[function, predicate])
    for index in range(count):
        unrelated_literal = edits.integer(index)
        edits.function(f"unrelated_{index}", [], unrelated_literal)
    edits.commit(binary, graph)
    git(root, "init", "--quiet")
    older = commit(root, "Approve the published result and predicate")
    response, result = call(binary, graph, "apply", {"revision": 1, "edits": [
        {"op": "replace", "id": unrelated_literal, "node": {"kind": "i32", "value": -1}}
    ]})
    if response["isError"]:
        raise ValueError(result)
    newer = commit(root, "Revise unrelated behavior")
    return graph, function, predicate, older, newer


def run(condition, binaries, repetitions, count, root, log):
    graph, function, predicate, older, newer = fixture(binaries[0], root, count)
    chosen = older if condition == "same" else newer
    edits = [
        dict(op="insert", node=dict(kind="requirement", statement="Retain published result",
                                   retained=True, targets=[function], preserve_result_from=older)),
        dict(op="insert", node=dict(kind="requirement", statement="Result is three",
                                   retained=True, targets=[function],
                                   postcondition=dict(commit=chosen, predicate=predicate))),
    ]
    reply, applied = call(binaries[0], graph, "apply", dict(revision=2, edits=edits))
    if reply["isError"]:
        raise ValueError(applied)
    eq, post = [item["id"] for item in applied["inserted"]]
    before = graph.read_bytes()
    readings = [[], []]
    for repetition in range(repetitions):
        observed = [None, None]
        for arm in (repetition % 2, 1 - repetition % 2):
            log.write_text("")
            try:
                result, metrics = host_call(binaries[arm], graph, "shell", "verify", {"strict": True})
            except ValueError as error:
                _, failed = call(binaries[arm], graph, "verify", {"strict": True})
                raise ValueError((failed, log.read_text())) from error
            blobs = log.read_text().splitlines()
            if (result["verified_result_equivalence"] != [eq]
                    or result["verified_postconditions"] != [post]
                    or graph.read_bytes() != before
                    or len(blobs) != (1 if condition == "same" and arm else 2)
                    or len(set(blobs)) != (1 if condition == "same" else 2)):
                raise ValueError((condition, arm, result, blobs))
            observed[arm] = result
            readings[arm].append(dict(git_blob_reads=len(blobs), **metrics))
        if observed[0] != observed[1]:
            raise ValueError((condition, observed))
    return dict(condition=condition, functions=count+2, nodes=len(json.loads(before)["nodes"]),
                snapshot_bytes=len(before), measurements=readings,
                median_ns=[median(m["wall_ns"] for m in arm) for arm in readings],
                max_rss_median_bytes=[median(m["max_rss_bytes"] for m in arm) for arm in readings])


@contextmanager
def git_blob_log(root):
    git_path = which("git")
    if git_path is None:
        raise ValueError("Git is required")
    log = root / "blob-reads.log"
    wrapper = root / "git"
    wrapper.write_text('#!/bin/sh\n'
                       'if [ "${3-}" = cat-file ] && [ "${4-}" = blob ]; then\n'
                       '    printf "%s\\n" "$5" >> "$MIZUME_PROOF_GRAPH_LOG"\n'
                       'fi\n'
                       f'exec {quote(git_path)} "$@"\n')
    wrapper.chmod(0o700)
    with patch.dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                    MIZUME_PROOF_GRAPH_LOG=str(log)):
        yield log


def measure(binaries, count, repetitions):
    rows = []
    with TemporaryDirectory(prefix="mizume-two-proofs-") as directory:
        root = Path(directory).resolve()
        with git_blob_log(root) as log:
            for condition in ("same", "different"):
                folder = root / condition
                folder.mkdir()
                rows.append(run(condition, binaries, repetitions, count, folder, log))
    return dict(host=f"{system()} {machine()}", repetitions=repetitions,
                binaries=[sha256(b.read_bytes()).hexdigest() for b in binaries], cases=rows)



if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--functions", default=20000, type=int)
    parser.add_argument("--repetitions", default=7, type=int)
    args = parser.parse_args()
    if args.functions < 1 or args.repetitions < 1:
        parser.error("functions and repetitions must be positive")
    print(json.dumps(measure([args.baseline.resolve(), args.candidate.resolve()],
                             args.functions, args.repetitions), indent=2))
