"""Repair two expressions in one XXH32 wrapper and compare ordinary Git hunk recovery."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.branch_merge_trials import PROJECT, commit, grade
from benchmarks.recovery.historical_example_repair import SYMBOL, prepare, seed_revision
from benchmarks.recovery.history_patch_controls import candidates, history, initialize
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore, write_sources
from benchmarks.xxhash.xxhash_trials import files

NOTE = "Keep the new release note."

RUST_WRAPPER = f'''
#[no_mangle]
pub unsafe extern "C" fn {SYMBOL}(data: *const u8, len: usize) -> u32 {{
    let small = 0;
    let large = 0;
    let hash = unsafe {{ XXH32_record(data.cast(), len) }};
    hash.wrapping_add(if len < 4 {{ small }} else {{ large }})
}}
'''
CPP_WRAPPER = f'''
extern "C" XXH32_hash_t {SYMBOL}(const void *data, size_t size) {{
    const unsigned small = 0;
    const unsigned large = 0;
    return XXH32_record(data, size) + (size < 4 ? small : large);
}}
'''


def mizume(binary, baseline, work):
    path,changed,*_ = prepare(binary,work/"project",both_required=True)
    git(path.parent,"init","-b","main","--quiet")
    parent = commit(path.parent,"Known good before both changes",PROJECT)
    old = json.loads(path.read_bytes())
    target, = [n["function"] for n in old["nodes"].values() if n.get("symbol")==SYMBOL]
    edits = [dict(op="replace",id=id,node=dict(kind="i32",value=1)) for id in changed]
    edits.append(dict(op="insert",node=dict(kind="requirement",statement=NOTE,targets=[target])))
    reply,transfer = call(binary,path,"apply",dict(revision=old["revision"],edits=edits))
    if reply["isError"]:
        raise ValueError(transfer)
    commit(path.parent,"Regressions and a new release note",PROJECT)
    before = path.read_bytes()
    response,failed = call(binary,path,"verify",dict(summary=True))
    if response["isError"] or failed["failed"]!=2:
        raise ValueError("both saved checks must reveal the two interacting changes")
    baseline_reply,baseline_result = call(baseline,path,"recover",{})
    if (not baseline_reply["isError"] or baseline_result["diagnostics"][0]["code"]!="no_snapshot_repair"
            or path.read_bytes()!=before):
        raise ValueError(baseline_result)
    response,receipt = call(binary,path,"recover",{})
    if response["isError"]:
        raise ValueError(receipt)
    plan = receipt["snapshot_repair"]
    if (plan["nodes"]!=list(changed) or plan["native_trials"]!=3 or plan["pair_trials"]!=1
            or receipt["reference_commit"]!=parent or len(receipt["verified_requirements"])!=494):
        raise ValueError(receipt)
    after = json.loads(path.read_bytes())
    prior = json.loads(before)
    nodes = [int(id) for id,node in prior["nodes"].items() if after["nodes"].get(id)!=node]
    if nodes!=list(changed):
        raise ValueError("recover altered the release note or a node outside the selected pair")
    outcome = grade("mizume",path.parent,work/"native",binary,{SYMBOL:1})
    if outcome["failures"]:
        raise ValueError(outcome)
    return dict(baseline=baseline_result["diagnostics"][0],pair=plan,passed=outcome["passes"],
                verified=len(receipt["verified_requirements"]))


def control(binary, arm, directory):
    directory.mkdir()
    _,_,accepted = history(arm,directory)
    image = directory/"accepted"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources",accepted,image)
    base = files(image)
    file = "src/lib.rs" if arm=="rust" else "unseeded.cpp"
    wrapper = RUST_WRAPPER if arm=="rust" else CPP_WRAPPER
    original = base[file]+wrapper.encode()
    faults = wrapper.replace("small = 0","small = 1").replace("large = 0","large = 1").encode()
    note = f"\n// {NOTE}\n".encode()
    original_files = dict(base,**{file:original})
    faulty_files = dict(base,**{file:base[file]+faults+note})
    project = directory/"git"
    project.mkdir()
    head = initialize(project,original_files,faulty_files)
    hunks = list(candidates(project,head))
    if len(hunks)!=2:
        raise ValueError("expected an ordinary Git hunk containing both changes and one independent note")
    faulty = grade(arm,project,directory/"fault-image",binary,{SYMBOL:1})
    if faulty["failures"]!={SYMBOL:120}:
        raise ValueError(faulty)
    selected = []
    trials = []
    for index,(_,_,patch) in enumerate(hunks):
        draft = directory/f"trial-{index}"
        write_sources(draft,faulty_files)
        subprocess.run(["git","apply","--reverse","--unidiff-zero","--whitespace=nowarn","-"],
                       input=patch,cwd=draft,check=True,capture_output=True,timeout=10)
        observed = grade(arm,draft,directory/f"native-{index}",binary,{SYMBOL:1})
        if not observed["failures"]:
            selected.append(index)
            if files(draft,faulty_files)!=dict(base,**{file:original+note}):
                raise ValueError("the approved hunk must preserve all the unrelated changes")
        trials.append(observed)
    if len(selected)!=1:
        raise ValueError("expected one passing Git hunk restoration")
    return dict(hunks=len(hunks),selected=selected[0],trials=trials)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--baseline",type=Path,required=True)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    binary,baseline = args.binary.resolve(),args.baseline.resolve()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        result = dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                      baseline_sha256=sha256(baseline.read_bytes()).hexdigest(),
                      mizume=mizume(binary,baseline,root),
                      controls={arm:control(binary,arm,root/arm) for arm in ("rust","cpp")})
        print(json.dumps(result,indent=2))


if __name__=="__main__":
    main()
