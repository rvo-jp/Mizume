"""Measure repeated proof verification for QOI's color index and public consumers."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.migration_transport import rpc_requests
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, original_graph, prepare_upstream_index


def create_graph(binary, graph, consumers):
    index, _, (_, combined, left, right, *_) = original_graph(binary, graph, None, fixtures=[])
    state = json.loads(graph.read_bytes())
    edit = GraphEdits(revision=1, next_id=state["next_id"])
    roots = []
    alternatives = {}
    for i in range(consumers):
        params = edit.parameters(("red", "green", "blue", "alpha"))
        call = edit.node("call", function=index, args=[edit.read(p) for p in params])
        delta = edit.integer(i)
        add = edit.binary("add", call, delta)
        roots.append(edit.function(f"consumer_{i}", params, add))
        alternatives[i] = (add, call, delta)
    scope = edit.node("module", name="consumers", functions=roots, exports=roots)
    edit.commit(binary, graph)
    approved = checkpoint(graph, "Approve the public QOI consumers")
    checked(binary, graph, "apply", dict(revision=2, edits=[dict(op="insert", node=dict(
        kind="requirement", statement="Preserve the consumer results", targets=[scope], retained=True,
        preserve_result_from=approved))]))
    return alternatives, (combined, left, right)


def variants(calls, shared):
    node, left, right = calls[len(calls) // 2]
    shared_node, shared_left, shared_right = shared
    return (
        ("approved_fresh", "verify", dict(summary=True), None),
        ("approved_reused", "verify", dict(summary=True, reuse=True), None),
        ("local_equivalent", "apply", dict(revision=3, verify=True, reuse=True, receipt="summary",
            edits=[dict(op="replace", id=node, node=dict(kind="binary", op="add", left=right, right=left))]), None),
        ("local_fresh", "verify", dict(summary=True), None),
        ("local_fault", "apply", dict(revision=4, verify=True, reuse=True, receipt="summary",
            edits=[dict(op="replace", id=right, node=dict(kind="i32", value=123456))]), "result_equivalence_failed"),
        ("shared_equivalent", "apply", dict(revision=4, verify=True, reuse=True, receipt="summary",
            edits=[dict(op="replace", id=shared_node, node=dict(kind="binary", op="add",
                left=shared_right, right=shared_left))]), None),
        ("shared_fresh", "verify", dict(summary=True, strict=True), None),
        ("shared_fault", "apply", dict(revision=5, verify=True, reuse=True, receipt="summary",
            edits=[dict(op="replace", id=shared_node, node=dict(kind="binary", op="subtract",
                left=shared_right, right=shared_left))]), "result_equivalence_failed"),
    )


def measure(binary, graph, calls):
    requests = rpc_requests([(tool, args) for _, tool, args, _ in calls]).splitlines(keepends=True)
    with Popen([binary, "mcp", graph], cwd=graph.parent, stdin=PIPE, stdout=PIPE) as process:
        process.stdin.writelines(requests[:2])
        process.stdin.flush()
        if json.loads(process.stdout.readline())["id"] != 1:
            raise ValueError("MCP initialization failed")
        state = {}
        for (label, _, _, expected), request in zip(calls, requests[2:], strict=True):
            start = monotonic()
            process.stdin.write(request)
            process.stdin.flush()
            message = json.loads(process.stdout.readline())["result"]
            elapsed = monotonic() - start
            body = json.loads(message["content"][0]["text"])
            if expected:
                if not message["isError"] or body["diagnostics"][0]["code"] != expected:
                    raise ValueError((label, body))
            elif message["isError"]:
                raise ValueError((label, body))
            state[label] = (elapsed, body)
        process.stdin.close()
        if process.wait(timeout=5):
            raise ValueError("MCP exited unsuccessfully")
    return state


def case(binary, graph, n, exact_only):
    edits, shared = create_graph(binary, graph, n)
    results = measure(binary, graph, variants(edits, shared))
    shared_count = 0 if exact_only or n < 4 else n
    for phase, expected in (("approved_reused", n), ("local_equivalent", n-1), ("shared_equivalent", shared_count)):
        if results[phase][1].get("reused_result_equivalence_checks", 0) != expected:
            raise ValueError((phase, expected, results[phase][1]))
    for phase in ("approved_fresh", "approved_reused", "local_fresh"):
        if results[phase][1]["result_equivalence_summary"] != dict(
            total=n, equivalent=n, different=0, unresolved=0, samples=[]
        ):
            raise ValueError((phase, results[phase][1]))
    if results["shared_fresh"][1]["verified_result_equivalence_count"] != 1:
        raise ValueError(results["shared_fresh"])
    if json.loads(graph.read_bytes())["revision"] != 5:
        raise ValueError("a rejected edit changed the committed graph")
    return dict(
        measured_seconds={label: round(elapsed, 6) for label, (elapsed, _) in results.items()},
        reused={label: body.get("reused_result_equivalence_checks", 0)
                for label, (_, body) in results.items() if not label.endswith("_fault")},
        fault=results["local_fault"][1]["diagnostics"][0]["result_equivalence"],
        shared_fault=results["shared_fault"][1]["diagnostics"][0]["result_equivalence"],
    )


def crosscheck_faults(qoi, results):
    with TemporaryDirectory(prefix="mizume-proof-oracle-") as scratch:
        oracle, header = prepare_upstream_index(qoi.resolve(), Path(scratch))
        count = 0
        for scale in results:
            for trial in scale["trials"]:
                for label, offset in (("fault", scale["consumers"]//2), ("shared_fault", 0)):
                    witness = trial[label]
                    expected = oracle(*(value & 255 for value in witness["inputs"])) + offset
                    if witness["baseline_result"] != expected or witness["candidate_result"] == expected:
                        raise ValueError((label, witness, expected))
                    count += 1
    return dict(header_sha256=header, checked_witnesses=count)


def phase_medians(trials):
    return {
        phase: round(median(trial["measured_seconds"][phase] for trial in trials), 6)
        for phase in trials[0]["measured_seconds"]
    }


def compare_fresh(before, current, qoi, consumers, repetitions):
    binaries = {"before":before, "current":current}
    digests = {name:sha256(binary.read_bytes()).hexdigest() for name,binary in binaries.items()}
    if len(set(digests.values())) != 2:
        raise ValueError("the comparison needs two different Mizume binaries")
    results = []
    for count in consumers:
        trials = []
        with TemporaryDirectory(prefix="mizume-paired-proofs-") as scratch:
            root = Path(scratch)
            for repeat in range(repetitions):
                order = list(binaries) if repeat % 2 == 0 else list(reversed(binaries))
                observed = {}
                for mode in order:
                    project = root / f"{repeat}-{mode}"
                    project.mkdir()
                    observed[mode] = case(binaries[mode], project / "qoi.spg.json", count, False)
                trials.append(dict(order=order, observations=observed))
        medians = {mode:phase_medians([trial["observations"][mode] for trial in trials])
                   for mode in binaries}
        results.append(dict(consumers=count, medians=medians, trials=trials))
    reference = crosscheck_faults(qoi, [
        dict(consumers=scale["consumers"],
             trials=[observed for trial in scale["trials"] for observed in trial["observations"].values()])
        for scale in results
    ])
    return dict(qoi=QOI_COMMIT, mizume_sha256=digests, results=results, reference=reference)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT/"target/release/mizume")
    parser.add_argument("--consumers", type=int, nargs="+", default=[20, 200])
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--qoi", type=Path, help="cross-check fault witnesses with the fixed upstream C implementation")
    parser.add_argument("--compare-before", type=Path,
                        help="alternate fresh and reused proof checks for this and the current binary")
    parser.add_argument("--exact-slice-only", action="store_true",
                        help="expect the original verifier to recheck all callers of a changed dependency")
    args = parser.parse_args()
    if min(args.consumers) < 1 or args.repetitions < 1:
        parser.error("each consumer count and the number of repetitions must be positive")
    binary = args.binary.resolve()
    if args.compare_before:
        if args.qoi is None or args.exact_slice_only:
            parser.error("--compare-before needs --qoi and two binaries with shared-proof reuse")
        result = compare_fresh(args.compare_before.resolve(), binary, args.qoi, args.consumers, args.repetitions)
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    data = []
    for n in args.consumers:
        with TemporaryDirectory(prefix="mizume-proof-reuse-") as scratch:
            root = Path(scratch)
            trials = []
            for repeat in range(args.repetitions):
                parent = root/str(repeat)
                parent.mkdir()
                trials.append(case(binary, parent/"qoi.spg.json", n, args.exact_slice_only))
        medians = phase_medians(trials)
        data.append(dict(consumers=n, median_seconds=medians, trials=trials))
    report = dict(qoi=QOI_COMMIT, mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                  exact_slice_only=args.exact_slice_only, results=data)
    if args.qoi:
        report["reference"] = crosscheck_faults(args.qoi, data)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
