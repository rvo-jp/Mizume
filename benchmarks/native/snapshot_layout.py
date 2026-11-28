"""Compare two snapshot writers while keeping the committed graph and receipts equal."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.native.graph_memory import seed, sparse_ids
from benchmarks.support import exchange, submit


def apply(revision, target, value):
    return "apply", dict(revision=revision, edits=[dict(op="replace", id=target,
                                                      node=dict(kind="i32", value=value))])


def measure(binary, path, target, count):
    initial = path.read_bytes()
    state, = submit(binary, path, [{"op": "inspect"}])
    revision = state["revision"]
    edits = [apply(revision + i, target, -i - 2) for i in range(count)]
    clock, events, receipts = exchange(binary, path, edits)
    assert all(not event["result"]["isError"] for event in events)
    saved = path.read_bytes()
    wall, events, overview = exchange(binary, path, [("overview", {"include_snapshot_sha256": True})])
    assert not events[0]["result"]["isError"]
    restored, = submit(binary, path, [{"op": "inspect"}])
    assert restored["revision"] == revision + count
    assert restored["nodes"][str(target)]["value"] == -count - 1
    before, after = initial.decode().splitlines(), saved.decode().splitlines()
    assert len(before) == len(after)
    changed = sum(left != right for left, right in zip(before, after))
    return dict(edits_ms=clock["seconds"] * 1000, reopen_ms=wall["seconds"] * 1000,
                before_bytes=len(initial), snapshot_bytes=len(saved), lines=len(after),
                latest_stable_layout_changed_lines=changed), (restored, receipts, overview)


def measure_pair(binaries, root, repetitions):
    records = {}
    for functions, stride, count in ((20_000, 1, 12), (50_000, 1, 12), (6000, 1024, 8)):
        case = root / f"{functions}-{stride}"
        case.mkdir()
        original, target = seed(binaries[0], case / "seed", functions, 1)
        if stride != 1:
            original, target = sparse_ids(original, target, stride)
        expected = None
        samples = [[], []]
        for trial in range(repetitions):
            for arm in (trial % 2, 1 - trial % 2):
                project = case / f"{trial}-{arm}"
                project.mkdir()
                path = project / "graph.spg.json"
                path.write_bytes(original)
                _, events, _ = exchange(binaries[arm], path, [apply(1, target, -1)])
                assert not events[0]["result"]["isError"]
                result, semantic = measure(binaries[arm], path, target, count)
                if expected is None:
                    expected = semantic
                assert expected == semantic
                samples[arm].append(result)
        records[case.name] = dict(nodes=len(json.loads(original)["nodes"]), edits=count,
            samples=samples, medians=[{key: median(row[key] for row in arm) for key in arm[0]}
                                      for arm in samples])
    return records


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path)
    parser.add_argument("node_rows", type=Path)
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    binaries = [args.prior.resolve(), args.node_rows.resolve()]
    with TemporaryDirectory(prefix="mizume-snapshot-layout-") as directory:
        results = measure_pair(binaries, Path(directory), args.repetitions)
    print(json.dumps(dict(binaries=[sha256(path.read_bytes()).hexdigest() for path in binaries],
                          arms=["prior_pretty", "node_per_line"], records=results), indent=2))


if __name__ == "__main__":
    main()
