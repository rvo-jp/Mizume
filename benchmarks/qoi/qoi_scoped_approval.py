"""Check an approved transparency exception without relaxing any other inputs."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, original_graph, prepare_upstream_index
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.literal_repair_replay import call


ARGS = ["red", "green", "blue", "alpha"]


def predicate(edit, name, args, result):
    return edit.node("function", name=name, params=args, body=edit.node("block",statements=[]),
                     returns="bool", result=result)


def prepare(binary, graph, oracle, *, derive):
    target, _, structure = original_graph(binary,graph,oracle,fixtures=[])
    state = json.loads(graph.read_bytes())
    e = GraphEdits(state["revision"],state["next_id"])
    params = e.parameters(ARGS)
    is_zero = e.binary("equal",e.read(params[-1]),e.integer(0))
    exception = predicate(e,"transparent",params,is_zero)
    specification = e.node("module",name="rules",functions=[exception],exports=[exception])
    boundary = e.node("c_export",symbol="color_index",function=target,arity=4)
    for rgba in ((1,2,3,2),(0,0,0,7),(255,63,128,255),(1,0,2,63)):
        e.node("requirement", statement="The ordinary QOI color index stays compatible",
               targets=[boundary], retained=True, inputs=list(rgba), expected_result=oracle(*rgba))
    prepared = checked(binary,graph,"apply",dict(revision=state["revision"],edits=e.requests[1:]))
    state = json.loads(graph.read_bytes())

    e = GraphEdits(prepared["revision"],state["next_id"])
    arguments = e.parameters(ARGS)
    actual, = e.parameters(["result"])
    expected = e.node("call",function=target,args=[e.read(x) for x in arguments])
    allowed = e.node("call",function=exception,args=[e.read(x) for x in arguments])
    same = e.binary("equal",expected,e.read(actual))
    manual_rule = predicate(e, "keep_nontransparent", [*arguments, actual], e.binary("or", allowed, same))
    module = dict(kind="module", name="rules", functions=[exception,manual_rule], exports=[exception,manual_rule])
    edits = [*e.requests[1:], dict(op="replace", id=specification, node=module)]
    derived = dict(op="derive_compatibility_predicate", function=target, except_when=exception,
                   name="keep_nontransparent")
    created = checked(binary, graph, "apply",
                      dict(revision=prepared["revision"], edits=[derived] if derive else edits))
    rule = created["inserted"][0]["id"] if derive else manual_rule
    approved = checkpoint(graph, "Approve only alpha zero as a change to the color index")
    state = json.loads(graph.read_bytes())
    requirement = dict(kind="requirement", statement="Preserve the color index for every nontransparent input",
                       targets=[target], retained=True, postcondition=dict(commit=approved, predicate=rule))
    receipt = checked(binary, graph, "apply", dict(revision=state["revision"], verify=True,
                                                edits=[dict(op="insert", node=requirement)]))
    plan = checkpoint(graph, "Require the approved scoped condition at release")
    edit_cost = dict(manual_edits=len(edits), manual_bytes=len(json.dumps(edits, separators=(",", ":"))),
                     derived_edits=1, derived_bytes=len(json.dumps([derived], separators=(",", ":"))))
    return target, rule, exception, boundary, structure[-3:], plan, receipt["verified_postconditions"][0], edit_cost


def body_change(state, structure, allowed_values):
    body, alpha, effective = structure
    e = GraphEdits(state["revision"],state["next_id"])
    tests = [e.binary("equal",e.read(alpha),e.integer(value)) for value in allowed_values]
    guard = tests[0] if len(tests) == 1 else e.binary("or",*tests)
    flow = e.node("set",binding=effective,value=e.integer(255))
    choose = e.node("if",condition=guard,then_block=e.node("block",statements=[flow]),
                    else_block=e.node("block",statements=[]))
    return [*e.requests[1:],dict(op="replace",id=body,node=dict(kind="block",statements=[effective,choose]))]


def native_observations(library, oracle):
    native = native_function(ctypes.CDLL(str(library)), "color_index")
    count = changed = 0
    for rgba in product((0,1,7,255),repeat=4):
        expected = oracle(*rgba[:3],255) if rgba[-1] == 0 else oracle(*rgba)
        if native(*rgba) != expected:
            raise ValueError(("the approved transparency behavior differs",rgba,expected))
        count += 1
        changed += expected != oracle(*rgba)
    return count, changed


def trial(binary, graph, oracle, *, derive):
    target, rule, exception, boundary, structure, approved, requirement, edit_cost = prepare(
        binary, graph, oracle, derive=derive)
    state = json.loads(graph.read_bytes())
    valid = body_change(state,structure,[0])
    fixture = dict(op="insert",node=dict(kind="requirement",retained=True,
        statement="Normalize transparent pixels to full opacity for the alternate index",
        targets=[boundary],inputs=[0,7,0,0],expected_result=oracle(0,7,0,255)))
    release = checked(binary,graph,"deliver",dict(revision=state["revision"],edits=[*valid,fixture],
                      artifact="dylib",output="allowed.dylib",plan_from=approved))
    if release["artifact"]["status"] != "published" or release["verified_postconditions"] != [requirement]:
        raise ValueError(("the approved exception did not publish",release))
    cases, intended = native_observations(graph.parent/"allowed.dylib",oracle)

    before = graph.read_bytes()
    state = json.loads(before)
    # The previous branch remains in the graph; widen its condition in place.
    body, alpha, _ = structure
    _, branch = state["nodes"][str(body)]["statements"]
    condition = state["nodes"][str(branch)]["condition"]
    old = state["nodes"][str(condition)]
    e = GraphEdits(state["revision"],state["next_id"])
    one = e.integer(1)
    duplicate = e.node(**old)
    one_case = e.binary("equal",e.read(alpha),one)
    widened = dict(op="replace",id=condition,node=dict(kind="binary",op="or",left=duplicate,right=one_case))
    # Attempt to weaken the worktree exception while keeping the approved Git reference.
    live_condition = state["nodes"][str(exception)]["result"]
    live_input = e.node(**state["nodes"][str(live_condition)])
    always = e.node("bool", value=True)
    weaken = dict(op="replace", id=live_condition,
                  node=dict(kind="binary", op="or", left=always, right=live_input))
    bad = [*e.requests[1:], widened, weaken]
    reply, refused = call(binary,graph,"deliver",dict(revision=state["revision"],edits=bad,
                          artifact="dylib",output="overbroad.dylib",plan_from=approved))
    issue, = refused["diagnostics"]
    witness = issue.get("postcondition", {})
    if (not reply["isError"] or issue["code"] != "postcondition_failed" or witness["inputs"][-1] != 1
            or graph.read_bytes() != before or (graph.parent/"overbroad.dylib").exists()):
        raise ValueError(("out-of-scope change was not rejected",refused))
    rgba = [value&255 for value in witness["inputs"]]
    expected = oracle(*rgba)
    if witness["result"] == expected or witness["result"] != oracle(*rgba[:3],255):
        raise ValueError(("independent QOI implementation did not confirm the witness",witness))
    return dict(function=target, predicate=rule, independent_observations=cases, approved_differences=intended,
                witness=witness, original_result=expected, live_guard_weakened=True,
                approved_examples=4, **edit_cost)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-qoi-scoped-") as temporary:
        root = Path(temporary).resolve()
        oracle, header = prepare_upstream_index(args.qoi.resolve(),root)
        binary = args.binary.resolve()
        results = {}
        with patch.dict(os.environ, {"MIZUME_Z3": str(args.z3.resolve())}):
            for name in ("manual", "derived"):
                directory = root / name
                directory.mkdir()
                results[name] = trial(binary, directory / "qoi.spg.json", oracle, derive=name == "derived")
        comparable = ("independent_observations", "approved_differences", "live_guard_weakened",
                      "approved_examples", "manual_edits", "manual_bytes", "derived_edits", "derived_bytes")
        if any(results["manual"][key] != results["derived"][key] for key in comparable):
            raise ValueError(("the two constructions disagree", results))
        shared = {key: results["derived"][key] for key in comparable}
        print(json.dumps(dict(qoi=QOI_COMMIT, header_sha256=header,
                              mizume_sha256=sha256(binary.read_bytes()).hexdigest(), **shared,
                              comparisons={name: {key: value for key, value in case.items() if key not in shared}
                                           for name, case in results.items()}),
                         indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
