"""Check QOI output validity against an approved, separate predicate."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_public_record_proof import CHANNELS, build_graph, decoder, load_boundary, packed
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT


def add_predicate(binary, graph, record, fields):
    state = json.loads(graph.read_bytes())
    edit = GraphEdits(revision=state["revision"],next_id=state["next_id"])
    previous = edit.node("parameter",name="previous",ty=dict(record=record))
    instruction, = edit.parameters(["instruction"])
    result = edit.node("parameter",name="actual",ty=dict(record=record))

    def get(source, name):
        return edit.node("record_get",value=edit.read(source),field=fields[name])

    conditions = []
    for name in CHANNELS:
        low = edit.binary("less_than",edit.integer(-1),get(result,name))
        high = edit.binary("less_than",get(result,name),edit.integer(256))
        conditions.append(edit.binary("and",low,high))
    high_bits = edit.binary("logical_shift_right",get(previous,"alpha"),edit.integer(8))
    upper = edit.binary("rotate_left",high_bits,edit.integer(8))
    expected_alpha = edit.binary("subtract",get(previous,"alpha"),upper)
    predicate_result = edit.binary("equal",get(result,"alpha"),expected_alpha)
    for condition in conditions:
        predicate_result = edit.binary("and",condition,predicate_result)
    predicate = edit.node("function",name="valid_diff_result",params=[previous,instruction,result],returns="bool",
                          body=edit.node("block",statements=[]),result=predicate_result)
    edit.node("module",name="specification",functions=[predicate],exports=[predicate])
    checked(binary,graph,"apply",dict(revision=state["revision"],edits=edit.requests[1:]))
    approved = checkpoint(graph,"Approve byte ranges and unchanged alpha independently of the decoder")
    return predicate,approved


def run_case(binary, graph, oracle):
    record,fields,function,output,transformed,_ = build_graph(binary,graph,oracle)
    predicate, approved = add_predicate(binary,graph,record,fields)
    check = dict(section="postcondition",target=function,base_predicate=predicate,base_commit=approved)
    original = checked(binary,graph,"review",check)["postcondition"]
    if original != {"status":"satisfied"}:
        raise ValueError(original)

    rule = dict(kind="requirement",retained=True,statement="Keep byte-sized channels and the input alpha",
                targets=[function],postcondition=dict(commit=approved,predicate=predicate))
    protected = checked(binary,graph,"apply",dict(revision=2,verify=True,edits=[dict(op="insert",node=rule)]))
    [requirement] = protected["verified_postconditions"]

    red,alpha = fields["red"],fields["alpha"]
    swapped = dict(transformed)
    swapped[red],swapped[alpha] = swapped[alpha],swapped[red]
    fault = dict(op="replace",id=output,node=dict(kind="record_value",record=record,
                 fields=[dict(field=field,value=value) for field,value in swapped.items()]))
    saved = graph.read_bytes()
    revision = protected["revision"]
    reply, refused = call(binary,graph,"deliver",dict(revision=revision,edits=[fault],
                         artifact="dylib",output="violating.dylib"))
    [issue] = refused["diagnostics"]
    if (not reply["isError"] or issue["code"] != "postcondition_failed"
            or issue["postcondition"]["requirement"] != requirement
            or graph.read_bytes() != saved or (graph.parent/"violating.dylib").exists()):
        raise ValueError(refused)
    checked(binary,graph,"apply",dict(revision=revision,edits=[fault]))
    flawed = checkpoint(graph,"Record a prior decoder with the red-alpha fault")

    state = json.loads(graph.read_bytes())
    edit = GraphEdits(revision=state["revision"],next_id=state["next_id"])
    current = state["nodes"][str(predicate)]
    forever_true = edit.binary("or",edit.node("bool",value=True),current["result"])
    weaken = dict(op="replace",id=predicate,node=dict(current,result=forever_true))
    checked(binary,graph,"apply",dict(revision=state["revision"],edits=edit.requests[1:]+[weaken]))
    report = checked(binary,graph,"verify",dict(summary=True))
    equivalent = checked(binary,graph,"review",dict(section="equivalence",target=function,base_commit=flawed))
    rejected = checked(binary,graph,"review",check)["postcondition"]
    if (report["native_checks"] != 8 or report["failed"] or report["postconditions_summary"]["violated"] != 1
            or equivalent["equivalence"] != {"status":"equivalent"} or rejected["status"] != "violated"):
        raise ValueError((report,equivalent,rejected))

    prior,opcode = rejected["inputs"]
    rgba = [prior["fields"][str(fields[name])] for name in CHANNELS]
    actual = packed(rejected["result"],fields)
    original_output = oracle(*rgba,opcode)
    checked(binary,graph,"build",dict(artifact="dylib",output="control.dylib"))
    native = load_boundary(graph.parent/"control.dylib","apply_diff_word")
    if actual != native(*rgba,opcode) or (actual>>24) == (rgba[-1]&255):
        raise ValueError(rejected)
    return dict(valid_status=original["status"],legacy_equivalence=equivalent["equivalence"]["status"],
                approved_predicate_status=rejected["status"],saved_examples_that_passed=report["native_checks"],
                release_diagnostic=issue["code"],
                witness_rgba=[value&255 for value in rgba],witness_instruction=0x40|(opcode&63),
                independent_alpha=original_output>>24,actual_alpha=actual>>24)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-postcondition-") as work:
        root = Path(work).resolve()
        oracle,header = decoder(args.qoi.resolve(),root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            result = run_case(binary,root/"qoi.spg.json",oracle)
        print(json.dumps(dict(qoi=QOI_COMMIT,header_sha256=header,mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                              **result),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
