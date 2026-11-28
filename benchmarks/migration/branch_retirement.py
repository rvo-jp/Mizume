"""Retire a private helper while merging a new public XXH32 entry in the same module."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.compatibility.xxhash.integrated_maintenance import PUBLISHED_SOURCES
from benchmarks.support import GraphEdits, ROOT
from benchmarks.migration.branch_merge_trials import PROJECT, add_variant, commit, grade, graph_apply, merge
from benchmarks.recovery.history_patch_controls import history
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.migration.migration_replay import restore
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.compatibility.xxhash.xxhash_history_controls import CPP_WRAPPER, RUST_WRAPPER

SYMBOL = "XXH32_next_profile"


def run(binary, root):
    graph, _ = workload(root/"baseline",binary,480)
    project = graph.parent
    prior = json.loads(graph.read_bytes())
    nodes = prior["nodes"]
    core, = [n["function"] for n in nodes.values() if n.get("symbol")=="XXH32"]
    module, = [int(id) for id,node in nodes.items() if node["kind"]=="module" and core in node["functions"]]
    original = nodes[str(module)]
    e = GraphEdits(prior["revision"],prior["next_id"])
    result = e.integer(0)
    helper = e.function("obsolete_profile_helper",[],result)
    graph_apply(binary,graph,*e.requests[1:],dict(op="replace",id=module,node=dict(original,
        functions=[*original["functions"],helper])))
    state = json.loads(graph.read_bytes())
    retired = {result,helper,state["nodes"][str(helper)]["body"]}
    subprocess.check_output([binary,"track-ids",graph],cwd=project,timeout=20)
    git(project,"init","-b","local","--quiet")
    git(project,"config","merge.mizume.driver",f"{shlex.quote(str(binary))} merge-driver %O %A %B")
    git(project,"config","merge.mizume.recursive","binary")
    (project/".gitattributes").write_text("*.spg.json merge=mizume\n")
    commit(project,"XXH32 baseline with existing internal helper",PROJECT,".gitattributes")
    git(project,"branch","incoming")

    added, checked = add_variant(binary,graph,SYMBOL,0)
    left = json.loads(graph.read_bytes())
    commit(project,"Publish another approved variant",PROJECT)
    git(project,"checkout","--quiet","incoming")
    graph_apply(binary,graph,dict(op="replace",id=module,node=original),
                *(dict(op="remove",id=id) for id in sorted(retired)))
    right_head = commit(project,"Remove obsolete private helper",PROJECT)
    git(project,"checkout","--quiet","local")

    receipt = merge(project)
    if not receipt["success"] or git(project,"rev-parse","HEAD^2").decode().strip()!=right_head:
        raise ValueError("both Git branches were not recorded in the accepted merge")
    report, = receipt["reports"]
    if report["removed_nodes"] != len(retired) or report["verified_requirements"] != 493:
        raise ValueError(report)
    current = json.loads(graph.read_bytes())
    expected = {id:node for id,node in left["nodes"].items() if int(id) not in retired}
    expected[str(module)]["functions"].remove(helper)
    if expected!=current["nodes"] or current["byte_fixtures"]!=left["byte_fixtures"]:
        raise ValueError("the merge modified unrelated implementation or tests")
    checks = grade("mizume",project,root/"native",binary,{SYMBOL:0})
    if checks["failures"]:
        raise ValueError(checks)
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),right=right_head,
                removed=sorted(retired),public_function=added,retained_example=checked,
                receipt=report,external=checks["passes"])


def source_control(binary, driver, arm, root):
    _, _, accepted = history(arm,root)
    project = root/"source"
    restore(PUBLISHED_SOURCES,accepted,project)
    path = project/("src/lib.rs" if arm=="rust" else "unseeded.cpp")
    private = ("\n#[allow(dead_code)]\nfn obsolete_profile_helper() -> u32 { 0 }\n"
               if arm=="rust" else "\n[[maybe_unused]] static unsigned obsolete_profile_helper() { return 0; }\n")
    original = path.read_text()
    path.write_text(original+private)
    git(project,"init","-b","local","--quiet")
    if driver:
        git(project,"config","merge.mergiraf.driver",
            f"{shlex.quote(str(driver))} merge --git %O %A %B -s %S -x %X -y %Y -p %P -l %L")
        (project/".gitattributes").write_text(f"{path.relative_to(project)} merge=mergiraf\n")
    commit(project,"Baseline with a private helper",".")
    git(project,"branch","incoming")
    wrapper = RUST_WRAPPER if arm=="rust" else "\n"+CPP_WRAPPER.split("\n",1)[1]
    addition = wrapper.replace("XXH32_unseeded",SYMBOL)
    path.write_text(original+private+addition)
    commit(project,"Add a new published API",str(path.relative_to(project)))
    git(project,"checkout","--quiet","incoming")
    path.write_text(original)
    commit(project,"Remove an obsolete helper",str(path.relative_to(project)))
    git(project,"checkout","--quiet","local")
    receipt = merge(project)
    verdict = dict(tool="mergiraf" if driver else "git",merged=receipt["success"])
    if receipt["success"]:
        verdict["private_helper_removed"] = "obsolete_profile_helper" not in path.read_text()
        verdict["external"] = grade(arm,project,root/"native",binary,{SYMBOL:0})
    return verdict


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--mergiraf",type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        root = Path(work)
        binary = args.binary.resolve()
        record = run(binary,root)
        driver = args.mergiraf.resolve() if args.mergiraf else None
        record["controls"] = {arm:source_control(binary,driver,arm,root/arm) for arm in ("rust","cpp")}
        print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
