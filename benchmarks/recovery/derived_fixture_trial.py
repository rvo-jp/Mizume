"""Measure requests and responses when adding an XXH32 example with an existing byte fixture."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.agents.compare import run
from benchmarks.migration.migration_transport import rpc_request
from benchmarks.native.native_example_batch_trials import semantic_snapshot, workload
from benchmarks.xxhash.xxhash_contracts import reference_data


def exchange(binary, graph, name, arguments):
    request = rpc_request(name, arguments).decode()
    status, stdout, _, _ = run([binary, "mcp", graph], graph.parent, 40, request)
    init, reply = stdout.splitlines()
    result = json.loads(reply)["result"]
    if status != 0 or json.loads(init)["id"] != 1 or result["isError"]:
        raise ValueError((name, result))
    item, = result["content"]
    return json.loads(item["text"]), dict(tool=name, request_bytes=len(request.splitlines()[-1].encode())+1,
                                         response_bytes=len(reply.encode())+1)


def experiment(binary, work):
    source, _ = workload(work/"base", binary, 480)
    graph = semantic_snapshot(source)
    nodes = graph["nodes"]
    origin, = [int(key) for key, node in nodes.items()
               if node.get("statement") == "Upstream XXH32 1048576 0 0"]
    function, = [node["function"] for node in nodes.values() if node.get("symbol") == "XXH32_unseeded"]
    oracle, _ = reference_data()
    want = oracle[1048576, 0, 0]
    saved = []
    results = []
    for condition in ("inline", "reuse"):
        folder = work/condition
        folder.mkdir()
        target = folder/source.name
        shutil.copyfile(source, target)
        projected = condition == "reuse"
        response, read = exchange(binary, target, "nodes", {"ids":[origin], "file_sizes_only":projected})
        entry, = response["nodes"]
        known = entry["node"]["inputs"][0]
        common = dict(statement="Verify a 1 MiB XXH32_unseeded call against seed zero.",
                      expected_result=want, retained=True)
        if projected:
            if known != {"byte_count":1048576}:
                raise ValueError("expected fixture size without contents")
            edit = dict(op="derive_example", from_requirement=origin, function=function,
                        inputs=[{"from_input":0}], **common)
        else:
            if len(known) != 1048576:
                raise ValueError("expected the original byte array")
            node = dict(kind="requirement", targets=[function], inputs=[known], exit_code=None, **common)
            edit = dict(op="insert", node=node)
        receipt, write = exchange(binary, target, "apply", {"revision":response["revision"],
                                                           "verify":True,"edits":[edit]})
        id = receipt["inserted"][0]["id"]
        if id not in receipt["verified_requirements"] or len(receipt["verified_requirements"]) != 493:
            raise ValueError("the native verification did not confirm the additional example")
        saved.append(target.read_bytes())
        results.append(dict(condition=condition, exchanges=[read,write], verified=493,
                            snapshot_sha256=sha256(saved[-1]).hexdigest()))
    if saved[0] != saved[1]:
        raise ValueError("two editing workflows produced different snapshots")
    return dict(payload_bytes=1048576, conditions=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mizume-derived-example-") as temp:
        print(json.dumps(experiment(args.binary.resolve(), Path(temp).resolve()), indent=2))


if __name__ == "__main__":
    main()
