"""Compare fresh verification with scoped reuse while changing one XXH32 public wrapper."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import tempfile

from compare import run
from literal_repair_replay import call
from migration_transport import rpc_requests, tool_body
from native_example_batch_trials import semantic_snapshot, workload
from xxhash_contracts import fixture_bytes, reference_data
from xxhash_examples import check

REPETITIONS = 5


def edit_plan(source, oracle):
    graph = semantic_snapshot(source)
    nodes = graph["nodes"]
    function, = [n["function"] for n in nodes.values() if n.get("symbol") == "XXH32_record"]
    body = nodes[str(nodes[str(function)]["result"])]
    arg = body["args"][1]
    if nodes[str(arg)] != {"kind":"i32","value":1}:
        raise ValueError("record wrapper no longer has the expected default")
    edits = [{"op":"replace","id":arg,"node":{"kind":"i32","value":0}}]
    changed = 0
    for key,node in nodes.items():
        if node.get("targets") != [function] or "expected_result" not in node:
            continue
        payload, = node["inputs"]
        expected, = [wanted for (n,offset,seed),wanted in oracle.items()
                     if seed == 0 and n == len(payload) and fixture_bytes(n,offset) == payload]
        revised = dict(node, statement="XXH32_record uses the same bytes and seed zero", expected_result=expected)
        id = int(key)
        edits.extend([dict(op="set_requirement_retained", id=id, retained=False),
                      dict(op="replace", id=id, node=revised)])
        changed += 1
    if changed != 3:
        raise ValueError("expected three updated examples of the record wrapper")
    return graph["revision"], edits, changed


def sessions(binary, graph, revision, edits, reuse):
    verify_args = {"reuse":True} if reuse else {}
    apply_args = dict(revision=revision, verify=True, edits=edits, **verify_args)
    calls = [("verify", {}), ("apply", apply_args), ("verify", verify_args)]
    code, out, err, elapsed = run([binary,"mcp",graph], graph.parent, 30, rpc_requests(calls).decode())
    if code != 0:
        raise ValueError(err[-800:])
    loaded = list(map(json.loads,out.splitlines()))
    if [event["id"] for event in loaded] != list(range(1,5)):
        raise ValueError("incomplete session")
    bodies = [tool_body(event["result"]) for event in loaded[1:]]
    counts = [body.pop("reused_function_checks",0) for body in bodies]
    if not all(checks["passed"] for body in (bodies[0], bodies[2]) for checks in body["function_checks"]):
        raise ValueError("an issued acceptance check failed")
    if len(bodies[1]["verified_requirements"]) != len(bodies[2]["function_checks"]):
        raise ValueError("edit and final report covered different requirements")
    return bodies, counts, elapsed


def external(binary, snapshot, oracle):
    reply, built = call(binary,snapshot,"build",{"artifact":"dylib","output":"checked.dylib"})
    if reply["isError"]:
        raise ValueError(built)
    evidence = []
    payloads = {}
    for (length,offset,seed),expected in oracle.items():
        key = (length,offset)
        if key not in payloads:
            payloads[key] = bytes(fixture_bytes(length,offset))
        pair = dict(bytes=payloads[key], seed=seed, expected=expected & 0xffffffff)
        evidence.append(dict(symbol="XXH32", **pair))
        if seed == 0:
            evidence.extend(dict(symbol=name, **pair) for name in ("XXH32_unseeded","XXH32_record"))
    rows = check(snapshot.parent/"checked.dylib",evidence)
    if not all(row["passed"] for row in rows):
        raise ValueError("a native calling-convention or behavior check failed")
    return dict(Counter(row["symbol"] for row in rows))


def experiment(binary, work):
    original,_ = workload(work/"start", binary, 480)
    oracle,_ = reference_data()
    revision, edits, changed = edit_plan(original, oracle)
    expected = None
    final_graph = None
    last = None
    yield dict(kind="config", repetitions=REPETITIONS, changed_requirements=changed, architecture=platform.machine(),
               binary_sha256=sha256(binary.read_bytes()).hexdigest(), graph_sha256=sha256(original.read_bytes()).hexdigest())
    for repetition in range(REPETITIONS):
        order = ("fresh","reuse") if repetition % 2 == 0 else ("reuse","fresh")
        for condition in order:
            folder = work/f"{condition}-{repetition+1}"
            folder.mkdir()
            snapshot = Path(shutil.copyfile(original,folder/original.name))
            bodies, counts, elapsed = sessions(binary,snapshot,revision,edits,condition=="reuse")
            checks = len(bodies[2]["function_checks"])
            if counts != ([0,checks-changed,checks] if condition=="reuse" else [0,0,0]):
                raise ValueError(("wrong reuse count",counts))
            if expected is None:
                expected = bodies
                final_graph = snapshot.read_bytes()
            if bodies != expected or snapshot.read_bytes() != final_graph:
                raise ValueError("reused evidence gave different observations or edits")
            last = snapshot
            yield dict(kind="session", condition=condition, repetition=repetition+1, checks=checks, reused=counts,
                       seconds=round(elapsed,6), snapshot_sha256=sha256(final_graph).hexdigest())
    yield dict(kind="external", checks=external(binary,last,oracle))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="coctra-incremental-verify-") as temp:
        for row in experiment(args.binary.resolve(),Path(temp).resolve()):
            print(json.dumps(row),flush=True)


if __name__ == "__main__":
    main()
