"""Measure saved solver decisions across new QOI verification and release processes."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import platform
from shutil import which
from statistics import median
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, prepare_upstream_index
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import library_name
from benchmarks.qoi.qoi_proof_reuse import create_graph


def client(binary, graph, arguments, env, *, fails=False):
    start = perf_counter()
    result = run([binary, *arguments], cwd=graph.parent, env=env,
                 capture_output=True, timeout=90)
    elapsed = perf_counter() - start
    if result.returncode != int(fails) or not result.stdout:
        raise ValueError(result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout), result.stdout, elapsed


def tool(binary, graph, name, arguments, env, **status):
    result, _, elapsed = client(binary, graph, ["call", graph.name, name,
                                              json.dumps(arguments, separators=(",", ":"))],
                                env, **status)
    return result, elapsed


def replace_add(edit, addition, left, right):
    negated = edit.binary("subtract", edit.integer(0), right)
    edit.requests.append(dict(op="replace", id=addition, node=dict(
        kind="binary", op="subtract", left=left, right=negated)))


def equivalent_variant(binary, graph, count, oracle):
    consumers, shared = create_graph(binary, graph, count)
    state = json.loads(graph.read_bytes())
    edits = GraphEdits(revision=state["revision"], next_id=state["next_id"])
    replace_add(edits, *shared)
    selected = sorted({0, count // 2, count - 1})
    export, = [node for node in state["nodes"].values()
               if node["kind"] == "module" and node["name"] == "consumers"]
    for index in selected:
        entry = edits.node("c_export", symbol=f"consumer_{index}", function=export["exports"][index], arity=4)
        edits.node("requirement", statement="Published unchanged at zero", retained=True,
                   targets=[entry], inputs=[0, 0, 0, 0], expected_result=oracle(0, 0, 0, 0) + index)
    edits.commit(binary, graph)
    return consumers, selected


def independent(library, selected, oracle):
    count = 0
    for index in selected:
        function = native_function(library, f"consumer_{index}")
        for values in product((0, 7, 128, 255), repeat=4):
            if function(*values) != oracle(*values) + index:
                raise ValueError(f"published consumer {index} differs at {values}")
            count += 1
    return count


def case(binary, root, count, oracle, fresh, rounds):
    root.mkdir()
    graph = root / "qoi.spg.json"
    consumers, selected = equivalent_variant(binary, graph, count, oracle)
    state = json.loads(graph.read_bytes())
    receipt, raw, recording = client(binary, graph, ["record-proofs", graph.name], fresh)
    if not receipt["discharged"]:
        raise ValueError("this calibration needs at least one solver-proved result")
    archive = root / "proofs.json"
    archive.write_bytes(raw)
    reuse = dict(fresh, MIZUME_APPROVED_PROOF_RECEIPT=str(archive),
                 MIZUME_APPROVED_PROOF_RECEIPT_SHA256=sha256(raw).hexdigest())
    environments = {"fresh": fresh, "reused": reuse}
    times = {key: [] for key in environments}
    published = {key: [] for key in environments}
    verify = dict(strict=True, summary=True)
    process_counts = {}
    for trial in range(rounds):
        order = list(environments) if trial % 2 == 0 else list(reversed(environments))
        for key in order:
            result, seconds = tool(binary, graph, "verify", verify, environments[key])
            if result["verified_result_equivalence_count"] != 1:
                raise ValueError(result)
            process_counts[key] = result.get("reused_solver_checks", 0)
            times[key].append(seconds)
            output = library_name(f"qoi-{key}-{trial}")
            release, seconds = tool(binary, graph, "deliver", dict(
                revision=state["revision"], edits=[], artifact="dylib", output=output), environments[key])
            if len(release["verified_result_equivalence"]) != 1 \
                    or release.get("reused_solver_checks", 0) != process_counts[key]:
                raise ValueError(release)
            published[key].append(dict(seconds=seconds, native_cases=independent(
                ctypes.CDLL(str(root / output)), selected, oracle)))
    if process_counts != {"fresh": 0, "reused": count}:
        raise ValueError(f"unexpected reuse: {process_counts}")

    candidate = GraphEdits(revision=state["revision"], next_id=state["next_id"])
    replace_add(candidate, *consumers[count // 2])
    modified = dict(revision=state["revision"], edits=candidate.requests[1:], verify=True)
    changed, repair_time = tool(binary, graph, "apply", modified, reuse)
    if changed.get("reused_solver_checks", 0) != count - 1:
        raise ValueError(("one changed function", changed))

    untouched = graph.read_bytes()
    index = count // 2
    current = json.loads(untouched)
    function = next(node for node in current["nodes"].values()
                    if node["kind"] == "function" and node["name"] == f"consumer_{index}")
    fault = GraphEdits(revision=current["revision"], next_id=current["next_id"])
    red = fault.read(function["params"][0])
    offset = fault.integer(index)
    fault.requests.append(dict(op="replace", id=consumers[index][2], node=dict(
        kind="binary", op="add", left=offset, right=red)))
    denied, _ = tool(binary, graph, "apply", dict(revision=current["revision"],
                     edits=fault.requests[1:], verify=True), reuse, fails=True)
    diagnostic = denied["diagnostics"][0]
    if diagnostic["code"] != "result_equivalence_failed" or graph.read_bytes() != untouched:
        raise ValueError(denied)
    witness = diagnostic["result_equivalence"]
    if witness["baseline_result"] != oracle(*(value & 255 for value in witness["inputs"])) + index:
        raise ValueError(f"QOI did not confirm counterexample: {witness}")
    return dict(consumers=count, receipt_bytes=len(raw), receipt_obligations=len(receipt["discharged"]),
                recording_seconds=recording, verification_seconds=times,
                verification_medians={key: median(values) for key, values in times.items()},
                verification_reused=process_counts, publication=published,
                publication_medians={key: median(item["seconds"] for item in values)
                                     for key, values in published.items()},
                local_change_seconds=repair_time, local_change_reused=count - 1,
                independent_fault=witness)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi", type=Path)
    parser.add_argument("--z3", type=Path, default=os.environ.get("MIZUME_Z3") or which("z3"))
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--consumers", type=int, nargs="+", default=(20, 200, 1000))
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not args.z3 or min(args.consumers) < 1 or args.repeats < 1:
        parser.error("provide a solver and positive numbers of consumers and repeats")
    binary, solver = args.binary.resolve(), args.z3.resolve()
    fresh = dict(os.environ, MIZUME_Z3=str(solver))
    fresh.pop("MIZUME_APPROVED_PROOF_RECEIPT", None)
    fresh.pop("MIZUME_APPROVED_PROOF_RECEIPT_SHA256", None)
    with TemporaryDirectory(prefix="mizume-proof-receipt-") as directory:
        root = Path(directory).resolve()
        oracle, header = prepare_upstream_index(args.qoi.resolve(), root)
        results = [case(binary, root / str(count), count, oracle, fresh, args.repeats)
                   for count in args.consumers]
    print(json.dumps(dict(host=platform.platform(), qoi_commit=QOI_COMMIT, qoi_header_sha256=header,
                          mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                          solver=check_output([solver, "--version"], text=True).strip(),
                          solver_sha256=sha256(solver.read_bytes()).hexdigest(), cases=results),
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
