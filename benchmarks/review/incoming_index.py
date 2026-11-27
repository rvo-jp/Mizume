"""Compare reverse-reference queries against the same SPG and paged responses."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.migration.api_migration import GraphEdits
from benchmarks.migration.migration_transport import rpc_requests, tool_body
from benchmarks.native.native_process import measured


def seed(binary, root, callers, unrelated):
    graph = root / "program.spg.json"
    edit = GraphEdits()
    target = edit.function("selected", [], edit.integer(17))
    alternative = edit.function("alternate", [], edit.integer(18))
    references = []
    for index in range(callers + unrelated):
        if index * callers // (callers + unrelated) == len(references) and len(references) < callers:
            call = edit.node("call", function=target, args=[])
            owner = edit.function(f"caller_{len(references):06}", [], call)
            references.append((call, owner))
        else:
            edit.function(f"irrelevant_{index:06}", [], edit.integer(index))
    assert len(references) == callers
    edit.commit(binary, graph)
    return graph, target, alternative, references


def exchange(binary, graph, requests):
    with TemporaryFile() as input_file, TemporaryFile() as output, TemporaryFile() as errors:
        input_file.write(rpc_requests(requests))
        input_file.seek(0)
        status, metrics = measured([binary, "mcp", graph], cwd=graph.parent, timeout=60,
                                   stdin=input_file, stdout=output, stderr=errors)
        if status:
            errors.seek(0)
            raise ValueError(errors.read(400).decode())
        output.seek(0)
        started, *replies = map(json.loads, output)
        assert started["id"] == 1
        assert [reply["id"] for reply in replies] == list(range(2, len(requests)+2))
        return [tool_body(reply["result"]) for reply in replies], metrics


def pages(target, references, *, context):
    requests = []
    for first in range(0, len(references), 20):
        page = dict(incoming_to=target, incoming_kind="call", incoming_context=context)
        if first:
            page["after"] = references[first-1][0]
        requests.append(("nodes", page))
    return requests


def check_references(replies, target, references, *, context, revision=1):
    seen = []
    for index, item in enumerate(replies):
        incoming = item["incoming"]
        assert item["revision"] == revision and incoming["target"] == target
        for row in incoming["sources"]:
            assert row["kind"] == "call"
            if context:
                assert row["node"] == dict(kind="call", function=target, args=[])
                assert row["parent"]["node"]["kind"] == "function"
            seen.append((row["id"], row["parent"]["id"] if context else None))
        expected_cursor = references[(index+1)*20-1][0] if len(references) > (index+1)*20 else None
        assert incoming["next_after"] == expected_cursor
    assert seen == [(source, owner if context else None) for source, owner in references]


def control(binary, graph, target, alternative, references):
    saved = graph.read_bytes()
    call, parent = references[0]
    requests = [
        *pages(target, references, context=True)[:1],
        ("apply", dict(revision=1, edits=[dict(op="replace", id=call,
                                               node=dict(kind="call", function=alternative, args=[]))])),
        ("nodes", dict(incoming_to=target, incoming_kind="call")),
        ("nodes", dict(incoming_to=alternative, incoming_kind="call", incoming_context=True)),
        ("review", {"base":"before.spg.json","revision":2,"section":"functions"}),
    ]
    baseline = graph.with_name("before.spg.json")
    baseline.write_bytes(saved)
    replies, _ = exchange(binary, graph, requests)
    check_references(replies[3:4], alternative, [(call,parent)], context=True, revision=2)
    assert call not in [row["id"] for row in replies[2]["incoming"]["sources"]]
    assert replies[1]["revision"] == 2 and replies[4]["impact"]["functions"] >= 1
    graph.write_bytes(saved)
    return replies


def benchmark(root, binaries, callers, unrelated, repeats):
    graph, target, alternative, references = seed(binaries[0], root, callers, unrelated)
    original = graph.read_bytes()
    if control(binaries[0], graph, target, alternative, references) != control(
            binaries[1], graph, target, alternative, references):
        raise ValueError("editing a reference changed the candidate response or its review")
    results = {}
    for mode, context, full in (("first_plain", False, False), ("first_context", True, False),
                                ("paged_context", True, True)):
        requests = pages(target, references, context=context)
        if not full:
            requests = requests[:1]
        reference = None
        metrics = [[], []]
        for index in range(repeats):
            for arm in (index % 2, 1 - index % 2):
                replies, host = exchange(binaries[arm], graph, requests)
                if full:
                    check_references(replies, target, references, context=context)
                digest = sha256(json.dumps(replies,sort_keys=True).encode()).hexdigest()
                if reference is None:
                    reference = digest
                assert reference == digest and graph.read_bytes() == original
                metrics[arm].append(host)
        results[mode] = dict(queries=len(requests), report_sha256=reference, trials=metrics)
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2)
    parser.add_argument("--callers", type=int, default=2000)
    parser.add_argument("--unrelated", type=int, default=20000)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.callers < 1 or args.unrelated < 0 or args.repetitions < 1:
        parser.error("provide positive callers and repetitions and nonnegative unrelated functions")
    binaries = [binary.resolve() for binary in args.binaries]
    with TemporaryDirectory() as directory:
        rows = benchmark(Path(directory).resolve(), binaries, args.callers, args.unrelated, args.repetitions)
    print(json.dumps(dict(host=f"{system()} {machine()}", callers=args.callers, unrelated=args.unrelated,
                          binary_sha256=[sha256(binary.read_bytes()).hexdigest() for binary in binaries],
                          controls={"edit_updated_references_and_review": True}, results=rows), indent=2))


if __name__ == "__main__":
    main()
