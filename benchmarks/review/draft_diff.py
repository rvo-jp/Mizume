"""Compare exact diffs before and after sharing immutable node pages."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import platform
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.migration.migration_transport import compact
from benchmarks.native.graph_memory import seed, sparse_ids
from benchmarks.native.native_process import measured


def exchange(binary, graph, requests):
    with TemporaryFile() as data, TemporaryFile() as response, TemporaryFile() as errors:
        data.write("".join(compact(request) + "\n" for request in requests).encode())
        data.seek(0)
        status, observation = measured([binary, "session", graph], cwd=graph.parent, timeout=60,
                                       stdin=data, stdout=response, stderr=errors)
        response.seek(0)
        reports = list(map(json.loads, response))
        if status or len(reports) != len(requests) or not all(row["ok"] for row in reports):
            errors.seek(0)
            raise ValueError((status, reports[:4], errors.read(500)))
        return [report["result"] for report in reports], observation


def replacement(identifier, value):
    return dict(op="replace", id=identifier, node=dict(kind="i32", value=value))


def benchmark(root, binaries, functions, repetitions, queries, *, sparse):
    folder = root / "project"
    original, last = seed(binaries[0], folder, functions, 1)
    graph = folder / "graph.spg.json"
    if sparse:
        original, last = sparse_ids(original, last, 32768)
        graph.write_bytes(original)
    state = json.loads(original)
    empty = dict(added=[], removed=[], updated=[])
    expected = dict(empty, updated=[last])
    options = {
        "unmodified": ([], queries, empty),
        "local_edit": ([replacement(last, -1)], queries, expected),
        "single_local_diff": ([replacement(last, -1)], 1, expected),
    }
    records = {}
    for mode, (edits, count, difference) in options.items():
        requests = [dict(op="begin", revision=1), *edits,
                    *[dict(op="diff") for _ in range(count)], dict(op="rollback")]
        observed = [[], []]
        for trial in range(repetitions):
            for arm in (trial % 2, 1 - trial % 2):
                reports, use = exchange(binaries[arm], graph, requests)
                assert reports[1 + len(edits):-1] == [difference] * count, reports
                assert graph.read_bytes() == original
                observed[arm].append(use)
        records[mode] = dict(queries=count, expected=difference, observations=observed,
                             median_ms=[median(row["wall_ns"] for row in arm)/1e6 for arm in observed])
    before = folder / "before.spg.json"
    before.write_bytes(original)
    first = int(next(iter(state["nodes"])))
    last_node = state["nodes"][str(last)]
    new_id = state["next_id"]
    responses = []
    for binary in binaries:
        reports, _ = exchange(binary, graph, [
            dict(op="begin", revision=1), replacement(last, -1), replacement(last, last_node["value"]),
            dict(op="diff"), dict(op="insert", node=dict(kind="i32", value=-5)),
            dict(op="remove", id=first), dict(op="diff"), dict(op="rollback"),
        ])
        assert reports[3] == empty
        assert reports[-2] == dict(empty, added=[new_id], removed=[first])
        assert graph.read_bytes() == original
        exchange(binary, graph, [dict(op="begin", revision=1), replacement(last, -3), dict(op="commit")])
        history, _ = exchange(binary, graph, [dict(op="diff", base=before.name)])
        assert history == [expected]
        responses.append(graph.read_bytes())
        graph.write_bytes(original)
    assert responses[0] == responses[1]
    return dict(nodes=len(state["nodes"]), sparse=sparse, records=records, controls=dict(
        reverted_edit=True, added_and_removed=True, separately_loaded_baseline=True))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs=2, type=Path)
    parser.add_argument("--functions", type=int, default=20_000)
    parser.add_argument("--queries", type=int, default=100)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--sparse", action="store_true",
                        help="Use IDs separated by 32,768.")
    args = parser.parse_args()
    if min(args.functions, args.queries, args.repetitions) < 1:
        parser.error("provide positive counts")
    binaries = [path.resolve() for path in args.binaries]
    with TemporaryDirectory() as directory:
        result = benchmark(Path(directory).resolve(), binaries, args.functions, args.repetitions,
                           args.queries, sparse=args.sparse)
    print(json.dumps(dict(host=platform.platform(),
                         binary_sha256=[sha256(path.read_bytes()).hexdigest() for path in binaries],
                         **result), indent=2))


if __name__ == "__main__":
    main()
