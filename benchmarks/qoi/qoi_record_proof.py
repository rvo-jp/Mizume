"""Prove that the QOI color-index API survives a typed record migration."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, original_graph, prepare_upstream_index

FIXTURES = [(0, 0, 0, 0), (255, 3, 7, 255), (128, 255, 7, 128), (1, 7, 128, 1)]


def checked(binary, graph, tool, args):
    reply, result = call(binary, graph, tool, args)
    if reply["isError"]:
        raise ValueError(result)
    return result


def changes_to_input(graph, export, fields):
    nodes = json.loads(graph.read_bytes())["nodes"]
    forward = nodes[str(nodes[str(export)]["result"])]
    [argument] = forward["args"]
    original = nodes[str(argument)]
    red, alpha = fields["red"], fields["alpha"]
    values = {item["field"]:item["value"] for item in original["fields"]}
    values[red], values[alpha] = values[alpha], values[red]
    swapped = [dict(field=item["field"],value=values[item["field"]]) for item in original["fields"]]
    return dict(op="replace",id=argument,node=dict(original,fields=swapped))


def run_case(binary, graph, upstream):
    function, baseline, _ = original_graph(binary, graph, upstream, FIXTURES)
    state = json.loads(graph.read_bytes())
    edits = GraphEdits(revision=state["revision"],next_id=state["next_id"])
    fields = {name:edits.node("record_field",name=name,ty="i32") for name in ("alpha","green","red","blue")}
    pixel = edits.node("record_type",name="Pixel",fields=list(fields.values()))
    c_entry = edits.node("c_export",function=function,symbol="color_index",arity=4)
    obligation = edits.node("requirement",statement="Keep the original RGBA index",targets=[function],
                            retained=True,preserve_result_from=baseline)
    for rgba in FIXTURES:
        edits.node("requirement",statement="Keep the same C entry result",targets=[c_entry],
                   retained=True,inputs=list(rgba),expected_result=upstream(*rgba))
    checked(binary,graph,"apply",dict(revision=1,verify=True,edits=edits.requests[1:]))
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m","Approve the published C color index and its result obligation")
    published = git(graph.parent,"rev-parse","HEAD").decode().strip()

    pack = dict(op="pack_parameters",function=dict(module="qoi",name="color_index"),variant="color_index_from_pixel",
                name="pixel",pack=dict(start=0,record=pixel),caller_modules=["qoi"],inherit_examples=True)
    release = checked(binary,graph,"deliver",dict(revision=2,edits=[pack],artifact="dylib",
                                                  output="packed.dylib",preserve_from=published))
    if release["artifact"]["status"] != "published" or release["verified_result_equivalence"] != [obligation]:
        raise ValueError(release)
    observations = list(product((0,7,128,255),repeat=4))
    migrated = native_function(ctypes.CDLL(str(graph.parent/"packed.dylib")),"color_index")
    if any(migrated(*args) != upstream(*args) for args in observations):
        raise ValueError("the formerly scalar C entry changed after the record migration")

    frozen = graph.read_bytes()
    wrong = changes_to_input(graph,function,fields)
    checked(binary,graph,"apply",dict(revision=3,edits=[wrong]))
    verify = checked(binary,graph,"verify",{})
    cases = verify["function_checks"]
    if len(cases) != len(release["verified_requirements"]) or not all(row["passed"] for row in cases):
        raise ValueError("the small native test suite must miss the swapped fields")
    [witness] = verify["result_equivalence"]
    if witness["status"] != "different":
        raise ValueError(witness)
    rgba = [value & 0xff for value in witness["inputs"]]
    red, green, blue, alpha = rgba
    if (witness["baseline_result"],witness["candidate_result"]) != (upstream(*rgba),upstream(alpha,green,blue,red)):
        raise ValueError("the witness differs from the upstream calculation")
    checked(binary,graph,"build",dict(artifact="dylib",output="temporary-control.dylib"))
    control = native_function(ctypes.CDLL(str(graph.parent/"temporary-control.dylib")),"color_index")
    disagreements = sum(control(*args) != upstream(*args) for args in observations)
    if disagreements == 0:
        raise ValueError("the independent C consumer did not expose the swapped fields")
    graph.write_bytes(frozen)
    reply, refused = call(binary,graph,"deliver",dict(revision=3,edits=[wrong],artifact="dylib",
                                                      output="wrong.dylib",preserve_from=published))
    [diagnostic] = refused["diagnostics"]
    if (not reply["isError"] or diagnostic["code"] != "result_equivalence_failed"
            or graph.read_bytes() != frozen or (graph.parent/"wrong.dylib").exists()):
        raise ValueError(refused)
    return dict(native_examples=len(cases),candidate_c_inputs=len(observations),
                wrong_c_disagreements=disagreements,publication_edits=1,proof_requirement=obligation,
                wrong_publication_diagnostic=diagnostic["code"],witness=rgba,
                old_result=witness["baseline_result"],wrong_result=witness["candidate_result"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-record-proof-") as tmp:
        root = Path(tmp).resolve()
        upstream, header = prepare_upstream_index(args.qoi.resolve(),root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            evidence = run_case(binary,root/"qoi.spg.json",upstream)
        print(json.dumps(dict(mizume_sha256=sha256(binary.read_bytes()).hexdigest(),qoi=QOI_COMMIT,
                              header_sha256=header,**evidence),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
