"""Reuse a scoped compatibility decision across independent XXH32 recovery sessions."""
from argparse import ArgumentParser
from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.branch_merge_trials import PROJECT, commit
from benchmarks.recovery.derived_example_repair import BATCH_SYMBOLS, apply, grade, json_bytes, prepare
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data


def run(binary, work, template, groups, covered, expected, oracle, native_count):
    work.mkdir()
    graph = work/PROJECT
    graph.write_bytes(template)
    state = json.loads(template)
    targets = [state["nodes"][str(source)]["targets"][0] for source,_ in groups]
    statement = "When the saved examples leave a choice, keep the published return value for this profile"
    policy_id = None
    if covered:
        policy = dict(kind="requirement",retained=True,preserve_reference=True,
                      targets=targets[:covered],statement=statement)
        policy_id = apply(binary,graph,[dict(op="insert",node=policy)])["inserted"][0]["id"]
    git(work,"init","-b","main","--quiet")
    reference = commit(work,"Known good release with its compatibility decisions",PROJECT)
    edits = [dict(op="replace",id=node,node=dict(kind="i32",value=1))
             for _,candidates in groups for node in candidates]
    revision = apply(binary,graph,edits)["revision"]
    commit(work,"Introduce two independent defects",PROJECT)
    faulty = graph.read_bytes()
    first, result = call(binary,graph,"recover",{})
    remaining = len(groups)-covered
    answer_bytes = 0
    if remaining:
        candidates = [id for _, group in groups[covered:] for id in group]
        if (not first["isError"] or graph.read_bytes()!=faulty
                or [diag["node"] for diag in result["diagnostics"]]!=candidates):
            raise ValueError(result)
        questions = result["diagnostics"]
        assert len({item["repair_group"] for item in questions})==remaining
        samples = [item["distinguishing_example"] for item in questions[::2]]
        answers = [dict(from_requirement=item["from_requirement"],with_argument=item["with_argument"],
                        expected_result=expected,statement=statement) for item in samples]
        field = dict(example=answers[0]) if len(answers)==1 else dict(examples=answers)
        answer = dict(revision=revision,retain_example=dict(reference_commit=reference,**field))
        answer_bytes = json_bytes(answer)
        reply, result = call(binary,graph,"recover",answer)
        if reply["isError"]:
            raise ValueError(result)
    else:
        questions = []
        if first["isError"]:
            raise ValueError(result)
    after = json.loads(graph.read_bytes())
    before = json.loads(faulty)
    selected = [candidates[0] for _,candidates in groups]
    changed = [int(id) for id,node in before["nodes"].items() if after["nodes"].get(id)!=node]
    repair = result["snapshot_repair"]
    if (result["reference_commit"]!=reference or result.get("reference_policies",[])!=([policy_id] if covered else [])
            or repair["nodes"]!=selected or changed!=selected
            or len(result["verified_requirements"])!=native_count+len(groups)):
        raise ValueError(result)
    sources = {target:source for target,(source,_) in zip(targets,groups,strict=True)}
    for id in repair["retained_examples"]:
        node = after["nodes"][str(id)]
        target, = node["targets"]
        fixture = before["byte_fixtures"]["requirements"][str(sources[target])]
        if (not node["retained"] or node["inputs"]!=[1] or node["expected_result"]!=expected
                or after["byte_fixtures"]["requirements"][str(id)]!=fixture):
            raise ValueError(node)
    native = build_library("mizume",work,work/"native",binary)
    return dict(covered_functions=covered,questions=remaining,question_bytes=json_bytes(questions) if remaining else 0,
                answer_bytes=answer_bytes,recover_operations=2 if remaining else 1,
                reference_policy=policy_id,verified=len(result["verified_requirements"]),
                external=grade(native,oracle,BATCH_SYMBOLS))


def experiment(binary, directory):
    graph, groups, count = prepare(binary,directory/"seed",BATCH_SYMBOLS)
    template = graph.read_bytes()
    raw = json.loads(template)
    ref, = raw["byte_fixtures"]["requirements"][str(groups[0][0])]
    data = b64decode(raw["byte_fixtures"]["content"][ref["sha256"]],validate=True)
    oracle, _ = reference_data()
    value, = [result for (length,offset,seed),result in oracle.items()
              if length==len(data) and seed==1 and bytes(fixture_bytes(length,offset))==data]
    trials = [run(binary,directory/f"case-{covered}",template,groups,covered,value,oracle,count)
              for covered in range(len(groups)+1)]
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),buffer_bytes=len(data),trials=trials)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        record = experiment(args.binary.resolve(),Path(directory))
    print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
