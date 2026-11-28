"""Measure approved review evidence with many distinct inputs to released XXH32."""

import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from time import monotonic

from benchmarks.support import GraphEdits, ROOT, submit
from benchmarks.recovery.history_patch_controls import history
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.xxhash.integrated_maintenance import build_library
from benchmarks.native.native_example_batch_trials import semantic_snapshot
from benchmarks.review.review_calibration import graph_query
from benchmarks.compatibility.xxhash.xxhash_migration import core, wrap


def oracle(directory, binary):
    older, _fault, _accepted = history("cpp", directory / "source")
    image = ctypes.CDLL(str(build_library("cpp", older, directory / "reference", binary)))
    hash32 = image.XXH32
    hash32.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32)
    hash32.restype = ctypes.c_uint32
    return hash32


def fixture(serial):
    length = serial % 97
    payload = bytes((serial * 61 + offset * 113) % 253 for offset in range(length))
    seed = (serial * 0x9e3779b1) % (1 << 32)
    return payload, seed


def paired(directory, binary, number, hash32, repetitions):
    directory.mkdir()
    core(directory,binary,"migrated",direct=True,word_read=True)
    graph = directory / "mix.spg.json"
    base = json.loads(graph.read_bytes())
    public, = [node["function"] for node in base["nodes"].values() if node.get("symbol") == "XXH32"]
    edits = GraphEdits(base["revision"],base["next_id"])
    for serial in range(number):
        payload, seed = fixture(serial)
        expected = wrap(hash32(payload,len(payload),seed))
        edits.node("requirement",statement=f"Direct XXH32 input {serial}",targets=[public],
                   inputs=[list(payload),wrap(seed)],expected_result=expected,retained=True)
    edits.commit(binary,graph)
    export_started = monotonic()
    checked, _ = graph_query(binary,graph,"verify",{"summary":True,"export_baseline_evidence":True})
    exported = monotonic() - export_started
    manifest = checked["baseline_evidence"]
    if len(manifest["passed"]) != number:
        raise ValueError("the independent fixture checks did not all pass")
    evidence = directory / "approved.json"
    evidence.write_text(json.dumps(manifest,separators=(",",":")))
    git(directory,"init","--quiet")
    git(directory,"add",graph.name,evidence.name)
    git(directory,"commit","--quiet","-m","Approve independent XXH32 cases")
    pin = git(directory,"rev-parse","HEAD").decode().strip()

    state = semantic_snapshot(graph)
    changes = [dict(op="begin",revision=state["revision"])]
    for identifier in manifest["passed"]:
        node = state["nodes"][str(identifier)]
        changes.append(dict(op="set_requirement_retained",id=identifier,retained=False))
        changes.append(dict(op="replace",id=identifier,node=dict(node,statement=f"Retain input number {identifier}")))
    changes.append(dict(op="commit"))
    submit(binary,graph,changes)
    snapshot = graph.read_bytes()
    request = dict(base_commit=pin,section="prior_summary",compare_baseline=True,example_scope="affected")
    durations = {"fresh":[],"recorded":[]}
    verdict = None
    for trial in range(repetitions):
        order = ("fresh","recorded") if trial % 2 == 0 else ("recorded","fresh")
        for mode in order:
            spec = request if mode == "fresh" else dict(request,baseline_evidence=evidence.name)
            started = monotonic()
            report, _ = graph_query(binary,graph,"review",spec)
            durations[mode].append(round(monotonic()-started,6))
            if mode == "recorded" and report.pop("baseline_evidence")["used"] != number:
                raise ValueError("approved evidence covered a different cohort")
            comparison = report["baseline_comparison"]
            if (report["shared_function_examples"] != number or comparison["passes_in_both"] != number
                    or sum(comparison.values()) != number or report["items"] or graph.read_bytes() != snapshot):
                raise ValueError("the review did not preserve the independent checks")
            digest = sha256(json.dumps(report,sort_keys=True).encode()).hexdigest()
            if verdict is None:
                verdict = digest
            elif verdict != digest:
                raise ValueError("different result for fresh and recorded review")
    return {"cases":number,"snapshot_bytes":len(snapshot),"evidence_bytes":evidence.stat().st_size,
            "export_seconds":round(exported,6),"seconds":durations,"review_sha256":verdict}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT / "target/release/mizume")
    parser.add_argument("--sizes",type=int,nargs="+",default=[200,1000,3000])
    parser.add_argument("--repetitions",type=int,default=3)
    args = parser.parse_args()
    if min(args.sizes) < 1 or args.repetitions < 1:
        parser.error("every cohort needs examples and observations")
    binary = args.binary.resolve()
    with tempfile.TemporaryDirectory(prefix="mizume-baseline-scaling-") as tmp:
        root = Path(tmp).resolve()
        hash32 = oracle(root,binary)
        for number in args.sizes:
            data = paired(root / str(number),binary,number,hash32,args.repetitions)
            print(json.dumps(data,sort_keys=True),flush=True)


if __name__ == "__main__":
    main()
