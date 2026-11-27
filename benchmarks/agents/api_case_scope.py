"""Measure complete, read-only API decisions as the number of candidate exports grows."""

from argparse import ArgumentParser
from contextlib import contextmanager
import json
from pathlib import Path
from statistics import median
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.migration_transport import compact, rpc_requests, tool_body


SIZES = (2, 20, 200, 2000)
CASES = ("unique", "ambiguous", "unrecorded")
QUERY = dict(view="public_c_api", module="candidates", case=dict(inputs=[], expected_result=8))


def symbol(index):
    return f"candidate_{index:04}"


def seed(binary, project, candidates, state):
    edits = GraphEdits()
    ordinary = edits.function("ordinary", [], edits.integer(7))
    special = edits.function("special", [], edits.integer(8))
    edits.node("module", name="candidates", functions=[ordinary, special], exports=[ordinary, special])
    ids = []
    for index in range(candidates):
        matches = (index == candidates - 1 and state != "unrecorded"
                   or index == 0 and state != "unique")
        target = edits.node("c_export", symbol=symbol(index), arity=0, function=special if matches else ordinary)
        ids.append(target)
        if index == candidates - 1 and state == "unrecorded":
            continue
        edits.node("requirement", statement="Keep the recorded result", targets=[target],
                   retained=True, expected_result=8 if matches else 7)
    edits.commit(binary, project)
    return ids


@contextmanager
def connect(binary, project):
    with Popen([binary, "mcp", project], stdin=PIPE, stdout=PIPE, text=True) as connection:
        connection.stdin.write(rpc_requests([]).decode())
        connection.stdin.flush()
        assert json.loads(connection.stdout.readline())["id"] == 1
        identifier = 1

        def request(args):
            nonlocal identifier
            identifier += 1
            request = dict(jsonrpc="2.0", id=identifier, method="tools/call",
                           params=dict(name="overview", arguments=args))
            connection.stdin.write(compact(request) + "\n")
            connection.stdin.flush()
            response = json.loads(connection.stdout.readline())
            assert response["id"] == identifier
            result = response["result"]
            return tool_body(result), len(result["content"][0]["text"].encode())

        yield request


def check(request, ids, state):
    args = QUERY
    seen, matches, unknown = [], [], []
    pages = size = 0
    first = None
    started = perf_counter_ns()
    while True:
        row, data = request(args)
        pages += 1
        size += data
        if first is None:
            first = data
        for entry in row["exports"]:
            seen.append(entry["id"])
            match entry["saved_example"]["status"]:
                case "matches": matches.append(entry["id"])
                case "unrecorded": unknown.append(entry["id"])
                case "differs": pass
                case unexpected: raise ValueError(unexpected)
        if not row["next_after"]:
            break
        args = dict(QUERY, after=row["next_after"])
    page_ms = (perf_counter_ns() - started) / 1_000_000
    started = perf_counter_ns()
    decision, decision_bytes = request(dict(QUERY, case_decision=True))
    decision_ms = (perf_counter_ns() - started) / 1_000_000
    assert seen == ids
    assert matches == {"unique":[ids[-1]], "ambiguous":[ids[0], ids[-1]], "unrecorded":[ids[0]]}[state]
    assert unknown == ([ids[-1]] if state == "unrecorded" else [])
    assert decision["status"] == state
    assert decision["coverage"] == dict(matches=len(matches), unrecorded=len(unknown),
        differs=len(ids) - len(matches) - len(unknown), conflicting=0, incompatible=0)
    match state:
        case "unique": assert decision["entry"]["id"] == ids[-1]
        case "ambiguous": assert decision["exports"] == matches
        case "unrecorded": assert decision["export"] == ids[-1]
    return dict(pages=pages, first_page_bytes=first, paged_bytes=size, decision_bytes=decision_bytes,
                paged_milliseconds=page_ms, decision_milliseconds=decision_ms)


def measure(binary, root):
    rows = []
    for size in SIZES:
        for state in CASES:
            project = root / f"{size}-{state}.spg.json"
            ids = seed(binary, project, size, state)
            before = project.read_bytes()
            with connect(binary, project) as request:
                for _ in range(3):
                    check(request, ids, state)
                samples = [check(request, ids, state) for _ in range(7)]
            assert project.read_bytes() == before
            stats = {key: median(row[key] for row in samples) for key in samples[0]}
            rows.append(dict(candidates=size, state=state, **stats))
    return rows


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-api-scope-") as temporary:
        print(json.dumps(measure(args.binary.resolve(), Path(temporary).resolve()), indent=2))


if __name__ == "__main__":
    main()
