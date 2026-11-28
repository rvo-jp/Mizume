"""Measure exact file-effect queries and invalidation between SPG revisions."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.review.incoming_index import exchange as measured
from benchmarks.support import GraphEdits, exchange


def seed(binary, graph, callers, unrelated):
    edits = GraphEdits()
    source, destination = (edits.node("parameter", name=name, ty="path")
                           for name in ("source", "destination"))
    read = edits.read(source)
    buffer = edits.node("byte_buffer", name="value", source=read)
    write = edits.node("save_bytes", buffer=buffer, path=edits.read(destination))
    helper = edits.node("function", name="forward_file", params=[source,destination], returns="i32",
                        body=edits.node("block", statements=[buffer,write]), result=edits.integer(0))
    for index in range(callers):
        a, b = (edits.node("parameter", name=name, ty="path") for name in ("input", "output"))
        expression = edits.node("call", function=helper, args=[edits.read(a), edits.read(b)])
        function = edits.function("operate" if index < 4 else f"caller_{index}", [a, b], expression)
        if index < 4:
            module = edits.node("module", name=f"section_{index}", functions=[function], exports=[function])
            edits.node("requirement", statement="Restrict file effects to reading and writing", retained=True,
                       targets=[module], allowed_file_effects=["read", "write"])
    for index in range(unrelated):
        edits.function(f"calculate_{index}", [], edits.integer(index))
    edits.commit(binary, graph)
    return read, destination


def scope(index=0):
    return dict(names=["operate"], view="public_api", module=f"section_{index % 4}")


def accepted(index=0, *, retained=False):
    permissions = (["read", "write"] if retained else
                   [dict(effect="read", argument=0), dict(effect="write", argument=1)])
    return "overview", dict(scope(index), for_call=dict(parameters=["path","path"], returns="i32",
                        allowed_file_effects=permissions, require_retained=retained))


def cycle(index):
    return [
        accepted(index),
        ("overview", dict(scope(index+1), include_file_effects=True)),
        accepted(index+2, retained=True),
        ("overview", dict(scope(index+3), include_file_paths=True)),
    ]


def invalidation(binary, graph, read, destination):
    old = graph.read_bytes()
    update = {"op":"replace", "id":read, "node":{"kind":"read","binding":destination}}
    after = [("apply", dict(revision=1, edits=[update]))]
    policy = accepted(0)[1]["for_call"]["allowed_file_effects"]
    targets = json.loads(old)["nodes"]
    module, = [int(key) for key,val in targets.items() if val.get("name") == "section_0"]
    impossible = {"op":"insert", "node":dict(kind="requirement", statement="Old argument policy",
                                retained=True, targets=[module], allowed_file_effects=policy)}
    args = [*cycle(0), *after, *cycle(0), ("apply", dict(revision=2, edits=[impossible])), *cycle(0)]
    _, events, results = exchange(binary, graph, args)
    assert [i for i,event in enumerate(events) if event["result"]["isError"]] == [9], events[9]
    first, _, retained, projected, location, changed, *rest = results
    assert first["status"] == retained["status"] == "unique"
    assert location["revision"] == changed["revision"] == 2
    assert changed["status"] == "no_match"
    assert changed["forbidden"][0]["argument"] == 1
    assert "file_paths" in projected["functions"][0]
    assert "file_paths" not in results[1]["functions"][0]
    assert "file_paths" not in rest[0]["functions"][0]
    assert results[5:9] == results[-4:]
    assert json.loads(graph.read_bytes())["revision"] == 2
    graph.write_bytes(old)
    return results


def benchmark(binaries, root, callers, unrelated, repeats):
    graph = root / "program.spg.json"
    read, destination = seed(binaries[0], graph, callers, unrelated)
    original = graph.read_bytes()
    assert invalidation(binaries[0],graph,read,destination) == invalidation(binaries[1],graph,read,destination)
    output = {}
    for name, actions in (("one", [accepted()]), ("four", cycle(0)),
                          ("hundred", [call for i in range(25) for call in cycle(i)])):
        rows = [[], []]
        expected = None
        for trial in range(repeats):
            for arm in (trial % 2, 1 - trial % 2):
                replies, host = measured(binaries[arm], graph, actions)
                digest = sha256(json.dumps(replies, sort_keys=True).encode()).hexdigest()
                if expected is None:
                    expected = digest
                assert digest == expected and graph.read_bytes() == original
                rows[arm].append(host)
        output[name] = dict(queries=len(actions), report_sha256=expected, trials=rows,
            median_ms=[median(row["wall_ns"] for row in arm)/1e6 for arm in rows],
            median_peak_rss=[median(row["max_rss_bytes"] for row in arm) for arm in rows])
    return dict(nodes=len(json.loads(original)["nodes"]), controls={"edit_refreshes_effects":True,
        "invalid_policy_leaves_prior_index_and_graph":True,"path_output_still_opt_in":True}, output=output)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2)
    parser.add_argument("--callers", type=int, default=2000)
    parser.add_argument("--unrelated", type=int, default=20000)
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    if args.callers < 4 or args.unrelated < 0 or args.repetitions < 1:
        parser.error("provide at least four callers, nonnegative unrelated functions, and positive repetitions")
    binaries = [path.resolve() for path in args.binaries]
    with TemporaryDirectory(prefix="mizume-effect-analysis-") as directory:
        result = benchmark(binaries, Path(directory).resolve(), args.callers, args.unrelated, args.repetitions)
    print(json.dumps(dict(host=f"{system()} {machine()}", callers=args.callers, unrelated=args.unrelated,
        binary_sha256=[sha256(path.read_bytes()).hexdigest() for path in binaries], **result), indent=2))


if __name__ == "__main__":
    main()
