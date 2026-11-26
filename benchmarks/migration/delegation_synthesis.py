"""Build and grade two XXH32 public wrappers from retained forwarding contracts."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.migration.api_migration import ROOT
from benchmarks.agents.compare import run
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_examples import check, oracle_examples


def apply(binary, graph, revision, edits, verify=False):
    reply, receipt = call(binary, graph, "apply", dict(revision=revision, edits=edits, verify=verify))
    if reply["isError"]:
        raise ValueError(receipt)
    return receipt


def experiment(binary, directory):
    graph, _ = workload(directory / "project", binary, 480)
    original = json.loads(graph.read_bytes())
    nodes = original["nodes"]
    exports = {node["symbol"]: node["function"] for node in nodes.values()
               if node["kind"] == "c_export"}
    delegate = exports["XXH32"]
    edits = []
    expected = {}
    removed = set()
    wrappers = {"XXH32_unseeded": 0, "XXH32_record": 1}
    for index, (symbol, default) in enumerate(wrappers.items()):
        wrapper = exports[symbol]
        result = nodes[str(wrapper)]["result"]
        expression = nodes[str(result)]
        if expression["function"] != delegate or nodes[str(expression["args"][-1])]["value"] != default:
            raise ValueError("the archived wrapper no longer matches the registered contract")
        edits.append(dict(op="replace", id=result, node=dict(kind="hole", ty="i32")))
        for argument in expression["args"]:
            edits.append(dict(op="remove", id=argument))
            removed.add(str(argument))
        edits.append(dict(op="insert", node=dict(kind="requirement", statement=f"{symbol} uses seed {default}",
                                               targets=[wrapper], retained=True,
                                               delegation=dict(function=delegate, default=default))))
        requirement = original["next_id"] + index
        expected[requirement] = dict(requirement=requirement, wrapper=wrapper, hole=result)
    pending = apply(binary, graph, original["revision"], edits)
    code, response, error, _ = run([binary, "session", graph], graph.parent, 20, '{"op":"check"}\n')
    if code or json.loads(response)["result"]["pending_delegations"] != list(expected.values()):
        raise ValueError((response, error))
    request = json.dumps(dict(op="compile", artifact="dylib", output=str(directory / "pending.dylib"))) + "\n"
    code, response, error, _ = run([binary, "session", graph], graph.parent, 20, request)
    if code or not any(d["code"] == "unfilled_hole" for d in json.loads(response)["diagnostics"]):
        raise ValueError((response, error))

    start = monotonic()
    receipt = apply(binary, graph, pending["revision"],
                    [dict(op="implement_delegation", requirement=req) for req in expected], verify=True)
    duration = monotonic() - start
    if receipt["refactorings"] != [dict(edit=i, requirement=req, implemented_wrappers=1)
                                  for i, req in enumerate(expected)] or len(receipt["verified_requirements"]) != 492:
        raise ValueError("the verified edit did not synthesize both wrappers and pass every stored example")
    current = json.loads(graph.read_bytes())
    changed = {str(item["hole"]) for item in expected.values()}
    stable = set(nodes) - changed - removed
    if (any(nodes[id] != current["nodes"].get(id) for id in stable)
            or current["byte_fixtures"] != original["byte_fixtures"]):
        raise ValueError("synthesis altered nodes or fixtures outside the two placeholders")
    image = build_library("mizume", graph.parent, directory / "native", binary)
    rows = check(image, oracle_examples(reference_data()[0], fixture_bytes, wrappers))
    if not all(row["passed"] for row in rows):
        raise ValueError("a native public entry differs from its pinned upstream values")
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), pending=list(expected.values()),
                pending_compile="unfilled_hole", synthesized=receipt["refactorings"],
                native_examples=len(receipt["verified_requirements"]), seconds=duration,
                external_cases=dict(Counter(row["symbol"] for row in rows)), unchanged_nodes=len(stable))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory() as project:
        print(json.dumps(experiment(args.binary.resolve(), Path(project)), indent=2))


if __name__ == "__main__":
    main()
