"""Resolve ambiguous XXH32 restorations using one historical fixture by ID."""
from argparse import ArgumentParser
from base64 import b64decode
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.branch_merge_trials import PROJECT, commit, fixture_example
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_examples import check, oracle_examples
from benchmarks.xxhash.xxhash_migration import wrap

SYMBOL = "XXH32_historical_profile"


def prepare(binary, directory, both_required=False):
    path, _ = workload(directory,binary,480)
    seed = json.loads(path.read_bytes())
    delegate, = [n for n in seed["nodes"].values() if n.get("symbol") == "XXH32_record"]
    e = GraphEdits(seed["revision"],seed["next_id"])
    param = e.node("parameter",name="data",ty="byte_view")
    toggle_a,toggle_b = e.integer(0),e.integer(0)
    a = e.node("let",name="a",ty="i32",value=toggle_a)
    b = e.node("let",name="b",ty="i32",value=toggle_b)
    offset = e.node("let",name="offset",ty="i32",value=e.integer(0))
    length = e.node("view_len",view=e.read(param))
    small = e.binary("size_less_than",length,e.node("size",value=4))
    for_short = e.read(a) if both_required else e.binary("multiply",e.read(a),e.read(b))
    apply_short = e.node("set",binding=offset,value=for_short)
    apply_long = e.node("set",binding=offset,value=e.read(b if both_required else a))
    adjust = e.node("if",condition=small,then_block=e.node("block",statements=[apply_short]),
                    else_block=e.node("block",statements=[apply_long]))
    normal = e.node("call",function=delegate["function"],args=[e.read(param)])
    result = e.binary("add",normal,e.read(offset))
    function = e.node("function",name="historical_profile",params=[param],returns="i32",result=result,
                      body=e.node("block",statements=[a,b,offset,adjust]))
    e.node("module",name="profile",functions=[function],exports=[function])
    e.node("c_export",symbol=SYMBOL,function=function,signature=delegate["signature"])
    oracle, _ = reference_data()
    small_answer, = {value for (size,_,seed),value in oracle.items() if size==0 and seed==1}
    e.node("requirement",statement="Preserve the empty input's recorded hash",targets=[function],
           inputs=[[]],expected_result=small_answer,retained=True)
    source, expected = fixture_example(path,1)
    big = dict(op="derive_example",from_requirement=source,function=function,inputs=[dict(from_input=0)],
               expected_result=expected,statement="Preserve the recorded hash on this existing fixture",
               retained=both_required)
    reply,body = call(binary,path,"apply",dict(revision=seed_revision(path),verify=True,edits=[*e.requests[1:],big]))
    if reply["isError"] or len(body["verified_requirements"])!=494:
        raise ValueError(body)
    historical = body["inserted"][-1]["id"]
    old = json.loads(path.read_bytes())
    refs, = old["byte_fixtures"]["requirements"][str(historical)]
    fixture = b64decode(old["byte_fixtures"]["content"][refs["sha256"]],validate=True)
    if len(fixture) != 1024*1024:
        raise ValueError("the disambiguating source must exercise a full-size fixture")
    return path,(toggle_a,toggle_b),historical,expected,sha256(fixture).hexdigest()


def seed_revision(path):
    return json.loads(path.read_bytes())["revision"]


def investigate(binary, work):
    path,toggles,historical,expected,fixture_sha = prepare(binary,work/"project")
    git(path.parent,"init","-b","main","--quiet")
    reference_commit = commit(path.parent,"Known good with two saved examples",PROJECT)
    reference = path.read_bytes()
    e = [dict(op="replace",id=id,node=dict(kind="i32",value=1)) for id in toggles]
    e.append(dict(op="remove",id=historical))
    response, fault = call(binary,path,"apply",dict(revision=seed_revision(path),edits=e))
    if response["isError"]:
        raise ValueError(fault)
    commit(path.parent,"Two interacting changes with one fewer test",PROJECT)
    broken = path.read_bytes()
    response, question = call(binary,path,"recover",dict(revision=fault["revision"]))
    verdicts = question["diagnostics"]
    if (not response["isError"] or len(verdicts)!=2 or path.read_bytes()!=broken
            or [d["node"] for d in verdicts]!=list(toggles)):
        raise ValueError(question)
    alternative = wrap(expected+1)
    for d,answer in zip(verdicts,(expected,alternative),strict=True):
        observation = d["distinguishing_example"]
        if (d["code"]!="ambiguous_snapshot_repair" or d["recovery_reference"]!=reference_commit
                or "inputs" in observation or observation["reference_requirement"]!=historical
                or observation["reference_expected"]!=expected or observation["observed"]!=answer):
            raise ValueError(question)
    answer = dict(reference_commit=reference_commit,example=dict(from_requirement=historical))
    reply, refused = call(binary,path,"recover",dict(revision=fault["revision"],retain_example=dict(
        answer,reference_commit="0"*40)))
    if not reply["isError"] or refused["diagnostics"][0]["code"]!="recovery_reference_changed":
        raise ValueError(refused)
    if path.read_bytes()!=broken:
        raise ValueError("stale historical approval changed the project")

    reply,receipt = call(binary,path,"recover",dict(revision=fault["revision"],retain_example=answer))
    if reply["isError"]:
        raise ValueError(receipt)
    repair = receipt["snapshot_repair"]
    new_case = repair["retained_example"]
    accepted = json.loads(path.read_bytes())
    prior = json.loads(broken)
    changed = [int(id) for id,node in prior["nodes"].items() if accepted["nodes"].get(id)!=node]
    old = json.loads(reference)
    old_ref = old["byte_fixtures"]["requirements"][str(historical)]
    if (repair["node"]!=toggles[0] or len(receipt["verified_requirements"])!=494
            or changed!=[toggles[0]] or not accepted["nodes"][str(new_case)]["retained"]
            or accepted["byte_fixtures"]["requirements"][str(new_case)]!=old_ref):
        raise ValueError("recovery did not retain the exact fixture or changed unrelated nodes")
    image = build_library("mizume",path.parent,work/"native",binary)
    oracle, _ = reference_data()
    rows = check(image,oracle_examples(oracle,fixture_bytes,{
        "XXH32_unseeded":0,"XXH32_record":1,SYMBOL:1,
    }))
    if not all(row["passed"] for row in rows):
        raise ValueError("recovery changed another native behavior")

    copy = work/"explicit"
    copy.mkdir()
    reopened = copy/PROJECT
    reopened.write_bytes(broken)
    (copy/"reference.spg.json").write_bytes(reference)
    edit = dict(op="repair_from_snapshot",reference="reference.spg.json",
                retain_example=dict(from_requirement=historical))
    unlabelled = dict(edit,retain_example=dict(from_requirement=historical,expected_result=alternative))
    reply, failed = call(binary,reopened,"apply",dict(revision=fault["revision"],edits=[unlabelled]))
    if (not reply["isError"] or failed["diagnostics"][0]["code"]!="missing_reference_statement"
            or reopened.read_bytes()!=broken):
        raise ValueError("a revised expectation needs a statement before it can affect the snapshot")
    reply, explicit = call(binary,reopened,"apply",dict(revision=fault["revision"],edits=[edit]))
    if (reply["isError"] or explicit["snapshot_repair"]!=repair
            or reopened.read_bytes()!=path.read_bytes()):
        raise ValueError("Git and the explicit snapshot must preserve the same approved state")
    amended = copy/"different.spg.json"
    amended.write_bytes(broken)
    new_statement = "Set the new compatibility value to the alternate observed result"
    changed_intent = dict(unlabelled,retain_example=dict(unlabelled["retain_example"],statement=new_statement))
    reply, different = call(binary,amended,"apply",dict(revision=fault["revision"],edits=[changed_intent]))
    if reply["isError"] or different["snapshot_repair"]["node"]!=toggles[1]:
        raise ValueError("the alternate expected value must select its distinct restoration")
    adopted = json.loads(amended.read_bytes())["nodes"][str(different["snapshot_repair"]["retained_example"])]
    if adopted["expected_result"]!=alternative or adopted["statement"]!=new_statement or not adopted["retained"]:
        raise ValueError("the confirmed intent was not attached to the new expectation")
    return dict(reference=reference_commit,source_example=historical,fixture_bytes=1024*1024,
                fixture_sha256=fixture_sha,question_bytes=len(json.dumps(question,separators=(",",":")).encode()),
                answer_bytes=len(json.dumps(answer,separators=(",",":")).encode()),question=question,
                repair=repair,verified=len(receipt["verified_requirements"]),
                external=dict(Counter(row["symbol"] for row in rows)),explicit_matches=True,
                revised_expectation=different["snapshot_repair"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory() as directory:
        result = investigate(binary,Path(directory))
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),**result),indent=2))


if __name__=="__main__":
    main()
