"""Compare scalar example verification against the former process-per-input implementation."""
import argparse
from base64 import b64decode, b64encode
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import tempfile
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore
from benchmarks.xxhash.xxhash_contracts import example_edits, fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_history import inject_graph_fault
from benchmarks.xxhash.xxhash_migration import wrap

MEASUREMENTS = ROOT / "docs/measurements"
ARCHIVE = MEASUREMENTS / "history-recovery-agents.sources"
RESULTS = MEASUREMENTS / "history-recovery-agents.jsonl"
SIZES = (2, 32, 480)
REPETITIONS = 5
RECOVERY_REPETITIONS = 3
RECOVERY_SIZE = 468


def workload(directory, binary, size):
    # Reuse the publicly graded graph and the independently recorded C results.
    with RESULTS.open() as report:
        expected = json.loads(report.readline())["config"]["expected"]
    restore(ARCHIVE, expected, directory)
    graph = directory / "solution.spg.json"
    state = json.loads(graph.read_bytes())
    function, = [node["function"] for node in state["nodes"].values() if node.get("symbol") == "XXH32"]
    oracle, _ = reference_data()
    selected = list(oracle.items())[:size]
    if len(selected) != size:
        raise ValueError("missing cases from the pinned upstream oracle")
    edits = GraphEdits(state["revision"], state["next_id"])
    expected_values = []
    for (length, offset, seed), wanted in selected:
        expected_values.append(wanted)
        edits.node("requirement", statement=f"Upstream XXH32 {length} {offset} {seed}",
                   retained=True, targets=[function], inputs=[fixture_bytes(length, offset), wrap(seed)],
                   expected_result=wanted)
    edits.commit(binary, graph)
    return graph, expected_values


def semantic_snapshot(graph):
    state = json.loads(graph.read_bytes())
    if state["format"] == 2:
        layer = state.pop("byte_fixtures")
        fixtures = {}
        for key, encoded in layer["content"].items():
            data = b64decode(encoded, validate=True)
            if sha256(data).hexdigest() != key:
                raise ValueError("fixture checksum changed")
            fixtures[key] = list(data)
        for requirement, refs in layer["requirements"].items():
            inputs = state["nodes"][requirement].setdefault("inputs", [])
            for ref in refs:
                inputs.insert(ref["index"], fixtures[ref["sha256"]])
        state["format"] = 1
    return state


def verify(binary, graph, wanted):
    start = monotonic()
    reply, body = call(binary, graph, "verify", {})
    duration = monotonic() - start
    if reply["isError"] or [check["actual"] for check in body["function_checks"][-len(wanted):]] != wanted:
        raise ValueError("did not reproduce all independent XXH32 results")
    checks = body["function_checks"]
    if not all(check["passed"] and check["execution"] == {"status":"exited","code":0} for check in checks):
        raise ValueError("saved verification did not pass")
    digest = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return duration, len(checks), digest


def recovery_trials(builds, directory, repetitions):
    graph, wanted = workload(directory, builds["isolated"], RECOVERY_SIZE)
    passing = semantic_snapshot(graph)
    git(directory, "init", "--quiet")
    git(directory, "add", "--", graph.name)
    git(directory, "commit", "--quiet", "-m", "Passing XXH32 with saved examples")
    reference = git(directory, "rev-parse", "HEAD").decode().strip()
    oracle, _ = reference_data()
    _, location, _ = example_edits(graph, oracle)
    inject_graph_fault(builds["isolated"], graph, location)
    fault = graph.read_bytes()
    git(directory, "add", "--", graph.name)
    git(directory, "commit", "--quiet", "-m", "Introduce a recorded rotation defect")
    passing["revision"] += 2
    expected_checks = sorted(int(node) for node, value in passing["nodes"].items()
                             if value.get("expected_result") is not None)
    expected = None
    for repetition in range(repetitions):
        sequence = list(builds)
        if repetition % 2:
            sequence.reverse()
        for name in sequence:
            graph.write_bytes(fault)
            start = monotonic()
            reply, body = call(builds[name], graph, "recover", {})
            duration = monotonic() - start
            if (reply["isError"] or body["reference_commit"] != reference
                    or body["snapshot_repair"]["node"] != location
                    or body["verified_requirements"] != expected_checks
                    or semantic_snapshot(graph) != passing):
                diagnostics = body.get("diagnostics", [])
                raise ValueError(("did not restore the expected verified graph", diagnostics))
            digest = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            if expected is None:
                expected = digest
            if digest != expected:
                raise ValueError("different recovery result across runs")
            yield dict(kind="recovery", size=len(wanted), repetition=repetition+1, version=name,
                       requirements=len(body["verified_requirements"]), seconds=round(duration, 6),
                       report_sha256=digest, graph_bytes=len(fault))


def oversized_recovery_refusal(directory, baseline):
    graph, _ = workload(directory, baseline, SIZES[-1])
    oracle, _ = reference_data()
    _, location, _ = example_edits(graph, oracle)
    inject_graph_fault(baseline, graph, location)
    fault = graph.read_bytes()
    git(directory, "init", "--quiet")
    git(directory, "add", "--", graph.name)
    git(directory, "commit", "--quiet", "-m", "Track the oversized fixture snapshot")
    reply, body = call(baseline, graph, "recover", {})
    errors = body.get("diagnostics", [])
    if (not reply["isError"] or len(errors) != 1 or errors[0]["code"] != "invalid_repair_history"
            or "16 MiB" not in errors[0]["message"] or graph.read_bytes() != fault):
        raise ValueError("expected the unchanged snapshot to be refused by the recovery size limit")
    return dict(kind="recovery_limit", size=SIZES[-1], version="isolated", graph_bytes=len(fault),
                diagnostics=errors)


def experiment(args):
    builds = {"isolated": args.baseline, "batch": args.binary}
    yield dict(kind="configuration", repetitions=REPETITIONS, recovery_repetitions=RECOVERY_REPETITIONS, sizes=SIZES,
               system=platform.system(), release=platform.release(), architecture=platform.machine(),
               clang=subprocess.check_output(["clang", "--version"], text=True).splitlines()[0],
               binaries={name:sha256(path.read_bytes()).hexdigest() for name,path in builds.items()})
    for size in SIZES:
        with tempfile.TemporaryDirectory(prefix="mizume-example-batch-") as temp:
            graph, wanted = workload(Path(temp), args.baseline, size)
            graph_digest = sha256(graph.read_bytes()).hexdigest()
            expected = None
            for repetition in range(REPETITIONS):
                sequence = list(builds)
                if repetition % 2:
                    sequence.reverse()
                for name in sequence:
                    duration, checks, digest = verify(builds[name], graph, wanted)
                    if expected is None:
                        expected = digest
                    if digest != expected or sha256(graph.read_bytes()).hexdigest() != graph_digest:
                        raise ValueError("result or SPG changed between verification runs")
                    yield dict(kind="trial", size=size, repetition=repetition+1, version=name,
                               requirements=checks, seconds=round(duration, 6), report_sha256=digest,
                               graph_bytes=graph.stat().st_size)
    with tempfile.TemporaryDirectory(prefix="mizume-example-recovery-") as temp:
        yield from recovery_trials(builds, Path(temp), RECOVERY_REPETITIONS)
    with tempfile.TemporaryDirectory(prefix="mizume-example-limit-") as temp:
        yield oversized_recovery_refusal(Path(temp), args.baseline)


def storage_estimate(graph):
    state = semantic_snapshot(graph)

    def packed(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    compact = packed(state)
    fixtures = {}
    references = []
    for node in state["nodes"].values():
        if node.get("expected_result") is None:
            continue
        inputs = node.get("inputs", [])
        for i, value in enumerate(inputs):
            if isinstance(value, list):
                data = bytes(value)
                digest = sha256(data).hexdigest()
                if digest not in fixtures:
                    fixtures[digest] = b64encode(data).decode("ascii")
                inputs[i] = {"bytes_sha256":digest}
                references.append((inputs, i, digest))
    candidate_size = len(packed({"graph":state, "fixtures":fixtures}))
    for inputs, i, digest in references:
        data = b64decode(fixtures[digest], validate=True)
        if sha256(data).hexdigest() != digest:
            raise ValueError("restored fixture did not match its reference")
        inputs[i] = list(data)
    if packed(state) != compact:
        raise ValueError("round trip changed the existing graph")
    return dict(pretty_bytes=graph.stat().st_size, compact_bytes=len(compact),
                shared_base64_bytes=candidate_size, distinct_fixtures=len(fixtures),
                roundtrip_sha256=sha256(compact).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=lambda p: Path(p).resolve())
    parser.add_argument("--binary", default=ROOT/"target/release/mizume", type=lambda p: Path(p).resolve())
    parser.add_argument("--storage-only", action="store_true")
    args = parser.parse_args()
    if args.storage_only:
        with tempfile.TemporaryDirectory(prefix="mizume-fixture-pilot-") as temp:
            graph, _ = workload(Path(temp), args.baseline, SIZES[-1])
            print(json.dumps(storage_estimate(graph)))
        return
    for row in experiment(args):
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
