"""Ask one new question about two XXH32 repairs using a saved buffer and a changed seed."""
from argparse import ArgumentParser
from base64 import b64decode
from collections import Counter
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from api_migration import GraphEdits, ROOT
from branch_merge_trials import PROJECT, commit, fixture_example
from history_recovery_trials import git
from integrated_maintenance import build_library
from literal_repair_replay import call
from native_example_batch_trials import workload
from xxhash_contracts import fixture_bytes, reference_data
from xxhash_examples import check, oracle_examples
from xxhash_migration import wrap

SYMBOL = "XXH32_profile_seed"


def apply(binary, path, edits, *, verify=False):
    revision = json.loads(path.read_bytes())["revision"]
    response, result = call(binary,path,"apply",dict(revision=revision,verify=verify,edits=edits))
    if response["isError"]:
        raise ValueError(result)
    return result


def prepare(binary, directory):
    path, _ = workload(directory,binary,480)
    state = json.loads(path.read_bytes())
    delegate, = [n for n in state["nodes"].values() if n.get("symbol")=="XXH32"]
    e = GraphEdits(state["revision"],state["next_id"])
    data = e.node("parameter",name="data",ty="byte_view")
    seed = e.node("parameter",name="seed",ty="i32")
    left,right = e.integer(0),e.integer(0)
    a = e.node("let",name="a",ty="i32",value=left)
    b = e.node("let",name="b",ty="i32",value=right)
    offset = e.node("let",name="offset",ty="i32",value=e.binary("multiply",e.read(a),e.read(b)))
    is_one = e.binary("equal",e.read(seed),e.integer(1))
    override = e.node("set",binding=offset,value=e.read(a))
    choose = e.node("if",condition=is_one,then_block=e.node("block",statements=[override]),
                    else_block=e.node("block",statements=[]))
    base = e.node("call",function=delegate["function"],args=[e.read(data),e.read(seed)])
    function = e.node("function",name="profile_seed",params=[data,seed],returns="i32",
                      body=e.node("block",statements=[a,b,offset,choose]),
                      result=e.binary("add",base,e.read(offset)))
    e.node("module",name="profile_seed",functions=[function],exports=[function])
    e.node("c_export",symbol=SYMBOL,function=function,signature=delegate["signature"])
    source,expected = fixture_example(path,0)
    old_case = dict(op="derive_example",from_requirement=source,function=function,
                    inputs=[dict(from_input=0),0],expected_result=expected,
                    statement="The disabled profile keeps the original hash at seed zero",retained=True)
    added = apply(binary,path,[*e.requests[1:],old_case],verify=True)
    original = added["inserted"][-1]["id"]
    return path,(left,right),original,len(added["verified_requirements"])


def grade(image, oracle):
    rows = check(image,oracle_examples(oracle,fixture_bytes,{"XXH32_record":1,"XXH32_unseeded":0}))
    profile = getattr(ctypes.CDLL(str(image.resolve())),SYMBOL)
    profile.argtypes = (ctypes.c_void_p,ctypes.c_size_t,ctypes.c_uint32)
    profile.restype = ctypes.c_uint32
    payloads = {}
    for (length,offset,seed),expected in oracle.items():
        key = (length,offset)
        if key not in payloads:
            payloads[key] = bytes(fixture_bytes(length,offset))
        rows.append(dict(symbol=SYMBOL,passed=wrap(profile(payloads[key],length,seed))==expected))
    if not all(row["passed"] for row in rows):
        raise ValueError(Counter(row["symbol"] for row in rows if not row["passed"]))
    return dict(Counter(row["symbol"] for row in rows))


def investigate(binary, baseline, work):
    path,toggles,source,old_count = prepare(binary,work/"project")
    git(path.parent,"init","-b","main","--quiet")
    reference = commit(path.parent,"Known good with one profile input",PROJECT)
    fault = apply(binary,path,[dict(op="replace",id=id,node=dict(kind="i32",value=1)) for id in toggles])
    commit(path.parent,"Break the profile in two places",PROJECT)
    broken = path.read_bytes()
    state = json.loads(broken)
    ref, = state["byte_fixtures"]["requirements"][str(source)]
    data = b64decode(state["byte_fixtures"]["content"][ref["sha256"]],validate=True)
    assert ref["index"]==0 and len(data)==1024*1024 and sha256(data).hexdigest()==ref["sha256"]
    oracle,_ = reference_data()
    offset, = [offset for length,offset,seed in oracle if length==len(data) and seed==1
               and bytes(fixture_bytes(length,offset))==data]
    expected = oracle[len(data),offset,1]

    request = dict(revision=fault["revision"])
    old_reply, old = call(baseline,path,"recover",request)
    reply, question = call(binary,path,"recover",request)
    if (not old_reply["isError"] or not reply["isError"] or path.read_bytes()!=broken
            or any("distinguishing_example" in d for d in old["diagnostics"])):
        raise ValueError((old,question))
    diagnostics = question["diagnostics"]
    if [d["node"] for d in diagnostics]!=list(toggles):
        raise ValueError(question)
    argument = dict(position=1,value=1)
    for diagnosis,result in zip(diagnostics,(expected,wrap(expected+1)),strict=True):
        observation = diagnosis["distinguishing_example"]
        if (diagnosis["code"]!="ambiguous_snapshot_repair" or diagnosis["recovery_reference"]!=reference
                or observation["with_argument"]!=argument or observation["from_requirement"]!=source
                or observation["revision"]!=fault["revision"]
                or observation["observed"]!=result or "inputs" in observation):
            raise ValueError(question)
    example = dict(from_requirement=source,with_argument=argument,expected_result=expected,
                   statement="The disabled profile keeps the original hash at seed one")
    answer = dict(**request,retain_example=dict(reference_commit=reference,example=example))
    reply,receipt = call(binary,path,"recover",answer)
    if reply["isError"]:
        raise ValueError(receipt)
    repair = receipt["snapshot_repair"]
    new = str(repair["retained_example"])
    saved = json.loads(path.read_bytes())
    changed = [int(id) for id,node in state["nodes"].items() if saved["nodes"].get(id)!=node]
    if (repair["node"]!=toggles[0] or len(receipt["verified_requirements"])!=old_count+1
            or changed!=[toggles[0]] or not saved["nodes"][new]["retained"]
            or saved["nodes"][new]["inputs"]!=[1]
            or saved["byte_fixtures"]["requirements"][new]!=[ref]):
        raise ValueError("recovery failed to retain the same buffer and change only the selected expression")
    image = build_library("coctra",path.parent,work/"native",binary)
    encoded = lambda value: len(json.dumps(value,separators=(",",":")).encode())
    return dict(buffer_bytes=len(data),buffer_sha256=ref["sha256"],baseline_question=old,
                question=question,answer=answer,question_bytes=encoded(question),answer_bytes=encoded(answer),
                repair=repair,verified=len(receipt["verified_requirements"]),external=grade(image,oracle))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/coctra")
    parser.add_argument("--baseline",type=Path,required=True,help="Prior recovery binary, d2b4a02")
    args = parser.parse_args()
    binary,baseline = args.binary.resolve(),args.baseline.resolve()
    with TemporaryDirectory() as directory:
        result = investigate(binary,baseline,Path(directory))
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                              baseline_sha256=sha256(baseline.read_bytes()).hexdigest(),**result),indent=2))


if __name__=="__main__":
    main()
