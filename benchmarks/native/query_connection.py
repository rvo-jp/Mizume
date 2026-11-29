"""Compare repeated local structure queries with and without reopening one SPG."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.native.graph_memory import seed
from benchmarks.support import exchange

SIZES = (2_000, 20_000, 50_000)
CALLS = [
    ("overview", dict(names=[f"work_{index}"], include_file_effects=True))
    for index in range(8)
]
TRIALS = 5


def observe(binary, graph, calls):
    wire, events, bodies = exchange(binary, graph, calls)
    if any(event["result"]["isError"] for event in events):
        raise ValueError(bodies)
    names = [body["roots"][0]["name"] for body in bodies]
    expected = [args["names"][0] for _, args in calls]
    if names != expected:
        raise ValueError((names, expected))
    return wire, bodies


def separately(binary, graph):
    aggregate = dict(request_bytes=0, response_bytes=0, seconds=0.0)
    bodies = []
    for call in CALLS:
        wire, (body,) = observe(binary, graph, [call])
        bodies.append(body)
        for key in aggregate:
            aggregate[key] += wire[key]
    return aggregate, bodies


def together(binary, graph):
    return observe(binary, graph, CALLS)


def measure(binary, root, count):
    target = root / str(count)
    original, _ = seed(binary, target, count, 1)
    graph = target / "graph.spg.json"
    actions = dict(separate=separately, open_once=together)
    labels = list(actions)
    rows = {name: [] for name in labels}
    baseline = None
    for trial in range(TRIALS + 1):
        start = trial % len(labels)
        for label in labels[start:] + labels[:start]:
            wire, body = actions[label](binary, graph)
            if baseline is None:
                baseline = body
            elif body != baseline:
                raise ValueError("equivalent queries returned different data")
            if trial:
                rows[label].append(wire)
    if graph.read_bytes() != original:
        raise ValueError("the read-only queries changed the project")
    return dict(
        functions=count, nodes=len(json.loads(original)["nodes"]), spg_bytes=len(original),
        verified_response_sha256=sha256(json.dumps(baseline, sort_keys=True).encode()).hexdigest(),
        medians={label: {key: median(row[key] for row in trials) for key in trials[0]}
                 for label,trials in rows.items()},
        samples=rows,
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    with TemporaryDirectory(prefix="mizume-query-connection-") as directory:
        root = Path(directory)
        rows = [measure(binary, root, count) for count in SIZES]
    report = dict(host=f"{system()} {machine()}", calls=len(CALLS), repetitions=TRIALS, sizes=rows)
    args.report.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
