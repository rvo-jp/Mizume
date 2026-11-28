"""Repair swapped QOI arguments from a tracked release without reverting other edits."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.support import GraphEdits, ROOT
from benchmarks.compatibility.qoi.qoi_module_proofs import RGBA, checkpoint, fault, set_up
from benchmarks.compatibility.qoi.qoi_record_proof import checked
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, prepare_upstream_index


def independent_observations(path, oracle, callers):
    library = ctypes.CDLL(str(path))
    errors = {}
    for index in range(callers):
        client = native_function(library,f"client_{index}")
        changed = sum(client(*rgba) != oracle(*rgba) + index for rgba in RGBA)
        if changed:
            errors[index] = changed
    return library, errors


def run_case(binary, graph, oracle, callers, failures):
    old,scope,functions,calls,fields,record,requirement,prepack = set_up(binary,graph,oracle,callers)
    pack = dict(op="pack_parameters",function=old,variant="color_index_from_pixel",name="pixel",
                caller_modules=[scope],pack=dict(start=0,record=record))
    publication = dict(artifact="dylib",receipt="summary")
    release = checked(binary,graph,"deliver",dict(publication,revision=3,edits=[pack],
                                                  output="before.dylib",preserve_from=prepack))
    if release["artifact"]["status"] != "published" or release["refactorings"][0]["updated_calls"] != callers:
        raise ValueError(release)
    run([binary,"track-ids",graph],check=True,capture_output=True,text=True)
    approved = checkpoint(graph,"Approve the tracked record migration")
    clean = json.loads(graph.read_bytes())
    nodes = clean["nodes"]
    affected = [1+index*(callers-1)//failures for index in range(failures)]
    swaps = [fault(graph,calls[index],fields) for index in affected]

    # A behavior-preserving implementation edit in the same affected function.
    changed_root = nodes[str(functions[affected[0]])]["result"]
    result = nodes[str(changed_root)]
    reordered = dict(result,left=result["right"],right=result["left"])
    independent = dict(op="replace",id=changed_root,node=reordered)

    # A newly added C function and its product requirement do not belong to the old scope.
    later = GraphEdits(revision=clean["revision"],next_id=clean["next_id"])
    added = later.function("format_version",[],later.integer(51))
    later.node("module",name="format",functions=[added],exports=[added])
    export = later.node("c_export",function=added,symbol="format_version",arity=0)
    later.node("requirement",statement="Publish version 51",targets=[export],expected_result=51,retained=True)
    wrong = checked(binary,graph,"apply",dict(revision=clean["revision"],
        edits=swaps+[independent]+later.requests[1:]))
    summary = checked(binary,graph,"verify",dict(summary=True))
    proofs = summary["result_equivalence_summary"]
    if summary["failed"] or proofs["different"] != failures or proofs["equivalent"] != callers-failures:
        raise ValueError(summary)
    checked(binary,graph,"build",dict(artifact="dylib",output="fault-control.dylib"))
    _, disagreements = independent_observations(graph.parent/"fault-control.dylib",oracle,callers)
    if disagreements != dict.fromkeys(affected,len(RGBA)//2):
        raise ValueError(disagreements)

    repair = dict(op="restore_result_fields",requirement=requirement,reference_commit=approved)
    request = dict(publication,revision=wrong["revision"],edits=[repair],output="after.dylib",preserve_from=approved)
    started = monotonic()
    result = checked(binary,graph,"deliver",request)
    elapsed = monotonic() - started
    receipt = result["result_field_repair"]
    if (result["artifact"]["status"] != "published" or result["verified_result_equivalence_count"] != 1
            or receipt["repaired_functions"] != failures or receipt["repaired_records"] != failures):
        raise ValueError(result)
    repaired, errors = independent_observations(graph.parent/"after.dylib",oracle,callers)
    version = repaired.format_version
    version.argtypes = []
    version.restype = ctypes.c_int32
    if errors or version() != 51:
        raise ValueError(("incorrect repaired C results",errors))
    state = json.loads(graph.read_bytes())["nodes"]
    if state[str(changed_root)] != reordered or str(added) not in state:
        raise ValueError("recovery removed an independent edit")
    for swap in swaps:
        old = nodes[str(swap["id"])]
        new = state[str(swap["id"])]
        before = {entry["field"]:entry["value"] for entry in old["fields"]}
        after = {entry["field"]:entry["value"] for entry in new["fields"]}
        if before != after:
            raise ValueError(("record field association not restored",swap["id"]))
    return dict(callers=callers, faulted_callers=failures, independent_fault_disagreements=sum(disagreements.values()),
                native_conditions_in_fault=summary["native_checks"], repaired_c_observations=len(RGBA)*callers,
                preserved_independent_changes=2, publication_seconds=round(elapsed,6),
                request_argument_bytes=len(json.dumps(request,separators=(",",":")).encode()))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    parser.add_argument("--callers",type=int,default=200)
    parser.add_argument("--faults",type=int,default=8)
    args = parser.parse_args()
    if not 0 < args.faults < args.callers:
        parser.error("faults must be positive and smaller than callers")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-field-repair-") as work:
        root = Path(work).resolve()
        oracle, header = prepare_upstream_index(args.qoi.resolve(),root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            result = run_case(binary,root/"qoi.spg.json",oracle,args.callers,args.faults)
        evidence = dict(qoi=QOI_COMMIT,header_sha256=header,mizume_sha256=sha256(binary.read_bytes()).hexdigest(),**result)
        print(json.dumps(evidence,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
