"""Measure one local edit in an SPG dominated by small nodes."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from random import Random
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits
from benchmarks.migration.migration_transport import host_call


def seed(binary, folder, functions, fixtures):
    folder.mkdir()
    graph = folder / "graph.spg.json"
    edits = GraphEdits()
    nodes = []
    for index in range(functions):
        value = edits.integer(index % 200)
        function = edits.function(f"work_{index}", [], value)
        nodes.append((value, function))
    entry = nodes[0][1]
    edits.requests.append({"op": "set_entry", "entry": entry})
    for index in range(fixtures):
        edits.node("requirement", retained=True, statement=f"Retain fixture {index}",
                   targets=[entry], exit_code=0, files={"setup":{"fixture": "seed"}})
    edits.commit(binary, graph)
    return graph.read_bytes(), nodes[-1][0]


def sparse_ids(original, last, stride):
    graph = json.loads(original)
    entries = []
    for key, node in graph["nodes"].items():
        for field in ("body", "result"):
            if field in node:
                node[field] *= stride
        if "targets" in node:
            node["targets"] = [target * stride for target in node["targets"]]
        entries.append((str(int(key) * stride), node))
    Random(901).shuffle(entries)
    graph["nodes"] = dict(entries)
    graph["entry"] *= stride
    graph["next_id"] *= stride
    return json.dumps(graph, separators=(",", ":")).encode(), last * stride


def measure(baseline, candidate, sizes, repetitions, *, stride=1, overview=False):
    binaries = [baseline, candidate]
    records = []
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for functions, fixtures in sizes:
            original, last = seed(baseline, root / f"seed-{functions}-{fixtures}", functions, fixtures)
            if stride != 1:
                original, last = sparse_ids(original, last, stride)
            actions = [("apply", {"revision": 1, "edits": [{"op": "replace", "id": last,
                                                            "node": {"kind": "i32", "value": -1}}]}, 2)]
            if stride != 1:
                actions.append(("overview", {"after": last - stride * 16}, 1))
            elif overview:
                actions.append(("overview", {"names": ["work_0"]}, 1))
            for tool, request, revision in actions:
                responses = []
                measurements = [[], []]
                for trial in range(repetitions):
                    outcomes = [None, None]
                    for arm in (trial % 2, 1 - trial % 2):
                        folder = root / f"runs-{functions}-{fixtures}-{tool}-{trial}-{arm}"
                        folder.mkdir()
                        graph = folder / "graph.spg.json"
                        graph.write_bytes(original)
                        reply, metrics = host_call(binaries[arm], graph, "mcp", tool, request)
                        saved = graph.read_bytes()
                        if reply["revision"] != revision or (tool == "overview" and saved != original):
                            raise ValueError(reply)
                        outcomes[arm] = (reply, sha256(saved).hexdigest())
                        measurements[arm].append(metrics)
                    if outcomes[0] != outcomes[1] or responses and outcomes[0] != responses[0]:
                        raise ValueError("the measured binaries disagreed about the response or snapshot")
                    responses.append(outcomes[0])
                records.append(dict(
                    functions=functions, nodes=len(json.loads(original)["nodes"]), fixtures=fixtures,
                    original_spg_bytes=len(original), result_sha256=responses[0][1],
                    measurements=measurements,
                    median_rss_bytes=[median(row["max_rss_bytes"] for row in arm) for arm in measurements],
                    median_wall_ns=[median(row["wall_ns"] for row in arm) for arm in measurements],
                    **({"tool": tool, "id_stride": stride} if stride != 1 or overview else {}),
                ))
    return dict(host=f"{system()} {machine()}", repetitions=repetitions,
                binaries_sha256=[sha256(binary.read_bytes()).hexdigest() for binary in binaries], records=records)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--sparse", action="store_true",
                        help="Measure an edit and a late page of a graph whose IDs are spaced 32,768 apart.")
    parser.add_argument("--functions", type=int, action="append", metavar="COUNT",
                        help="Use a graph with COUNT functions and one example. Repeat for several scales.")
    parser.add_argument("--overview", action="store_true", help="Also time a targeted read after opening the graph.")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    sizes = [(20_000, 1)] if args.sparse else [(2_000, 1), (20_000, 1), (20_000, 2_000), (2_000, 20_000)]
    if args.functions:
        if min(args.functions) < 1:
            parser.error("--functions must be positive")
        sizes = [(functions, 1) for functions in args.functions]
    result = measure(args.baseline.resolve(), args.candidate.resolve(), sizes, args.repetitions,
                     stride=32768 if args.sparse else 1, overview=args.overview)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
