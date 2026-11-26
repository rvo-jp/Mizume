"""Use the approved QOI color index to choose a typed function for an empty public entry."""

from argparse import ArgumentParser
from hashlib import sha256
import ctypes
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, original_graph, prepare_upstream_index


def alternatives(binary, graph, function, variant):
    snapshot = json.loads(graph.read_text())
    nodes = snapshot["nodes"]
    module, = [int(key) for key, node in nodes.items() if node["kind"] == "module"]
    helper, = [int(key) for key, node in nodes.items() if node.get("name") == "sum"]
    original = dict(nodes[str(function)])
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    same = edits.node(**dict(original, name="same_index"))
    arguments = edits.parameters(("red", "green", "blue", "alpha"))
    red, green, blue, alpha = arguments
    selected = edits.node("let", name="alpha_value", ty="i32", value=edits.read(alpha))
    is_zero = edits.binary("equal", edits.read(alpha), edits.integer(0))
    alternative = edits.node("set", binding=selected, value=edits.integer(255))
    branch = edits.node("if", condition=is_zero, then_block=edits.node("block", statements=[alternative]),
                        else_block=edits.node("block", statements=[]))
    subtotal = edits.node("call", function=helper, args=[edits.read(p) for p in (red,green,blue,selected)])
    hashed = edits.node("let", name="hash", ty="i32", value=subtotal)
    shifted = edits.binary("logical_shift_right", edits.read(hashed), edits.integer(6))
    mask = edits.binary("multiply", shifted, edits.integer(64))
    index = edits.binary("subtract", edits.read(hashed), mask)
    differing = edits.node("function", name="zero_as_opaque", params=arguments, returns="i32",
                           body=edits.node("block",statements=[selected,branch,hashed]), result=index)
    exports = [same, differing]
    functions = [helper, same, differing]
    if variant == "multiple":
        args = edits.parameters(("red","green","blue","alpha"))
        wrapper = edits.node("call",function=same,args=[edits.read(parameter) for parameter in args])
        second = edits.function("same_index_again",args,wrapper)
        exports.append(second)
        functions.append(second)
    library = edits.node("module",name="alternatives",functions=functions,exports=exports)
    new_arguments = edits.parameters(("red","green","blue","alpha"))
    new_body = edits.node("block",statements=[])
    hole = edits.node("hole",ty="i32")
    edits.requests.append(dict(op="replace",id=module,node=dict(nodes[str(module)],functions=[function])))
    edits.requests.append(dict(op="replace",id=function,node=dict(original,params=new_arguments,body=new_body,result=hole)))
    edits.node("c_export",function=function,symbol="color_index",arity=4)
    report, result = call(binary,graph,"apply",dict(revision=snapshot["revision"],edits=edits.requests[1:]))
    if report["isError"]:
        raise ValueError(result)
    return library,same,differing


def run_case(binary, graph, oracle, variant):
    function, reference, _ = original_graph(binary,graph,oracle)
    library, expected, regression = alternatives(binary,graph,function,variant)
    edits = [dict(op="complete_call",function=function,library=library)]
    request = dict(revision=2,edits=edits)
    before = graph.read_bytes()
    started = monotonic()
    reply, ambiguous = call(binary,graph,"apply",request)
    control_seconds = round(monotonic() - started, 6)
    if not reply["isError"] or ambiguous["diagnostics"][0]["code"] != "ambiguous_synthesis" or graph.read_bytes() != before:
        raise ValueError(ambiguous)
    evidence = ambiguous["diagnostics"][0]["call_synthesis"]
    if {expected,regression} - set(evidence["passing"]):
        raise ValueError(evidence)
    condition = dict(kind="requirement",retained=True,statement="Retain all color indices of the approved revision",
                     targets=[function],preserve_result_from=reference)
    reply, applied = call(binary,graph,"apply",dict(revision=2,edits=[dict(op="insert",node=condition)]))
    if reply["isError"]:
        raise ValueError(applied)
    proof_prepared = graph.read_bytes()
    started = monotonic()
    reply, proven = call(binary,graph,"apply",dict(request,revision=3))
    elapsed = monotonic() - started
    if variant == "multiple":
        if (not reply["isError"] or proven["diagnostics"][0]["code"] != "ambiguous_synthesis"
                or graph.read_bytes() != proof_prepared):
            raise ValueError(proven)
        passed = proven["diagnostics"][0]["call_synthesis"]["passing"]
        if len(passed) != 2 or expected not in passed or regression in passed:
            raise ValueError(proven)
        return dict(status="judgment_needed",valid_options=len(passed),seconds=round(elapsed,6),
                    native_only_seconds=control_seconds)
    if reply["isError"] or proven["completed_call"]["callee"] != expected:
        raise ValueError(proven)
    req, = proven["verified_result_equivalence"]
    reply, output = call(binary,graph,"build",dict(artifact="dylib",output="index.dylib"))
    if reply["isError"]:
        raise ValueError(output)
    candidate = native_function(ctypes.CDLL(str(graph.parent/"index.dylib")), "color_index")
    pixels = list(product((0,7,128,255),repeat=4))
    if any(candidate(*rgba) != oracle(*rgba) for rgba in pixels):
        raise ValueError("generated entry differed from the upstream color index")
    return dict(status="selected",proof_requirement=req,disqualified=regression,
                native_examples=len(proven["verified_requirements"]),independent_c_inputs=len(pixels),
                prior_passing=evidence["passing"],seconds=round(elapsed,6),native_only_seconds=control_seconds,
                completion=proven["completed_call"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-synthesis-") as directory:
        work = Path(directory).resolve()
        oracle, header_digest = prepare_upstream_index(args.qoi.resolve(), work)
        results = {}
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            for variant in ("unique","multiple"):
                project = work/variant
                project.mkdir()
                results[variant] = run_case(binary,project/"qoi.spg.json",oracle,variant)
        print(json.dumps(dict(mizume_sha256=sha256(binary.read_bytes()).hexdigest(),qoi=QOI_COMMIT,
                              header_sha256=header_digest,results=results),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
