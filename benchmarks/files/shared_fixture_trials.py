"""Verify and recover the XXH32 corpus with the legacy and shared snapshot layouts."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import tempfile
from time import monotonic, sleep

from benchmarks.recovery.history_recovery_trials import git
from benchmarks.support import rpc_request
from benchmarks.native.native_example_batch_trials import semantic_snapshot, workload
from benchmarks.compatibility.xxhash.xxhash_contracts import example_edits, reference_data
from benchmarks.compatibility.xxhash.xxhash_history import inject_graph_fault

REPETITIONS = 5
RECOVERY_REPETITIONS = 3
CASE_COUNT = 480
TIME_LIMIT = 45


def measure(binary, source, tool):
    with tempfile.TemporaryFile() as request, tempfile.TemporaryFile() as output:
        request.write(rpc_request(tool, {}))
        request.seek(0)
        start = monotonic()
        with subprocess.Popen([binary, "mcp", source], cwd=source.parent, stdin=request, stdout=output,
                              stderr=subprocess.DEVNULL, start_new_session=True) as process:
            while True:
                pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                if pid == process.pid:
                    break
                if monotonic()-start > TIME_LIMIT:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise TimeoutError(tool)
                sleep(0.01)
            process.returncode = os.waitstatus_to_exitcode(status)
        elapsed = monotonic()-start
        output.seek(0)
        init, reply = map(json.loads, output.read().splitlines())
    if process.returncode or init["id"] != 1 or reply["id"] != 2:
        raise ValueError("incomplete MCP exchange")
    result = reply["result"]
    part, = result["content"]
    body = json.loads(part["text"])
    return result["isError"], body, dict(seconds=round(elapsed, 6), peak_rss_bytes=usage.ru_maxrss,
                                          report_sha256=sha256(json.dumps(body, sort_keys=True).encode()).hexdigest())


def checkpoint(graph, message):
    git(graph.parent, "add", "--", graph.name)
    git(graph.parent, "commit", "--quiet", "-m", message)
    return git(graph.parent, "rev-parse", "HEAD").decode().strip()


def verify(builds, graphs, wanted):
    expected = None
    for repetition in range(REPETITIONS):
        sequence = tuple(builds) if repetition % 2 == 0 else tuple(reversed(builds))
        for name in sequence:
            graph = graphs[name]
            failed, body, metrics = measure(builds[name], graph, "verify")
            if failed:
                raise ValueError(body)
            all_checks = body["function_checks"]
            if [row["actual"] for row in all_checks[-len(wanted):]] != wanted or not all(
                    row["passed"] and row["execution"] == {"status":"exited", "code":0} for row in all_checks):
                raise ValueError("unexpected native observations")
            if expected is None:
                expected = metrics["report_sha256"]
            if metrics["report_sha256"] != expected:
                raise ValueError("verification results differed")
            yield dict(kind="verification", version=name, repetition=repetition+1,
                       graph_bytes=graph.stat().st_size, checks=len(all_checks), **metrics)


def recover(builds, graphs):
    oracle, _ = reference_data()
    for name, graph in graphs.items():
        binary = builds[name]
        original = semantic_snapshot(graph)
        _, node, _ = example_edits(graph, oracle)
        git(graph.parent, "init", "--quiet")
        previous = checkpoint(graph, "Original verified graph")
        inject_graph_fault(binary, graph, node)
        checkpoint(graph, "Rotated a word by the wrong amount")
        saved = graph.read_bytes()
        checks = sorted(int(node) for node,value in original["nodes"].items()
                        if value.get("expected_result") is not None)
        original["revision"] += 2
        for repetition in range(1 if name == "legacy" else RECOVERY_REPETITIONS):
            graph.write_bytes(saved)
            failed, body, metrics = measure(binary, graph, "recover")
            if name == "legacy":
                diagnostics = body.get("diagnostics", [])
                if (not failed or len(diagnostics) != 1 or diagnostics[0]["code"] != "invalid_repair_history"
                        or "16 MiB" not in diagnostics[0]["message"] or graph.read_bytes() != saved):
                    raise ValueError("legacy storage should refuse the oversized graph and preserve it")
                yield dict(kind="recovery_refused", version=name, graph_bytes=len(saved), diagnostics=diagnostics,
                           **metrics)
            else:
                if (failed or body["reference_commit"] != previous or body["snapshot_repair"]["node"] != node
                        or body["verified_requirements"] != checks or semantic_snapshot(graph) != original):
                    raise ValueError("recovery did not preserve the verified program")
                yield dict(kind="recovery", version=name, repetition=repetition+1,
                           graph_bytes=len(saved), checks=len(checks), **metrics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    if platform.system() != "Darwin":
        raise ValueError("RSS units and the native backend require macOS")
    builds = {"legacy":args.baseline.resolve(), "shared":args.binary.resolve()}
    print(json.dumps(dict(kind="configuration", case_count=CASE_COUNT, order="alternating",
                          architecture=platform.machine(), release=platform.release(),
                          clang=subprocess.check_output(["clang","--version"],text=True).splitlines()[0],
                          binaries={name:sha256(binary.read_bytes()).hexdigest() for name,binary in builds.items()})),
          flush=True)
    with tempfile.TemporaryDirectory(prefix="mizume-shared-fixtures-") as temp:
        graphs = {}
        expected = None
        for name,binary in builds.items():
            directory = Path(temp)/name
            graph, wanted = workload(directory, binary, CASE_COUNT)
            state = semantic_snapshot(graph)
            if expected is None:
                expected = state
            if state != expected:
                raise ValueError("starting snapshots differed")
            graphs[name] = graph
        for row in verify(builds, graphs, wanted):
            print(json.dumps(row), flush=True)
        for row in recover(builds, graphs):
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
