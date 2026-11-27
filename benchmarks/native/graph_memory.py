"""Measure one local edit in an SPG dominated by small nodes."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits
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


def measure(baseline, candidate, sizes, repetitions):
    binaries = [baseline, candidate]
    records = []
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for functions, fixtures in sizes:
            original, last = seed(baseline, root / f"seed-{functions}-{fixtures}", functions, fixtures)
            responses = []
            measurements = [[], []]
            for trial in range(repetitions):
                outcomes = [None, None]
                for arm in (trial % 2, 1 - trial % 2):
                    folder = root / f"runs-{functions}-{fixtures}-{trial}-{arm}"
                    folder.mkdir()
                    graph = folder / "graph.spg.json"
                    graph.write_bytes(original)
                    reply, metrics = host_call(
                        binaries[arm], graph, "mcp", "apply",
                        {"revision": 1, "edits": [{"op":"replace", "id":last,
                                                   "node":{"kind":"i32", "value":-1}}]},
                    )
                    if reply["revision"] != 2:
                        raise ValueError(reply)
                    outcomes[arm] = (reply, sha256(graph.read_bytes()).hexdigest())
                    measurements[arm].append(metrics)
                if outcomes[0] != outcomes[1] or responses and outcomes[0] != responses[0]:
                    raise ValueError("the measured binaries disagreed about the edit or snapshot")
                responses.append(outcomes[0])
            records.append(dict(
                functions=functions, nodes=len(json.loads(original)["nodes"]), fixtures=fixtures,
                original_spg_bytes=len(original), result_sha256=responses[0][1],
                measurements=measurements,
                median_rss_bytes=[median(row["max_rss_bytes"] for row in arm) for arm in measurements],
                median_wall_ns=[median(row["wall_ns"] for row in arm) for arm in measurements],
            ))
    return dict(host=f"{system()} {machine()}", repetitions=repetitions,
                binaries_sha256=[sha256(binary.read_bytes()).hexdigest() for binary in binaries], records=records)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    result = measure(args.baseline.resolve(), args.candidate.resolve(),
                     [(2_000, 1), (20_000, 1), (20_000, 2_000), (2_000, 20_000)], args.repetitions)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
