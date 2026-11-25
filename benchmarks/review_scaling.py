"""Measure review projection size and cold-call time independently of unrelated SPG size."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter
import tempfile

from api_migration import GraphEdits, ROOT, run
from concurrent_git import commit, git
from review_calibration import graph_query

CASES = ((2, 0), (2, 200), (2, 2000), (2, 20000), (200, 0), (200, 20000))
REPEATS = 5
SECTIONS = ("requirements", "requirement_changes", "boundaries", "functions")


def prepare(binary, project, affected, unrelated):
    path = project / "graph.spg.json"
    base = GraphEdits()
    value = base.integer(7)
    helper = base.function("helper", [], value)
    exports = [
        base.function(f"route_{index:04d}", [], base.node("call", function=helper, args=[]))
        for index in range(affected)
    ]
    base.node("module", name="api", functions=[helper, *exports], exports=exports)
    for function in exports:
        base.node("requirement", retained=True, statement="Keep the stable result.", targets=[function],
                  expected_result=7)
    if unrelated:
        independent = [base.function(f"reserve_{index:05d}", [], base.integer(1))
                       for index in range(unrelated)]
        base.node("module", name="independent", functions=independent, exports=[])
    base.commit(binary, path)
    git(project, "init", "--quiet")
    (project / ".git/info/exclude").write_text(".coctra.lock\n")
    git_id = commit(project, "Baseline with independent functions")
    graph_bytes = path.stat().st_size
    edit = [{"op": "replace", "id": value, "node": {"kind": "i32", "value": 8}}]
    graph_query(binary, path, "apply", {"revision": 1, "edits": edit})
    return path, git_id, graph_bytes


def measure(binary, affected, unrelated):
    with tempfile.TemporaryDirectory(prefix="review-scaling-") as folder:
        project = Path(folder)
        path, baseline, graph_bytes = prepare(binary, project, affected, unrelated)
        arguments = {"base_commit": baseline, "revision": 2}
        seconds = []
        for _ in range(REPEATS):
            started = perf_counter()
            answer, response_bytes = graph_query(binary, path, "review", arguments)
            seconds.append(round(perf_counter() - started, 6))
            expected = {"requirements": affected, "requirement_changes": 0, "revised_or_removed_retained": 0,
                        "boundaries": affected, "functions": affected + 1}
            if (answer["impact"] != expected or len(answer["items"]) != min(affected, 20)
                    or (answer["next_after"] is not None) != (affected > 20)):
                raise ValueError("some unrelated functions leaked into the review scope or affected cases were lost")
        return {"affected_public_functions": affected, "unrelated_functions": unrelated,
                "base_snapshot_bytes": graph_bytes, "response_bytes": response_bytes,
                "items": len(answer["items"]), "median_seconds": median(seconds), "seconds": seconds}


def measure_session(binary, unrelated):
    with tempfile.TemporaryDirectory(prefix="review-session-scaling-") as folder:
        project = Path(folder)
        path, baseline, graph_bytes = prepare(binary, project, affected=200, unrelated=unrelated)
        messages = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
             "capabilities": {}, "clientInfo": {"name": "review-calibration", "version": "1"}}},
            {"method": "notifications/initialized", "params": {}},
        ]
        for index, section in enumerate(SECTIONS * 3, 2):
            messages.append({"id": index, "method": "tools/call", "params": {"name": "review",
                "arguments": {"base_commit": baseline, "revision": 2, "section": section}}})
        request = "".join(json.dumps({"jsonrpc":"2.0", **message}) + "\n" for message in messages)
        sessions = []
        expected_digest = None
        for _ in range(3):
            code, output, error, duration = run([binary, "mcp", path], project, 30, request)
            if code != 0:
                raise ValueError(error or output)
            initialized, *answers = map(json.loads, output.splitlines())
            if initialized["id"] != 1 or len(answers) != len(SECTIONS) * 3:
                raise ValueError("review session did not complete all requests")
            digest = sha256()
            for answer, section in zip(answers, SECTIONS * 3, strict=True):
                reply = answer["result"]
                body, = [json.loads(part["text"]) for part in reply["content"]]
                if (reply["isError"] or body["section"] != section or body["base_commit"] != baseline
                        or body["impact"]["requirements"] != 200):
                    raise ValueError("session changed the result of an immutable comparison")
                digest.update(json.dumps(body, sort_keys=True).encode())
            actual_digest = digest.hexdigest()
            if expected_digest is not None and actual_digest != expected_digest:
                raise ValueError("repeating the same review session changed the responses")
            expected_digest = actual_digest
            sessions.append(round(duration, 6))
        return {"unrelated_functions": unrelated, "base_snapshot_bytes": graph_bytes,
                "requests_per_session": len(SECTIONS) * 3, "median_seconds": median(sessions),
                "seconds": sessions, "responses_sha256": expected_digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--session", action="store_true", help="measure repeat queries in one MCP connection")
    mode.add_argument("--large", action="store_true", help="use a Git baseline larger than 16 MiB")
    args = parser.parse_args()
    binary = args.binary.resolve()
    print(json.dumps({"binary_sha256": sha256(binary.read_bytes()).hexdigest(),
                      "repeats": 3 if args.session else REPEATS}), flush=True)
    if args.session:
        for unrelated in (0, 20000):
            print(json.dumps(measure_session(binary, unrelated), sort_keys=True), flush=True)
    elif args.large:
        report = measure(binary, 2, 60000)
        if report["base_snapshot_bytes"] <= 16 * 1024 * 1024:
            raise ValueError("the large case did not exceed the previous Git baseline limit")
        print(json.dumps(report, sort_keys=True), flush=True)
    else:
        for affected, unrelated in CASES:
            print(json.dumps(measure(binary, affected, unrelated), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
