"""Prepare one real-library regression with an older passing reference for an independent session."""
import argparse
import json
from pathlib import Path
import shutil

from benchmarks.support import ROOT
from benchmarks.native.upstream_abi import output
from benchmarks.compatibility.xxhash.xxhash_contracts import reference_data
from benchmarks.compatibility.xxhash.xxhash_history import approved_graph, inject_graph_fault
from benchmarks.compatibility.xxhash.xxhash_history_controls import add_public_wrapper, inject_control_fault, prepare, saved_examples
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, UPSTREAM


def reference_commit(project, paths=(".",)):
    output("git","init","--quiet",cwd=project)
    output("git","add","--force","--",*paths,cwd=project)
    output("git","-c","user.name=Benchmark","-c","user.email=benchmark@example.invalid",
           "-c","commit.gpgsign=false","-c","core.hooksPath=/dev/null",
           "commit","--quiet","-m","Passing compatibility release",cwd=project)


def prepare_handoff(arm, project, binary, checkout, crate, *, keep_reference_library=False):
    if project.exists():
        raise ValueError("choose a new directory")
    oracle, registered = reference_data()
    if arm == "mizume":
        project.mkdir()
        graph, _, count = approved_graph(project,binary,oracle,registered)
        # approved_graph builds the older seeded API while validating the reference.
        if not keep_reference_library:
            (project/LIB).unlink()
        graph = graph.rename(project/"solution.spg.json")
        shutil.copyfile(ROOT/"benchmarks/compatibility/xxhash/xxhash_graph_history.py",project/"history.py")
        inject_graph_fault(binary,graph,count)
        return
    if output("git","rev-parse","HEAD",cwd=checkout) != UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected the pinned clean xxHash checkout")
    source, rotation = prepare(arm,project,checkout,crate)
    shutil.copyfile(ROOT/"benchmarks/compatibility/xxhash/xxhash_examples.py",project/"check.py")
    examples = project/"examples.json"
    examples.write_text(json.dumps(saved_examples(oracle,False),indent=2)+"\n")
    reference_commit(project)
    add_public_wrapper(arm,project)
    examples.write_text(json.dumps(saved_examples(oracle,True),indent=2)+"\n")
    inject_control_fault(source,rotation)
    if arm == "cpp":
        # Include the addition in git diff, without committing a correct intermediate revision.
        output("git","add","-N","unseeded.cpp",cwd=project)
        commands = [{"file":unit, "directory":str(project.resolve()),
                     "arguments":["clang++","-x","c++","-std=c++17","-O2","-c",unit]}
                    for unit in ("xxhash.c","unseeded.cpp")]
        (project/"compile_commands.json").write_text(json.dumps(commands)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm",choices=("mizume","rust","cpp"))
    parser.add_argument("project",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--xxhash",type=Path,required=True)
    parser.add_argument("--crate",type=Path,required=True)
    args = parser.parse_args()
    prepare_handoff(args.arm,args.project.resolve(),args.binary.resolve(),args.xxhash.resolve(),args.crate.resolve())
