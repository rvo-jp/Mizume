"""Check SQLite persistence as an approved release condition, independently of status codes."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import sqlite_finalize
from benchmarks.compatibility.sqlite_wrapper_comparison import SQLITE_RELEASE, SQLITE_VERSION
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, library_name
from benchmarks.recovery.literal_repair_replay import call


def skip_unlocked_write(snapshot, scope):
    nodes = snapshot["nodes"]
    body = scope["body"]
    mode = nodes[str(scope["args"][0])]["binding"]
    step, unlock = nodes[str(body)]["statements"]
    status = nodes[str(step)]["binding"]
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    no_write = edits.binary("equal", edits.read(mode), edits.integer(0))
    report_success = edits.node("set", binding=status, value=edits.integer(0))
    branch = edits.node("if", condition=no_write,
                        then_block=edits.node("block", statements=[report_success]),
                        else_block=edits.node("block", statements=[step]))
    return [*edits.requests[1:], dict(op="replace", id=body, node=dict(kind="block", statements=[branch, unlock]))]


def run(binary, archives, work):
    project, assets, sources = (work / name for name in ("project", "archives", "sqlite"))
    project.mkdir()
    assets.mkdir()
    archive, _ = sqlite_finalize.build(archives, sources, assets, SQLITE_VERSION,
                                       release=SQLITE_RELEASE, threadsafe=1)
    probe_source = Path(__file__).resolve().with_name("sqlite_persistence_probe.c")
    probe = work / "persistence"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", sources,
             probe_source, archive, *(["-ldl"] if LINUX else []), "-o", probe], work)
    controls = sqlite_finalize.compare_sources(sources, archive)
    for control in controls:
        command([probe, sources / library_name(f"control-{control}")], sources)
    files = ("sqlite_finalize_fixture.h", "sqlite3.h")
    copyfile(sqlite_finalize.BASE / files[0], project / files[0])
    copyfile(sources / files[1], project / files[1])
    git(project, "init", "--quiet")
    git(project, "add", "--", *files)
    git(project, "commit", "--quiet", "-m", "Approve the SQLite declarations")
    approval = git(project, "rev-parse", "HEAD").stdout.strip()
    graph, policy = project / "application.spg.json", work / "policy.json"
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets), "MIZUME_RELEASE_POLICY": str(policy)}):
        dependency, _, (_, scope) = sqlite_finalize.graph_for(binary, graph, files[0], archive.stem)
        baseline = checkpoint(graph, "Approve the application and scalar status examples")
        original = graph.read_bytes()
        snapshot = json.loads(original)
        settings = dict(format=1, artifact="dylib", preserve_from=baseline, native_headers=[
            dict(archive=dependency, sha256=archive.stem, commit=approval, header=files[0], files=files),
        ])
        output = library_name("application")
        request = dict(revision=snapshot["revision"], output=output, edits=skip_unlocked_write(snapshot, scope))
        policy.write_text(json.dumps(settings))
        reply, preflight = call(binary, graph, "deliver", dict(request, dry_run=True))
        assert not reply["isError"] and preflight["artifact"]["status"] == "verified", preflight
        assert len(preflight["verified_requirements"]) == len(sqlite_finalize.SCENARIOS)
        assert preflight["preservation"]["checks"]["old_examples"]["passed"] == len(sqlite_finalize.SCENARIOS)
        assert graph.read_bytes() == original and not (project / output).exists()

        policy.write_text(json.dumps(dict(settings, native_probe=dict(executable=str(probe),
                                                                      sha256=sha256(probe.read_bytes()).hexdigest()))))
        reply, rejected = call(binary, graph, "deliver", request)
        diagnostic, = rejected["diagnostics"]
        assert reply["isError"] and diagnostic["code"] == "release_probe_failed", rejected
        assert diagnostic["release_probe_execution"] == dict(status="exited", code=41), diagnostic
        assert graph.read_bytes() == original and not (project / output).exists()

        reply, accepted = call(binary, graph, "deliver", dict(request, edits=[]))
        assert not reply["isError"] and accepted["artifact"]["status"] == "published", accepted
        assert accepted["native_probe"]["artifact_sha256"] == sha256((project / output).read_bytes()).hexdigest()
        assert graph.read_bytes() == original
        return dict(
            sqlite_version=SQLITE_VERSION,
            mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
            status_only=dict(current_examples=len(preflight["verified_requirements"]),
                             old_examples=preflight["preservation"]["checks"]["old_examples"]["passed"],
                             candidate=preflight["artifact"]["status"]),
            persistence=dict(unchanged_implementation=accepted["artifact"]["status"], mutation=diagnostic["code"],
                             probe_exit=diagnostic["release_probe_execution"]["code"],
                             checked_scenarios=["unlocked", "blocked_at_finish"],
                             agreeing_controls=sorted(controls)),
        )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-persistence-") as tmp:
        result = run(args.binary.resolve(), args.archives.resolve(), Path(tmp).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
