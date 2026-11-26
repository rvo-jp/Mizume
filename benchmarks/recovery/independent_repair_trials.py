"""Verify separated XXH32 wrapper regressions and a matched ordinary Git control."""
import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import subprocess
import tempfile
from time import monotonic

from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.history_patch_controls import ARMS, candidates, history, initialize
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import digest, restore, write_sources
from benchmarks.native.native_example_batch_trials import semantic_snapshot, workload
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_examples import check, oracle_examples
from benchmarks.xxhash.xxhash_trials import files

WRAPPERS = {"XXH32_unseeded":0,"XXH32_record":1}
NOTE = "Preserve the new release note."


def statuses(image, examples):
    result = check(image,examples)
    totals = Counter(row["symbol"] for row in result)
    errors = Counter(row["symbol"] for row in result if not row["passed"])
    return {name:dict(cases=total,failures=errors[name]) for name,total in totals.items()}


def assert_fault(rows):
    if rows["XXH32"]["failures"] or any(not rows[name]["failures"] for name in WRAPPERS):
        raise ValueError("expected only the two wrapper regressions")


def prepare_graph(binary, run, examples):
    path, _ = workload(run/"approved",binary,480)
    stable = semantic_snapshot(path)
    nodes = stable["nodes"]
    changed = {}
    for node in nodes.values():
        if node.get("symbol") not in WRAPPERS:
            continue
        target = nodes[str(node["function"])]
        expression = nodes[str(target["result"])]
        argument = expression["args"][1]
        value = WRAPPERS[node["symbol"]]
        if nodes[str(argument)] != dict(kind="i32",value=value):
            raise ValueError("unexpected seed in registered graph")
        changed[argument] = value
    prior = {"solution.spg.json":path.read_bytes()}
    edits = [dict(op="replace",id=id,node=dict(kind="i32",value=1-value)) for id,value in sorted(changed.items())]
    base, = [node["function"] for node in nodes.values() if node.get("symbol")=="XXH32"]
    edits.append(dict(op="insert",node=dict(kind="requirement",statement=NOTE,targets=[base])))
    reply, body = call(binary,path,"apply",dict(revision=stable["revision"],edits=edits))
    if reply["isError"]:
        raise ValueError(body)
    recorded = semantic_snapshot(path)
    wanted = semantic_snapshot(path)
    wanted["revision"] += 1
    for id,value in changed.items():
        wanted["nodes"][str(id)]["value"] = value
    assert_fault(statuses(build_library("mizume",path.parent,run/"fault-image",binary),examples))
    return prior, {"solution.spg.json":path.read_bytes()}, wanted, sorted(changed), recorded


def spg(binary, baseline, run, examples):
    run.mkdir()
    prior, fault, wanted, locations, recorded = prepare_graph(binary,run,examples)
    for label,mizume in (("legacy",baseline),("independent",binary)):
        project = run/label
        project.mkdir()
        head = initialize(project,prior,fault)
        path = project/"solution.spg.json"
        start = monotonic()
        reply,report = call(mizume,path,"recover",{})
        duration = monotonic()-start
        if label == "legacy":
            if (not reply["isError"] or report["diagnostics"][0]["code"]!="no_snapshot_repair"
                    or semantic_snapshot(path)!=recorded):
                raise ValueError("the single-restoration control did not refuse correctly")
            yield dict(arm="mizume",condition=label,head=head,duration=duration,report=report)
        else:
            if (reply["isError"] or report["snapshot_repair"]["nodes"]!=locations
                    or semantic_snapshot(path)!=wanted or len(report["verified_requirements"])!=492):
                raise ValueError(("expected both regressions to be repaired",report))
            image = build_library("mizume",project,run/"correct-image",binary)
            grade = statuses(image,examples)
            if any(item["failures"] for item in grade.values()):
                raise ValueError(grade)
            yield dict(arm="mizume",condition=label,head=head,duration=duration,report={
                k:len(v) if k=="verified_requirements" else v for k,v in report.items()
            }, native=grade)


def source(arm, run, binary, examples):
    run.mkdir()
    _,_,verified = history(arm,run)
    file = ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources"
    prior_dir = run/"passing"
    restore(file,verified,prior_dir)
    prior = files(prior_dir)
    path = "src/lib.rs" if arm=="rust" else "unseeded.cpp"
    zero,one = b"length, 0)",b"length, 1)"
    content = prior[path]
    if content.count(zero)!=1 or content.count(one)!=1:
        raise ValueError("wrapper bodies did not match the archived source")
    fault = dict(prior)
    marker = b"\n// Preserve the new release note.\n"
    fault[path] = content.replace(zero,b"length, 2)").replace(one,zero).replace(b"length, 2)",one) + marker
    expected = dict(prior, **{path:content+marker})
    start = monotonic()
    repo = run/"working"
    repo.mkdir()
    head = initialize(repo,prior,fault)
    assert_fault(statuses(build_library(arm,repo,run/"fault-image",binary),examples))
    hunks = list(candidates(repo,head))
    if len(hunks)!=3:
        raise ValueError("expected two wrapper edits and the new release note")
    found = []
    rows = []
    for size in (1,2):
        for selected in combinations(range(len(hunks)),size):
            with tempfile.TemporaryDirectory(dir=run) as tmp:
                project = Path(tmp)/"candidate"
                write_sources(project,fault)
                for index in reversed(selected):
                    subprocess.run(["git","apply","--reverse","--unidiff-zero","--whitespace=nowarn","-"],
                                   input=hunks[index][2],cwd=project,check=True,capture_output=True,timeout=20)
                grade = statuses(build_library(arm,project,Path(tmp)/"native",binary),examples)
                passed = all(item["failures"]==0 for item in grade.values())
                rows.append(dict(hunks=list(selected), native=grade, passed=passed))
                if passed:
                    found.append(digest(files(project,fault)))
        if found:
            break
    if found != [digest(expected)]:
        raise ValueError("Git did not uniquely reproduce the two edits and preserve the release note")
    return dict(arm=arm,condition="git",head=head,duration=monotonic()-start,checked=rows,accepted=found)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,required=True)
    parser.add_argument("--baseline",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    baseline = args.baseline.resolve()
    oracle,_ = reference_data()
    examples = oracle_examples(oracle,fixture_bytes,WRAPPERS)
    with tempfile.TemporaryDirectory(prefix="mizume-independent-repair-") as temp:
        root=Path(temp)
        print(json.dumps(dict(kind="configuration",
                              baseline_sha256=sha256(baseline.read_bytes()).hexdigest(),
                              binary_sha256=sha256(binary.read_bytes()).hexdigest())),flush=True)
        for row in spg(binary,baseline,root/"mizume",examples):
            print(json.dumps(row),flush=True)
        for arm in ARMS:
            print(json.dumps(source(arm,root/arm,binary,examples)),flush=True)


if __name__ == "__main__":
    main()
