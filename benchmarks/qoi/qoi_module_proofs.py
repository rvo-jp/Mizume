"""Retain the results of a whole module across a 200-caller QOI parameter migration."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, original_graph, prepare_upstream_index

SAMPLES = [(0,0,0,0),(255,3,7,255),(128,255,7,128),(1,7,128,1)]
RGBA = list(product((0,7),repeat=4))


def checkpoint(graph, message):
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m",message)
    return git(graph.parent,"rev-parse","HEAD").decode().strip()


def set_up(binary, graph, upstream, callers):
    old, _, _ = original_graph(binary,graph,upstream,SAMPLES)
    state = json.loads(graph.read_bytes())
    edit = GraphEdits(revision=state["revision"],next_id=state["next_id"])
    indexes = []
    calls = []
    boundaries = []
    for number in range(callers):
        params = edit.parameters(("red","green","blue","alpha"))
        client = edit.node("call",function=old,args=[edit.read(p) for p in params])
        calls.append(client)
        result = edit.binary("add",client,edit.integer(number))
        name = f"client_{number}"
        function = edit.function(name,params,result)
        indexes.append(function)
        boundary = edit.node("c_export",function=function,symbol=name,arity=4)
        boundaries.append(boundary)
    scope = edit.node("module",name="clients",functions=indexes,exports=indexes)
    fields = {name:edit.node("record_field",name=name,ty="i32") for name in ("alpha","green","red","blue")}
    record = edit.node("record_type",name="Pixel",fields=list(fields.values()))
    for rgba in SAMPLES:
        edit.node("requirement",statement="Keep the first published C entry",targets=[boundaries[0]],retained=True,
                  inputs=list(rgba),expected_result=upstream(*rgba))
    edit.commit(binary,graph)
    approved = checkpoint(graph,"Approve the original public color-index consumers")
    accepted = checked(binary,graph,"apply",dict(revision=2,edits=[dict(op="insert",node=dict(kind="requirement",
        statement="Keep all the approved clients' color indices",targets=[scope],retained=True,
        preserve_result_from=approved))]))
    requirement = accepted["inserted"][0]["id"]
    released = checkpoint(graph,"Retain the module's approved result obligation")
    return old,scope,indexes,calls,fields,record,requirement,released


def fault(graph, call, fields):
    nodes = json.loads(graph.read_bytes())["nodes"]
    [record] = nodes[str(call)]["args"]
    source = nodes[str(record)]
    values = {field["field"]:field["value"] for field in source["fields"]}
    red, alpha = fields["red"], fields["alpha"]
    values[red], values[alpha] = values[alpha], values[red]
    corrected = [dict(field=field["field"],value=values[field["field"]]) for field in source["fields"]]
    return dict(op="replace",id=record,node=dict(source,fields=corrected))


def run_case(binary, graph, upstream, callers):
    old,scope,functions,calls,fields,record,requirement,released = set_up(binary,graph,upstream,callers)
    pack = dict(op="pack_parameters",function=old,variant="color_index_from_pixel",name="pixel",
                caller_modules=[scope],pack=dict(start=0,record=record))
    request = dict(revision=3,edits=[pack],artifact="dylib",output="packed.dylib",preserve_from=released,
                   receipt="summary")
    started = monotonic()
    approved = checked(binary,graph,"deliver",request)
    approval_seconds = monotonic() - started
    if (approved["artifact"]["status"] != "published" or approved["verified_result_equivalence_count"] != 1
            or approved["refactorings"][0]["updated_calls"] != callers):
        raise ValueError(approved)
    library = ctypes.CDLL(str(graph.parent/"packed.dylib"))
    for number in range(callers):
        consumer = native_function(library,f"client_{number}")
        if any(consumer(*values) != upstream(*values)+number for values in RGBA):
            raise ValueError(("wrong migrated outcome",number))
    healthy = checked(binary,graph,"verify",dict(summary=True))["result_equivalence_summary"]
    if healthy["total"] != callers or healthy["equivalent"] != callers:
        raise ValueError(healthy)

    offender = (callers * 7) // 10
    saved = graph.read_bytes()
    incorrect = fault(graph,calls[offender],fields)
    started = monotonic()
    reply, refused = call(binary,graph,"deliver",dict(request,revision=4,edits=[incorrect],output="wrong.dylib"))
    refusal_seconds = monotonic() - started
    [diagnostic] = refused["diagnostics"]
    detail = diagnostic["result_equivalence"]
    if (not reply["isError"] or diagnostic["code"] != "result_equivalence_failed"
            or detail["function"] != functions[offender] or detail["module"] != scope
            or detail["requirement"] != requirement or (graph.parent/"wrong.dylib").exists()
            or graph.read_bytes() != saved):
        raise ValueError(refused)
    rgba = [value & 0xff for value in detail["inputs"]]
    red,green,blue,alpha = rgba
    actual = detail["candidate_result"]
    if detail["baseline_result"] != upstream(*rgba)+offender or actual != upstream(alpha,green,blue,red)+offender:
        raise ValueError(detail)
    checked(binary,graph,"apply",dict(revision=4,edits=[incorrect]))
    control = checked(binary,graph,"verify",dict(summary=True))
    changed = control["result_equivalence_summary"]
    if control["failed"] != 0 or changed["equivalent"] != callers-1 or changed["different"] != 1 or changed["unresolved"]:
        raise ValueError(control)
    checked(binary,graph,"build",dict(artifact="dylib",output="control.dylib"))
    broken = ctypes.CDLL(str(graph.parent/"control.dylib"))
    different_callers = []
    different_inputs = 0
    for number in range(callers):
        consumer = native_function(broken,f"client_{number}")
        disagreements = sum(consumer(*values) != upstream(*values)+number for values in RGBA)
        if disagreements:
            different_callers.append(number)
            different_inputs += disagreements
    if different_callers != [offender] or different_inputs != len(RGBA)//2:
        raise ValueError((different_callers,different_inputs))
    return dict(callers=callers,proof_requirements=1,confirmed_functions=healthy["equivalent"],
                request_argument_bytes=len(json.dumps(request,separators=(",",":")).encode()),
                verified_native_examples=approved["verified_requirements_count"],native_c_observations=len(RGBA)*callers,
                faulty_caller=offender,witness=rgba,old_result=detail["baseline_result"],wrong_result=actual,
                native_examples_passed_in_fault=control["native_checks"],independent_fault_disagreements=different_inputs,
                publication_seconds=round(approval_seconds,6),refusal_seconds=round(refusal_seconds,6))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    parser.add_argument("--callers",type=int,default=200)
    args = parser.parse_args()
    if args.callers < 1:
        parser.error("callers must be positive")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-module-proof-") as work:
        root = Path(work).resolve()
        oracle, header = prepare_upstream_index(args.qoi.resolve(),root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            result = run_case(binary,root/"qoi.spg.json",oracle,args.callers)
        evidence = dict(qoi=QOI_COMMIT,header_sha256=header,mizume_sha256=sha256(binary.read_bytes()).hexdigest(),**result)
        print(json.dumps(evidence,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
