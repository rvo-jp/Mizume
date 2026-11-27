"""Check SQLite persistence as an approved release condition, independently of status codes."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.sqlite import sqlite_finalize, sqlite_probe_coverage_controls
from benchmarks.compatibility.sqlite.sqlite_wrapper_comparison import SQLITE_RELEASE, SQLITE_VERSION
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


def extend_exports(snapshot, *, skip_write=False, wrong_abi=False):
    nodes = {int(id_): node for id_, node in snapshot["nodes"].items()}
    export, = [node for node in nodes.values() if node.get("symbol") == "statement_result"]
    module_id, module = next((id_, node) for id_, node in nodes.items() if node["kind"] == "module")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    params = edits.parameters(["mode", "flags"] if wrong_abi else ["mode"])
    mode = params[0]
    prefix = []
    invoke = edits.node("call", function=export["function"], args=[edits.read(mode)])
    if skip_write:
        # An early-success path bypasses the original write. The other path still uses it.
        status = edits.node("let", name="status", ty="i32", value=edits.integer(0))
        pass_through = edits.node("set", binding=status, value=invoke)
        prefix = [
            status,
            edits.node("if", condition=edits.binary("equal", edits.read(mode), edits.integer(0)),
                       then_block=edits.node("block", statements=[]),
                       else_block=edits.node("block", statements=[pass_through])),
        ]
        result = edits.read(status)
    else:
        result = invoke
    wrapper = edits.node("function", name="store_job", params=params, returns="i32",
                         body=edits.node("block", statements=prefix), result=result)
    edits.node("c_export", symbol="store_job", function=wrapper, arity=len(params))
    edits.node("c_export", symbol="write_job", function=export["function"], arity=1)
    unrelated = edits.function("library_version", [], edits.integer(7))
    edits.node("c_export", symbol="library_version", function=unrelated, arity=0)
    members = dict(module, functions=[*module["functions"], wrapper, unrelated],
                   exports=[*module["exports"], wrapper, unrelated])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=members)]


def check_export_coverage(binary, graph, policy, settings, snapshot, resource, probe):
    baseline_export, = [int(id_) for id_, node in snapshot["nodes"].items() if node["kind"] == "c_export"]
    original = graph.read_bytes()
    output = library_name("application")
    request = dict(revision=snapshot["revision"], output=output)
    late_write = extend_exports(snapshot, skip_write=True)
    approval = dict(executable=str(probe), sha256=sha256(probe.read_bytes()).hexdigest())
    policy.write_text(json.dumps(dict(settings, native_probe=approval)))
    reply, legacy = call(binary, graph, "deliver", dict(request, edits=late_write, dry_run=True))
    assert not reply["isError"] and legacy["artifact"]["status"] == "verified", legacy
    assert "checked_c_exports" not in legacy["native_probe"]

    def set_policy(*, metrics=False, **fields):
        selection = dict(resource=resource, abi_from=baseline_export)
        pinned = dict(settings, native_probe=dict(approval, c_exports_using=selection, metrics=metrics))
        policy.write_text(json.dumps(dict(pinned, **fields)))

    def refuse(edits, code):
        reply, result = call(binary, graph, "deliver", dict(request, edits=edits))
        diagnostic, = result["diagnostics"]
        assert reply["isError"] and diagnostic["code"] == code, result
        assert graph.read_bytes() == original and not graph.with_name(output).exists()
        return diagnostic

    set_policy(preserve_from=None)
    refuse([], "invalid_release_policy")
    set_policy()
    rejected = refuse(late_write, "release_probe_failed")
    assert rejected["release_probe_execution"] == dict(status="exited", code=41), rejected
    bad_abi = refuse(extend_exports(snapshot, wrong_abi=True), "invalid_release_probe_coverage")
    assert "store_job" in bad_abi["message"], bad_abi

    set_policy(metrics=True)
    reply, accepted = call(binary, graph, "deliver", dict(request, edits=extend_exports(snapshot)))
    assert not reply["isError"] and accepted["artifact"]["status"] == "published", accepted
    selected = accepted["native_probe"]["checked_c_exports"]
    assert selected == ["statement_result", "store_job", "write_job"], selected
    assert accepted["native_probe"]["metrics"] == {"exports": len(selected)}, accepted
    assert len(accepted["verified_requirements"]) == len(sqlite_finalize.SCENARIOS)
    assert accepted["native_probe"]["artifact_sha256"] == sha256(graph.with_name(output).read_bytes()).hexdigest()
    settings["preserve_from"] = checkpoint(graph, "Approve the added writing API")
    original = graph.read_bytes()
    snapshot = json.loads(original)
    nodes = snapshot["nodes"]
    store_job, = [node for node in nodes.values() if node.get("name") == "store_job"]
    result = store_job["result"]
    mode, = nodes[str(result)]["args"]
    settings_edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    mask = settings_edits.integer(sqlite_finalize.EXPECTED[1][0])
    detached = [*settings_edits.requests[1:], dict(op="replace", id=result,
                node=dict(kind="binary", op="multiply", left=mode, right=mask))]
    request = dict(revision=snapshot["revision"], output=library_name("later"))
    output = request["output"]
    set_policy()
    lost_dependency = refuse(detached, "release_probe_failed")
    assert lost_dependency["release_probe_execution"] == dict(status="exited", code=41), lost_dependency

    return dict(sqlite_version=SQLITE_VERSION, mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                fixed_symbol_probe=legacy["artifact"]["status"],
                omitted_persistence=dict(code=rejected["code"], exit_code=41),
                lost_resource_dependency=dict(code=lost_dependency["code"], exit_code=41),
                incompatible_abi=bad_abi["code"], approved=dict(artifact=accepted["artifact"]["status"],
                                                               checked_c_exports=selected, unrelated="library_version"))

def run(binary, archives, work, *, coverage=False):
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
        dependency, (resource, _), (_, scope) = sqlite_finalize.graph_for(binary, graph, files[0], archive.stem)
        baseline = checkpoint(graph, "Approve the application and scalar status examples")
        original = graph.read_bytes()
        snapshot = json.loads(original)
        settings = dict(format=1, artifact="dylib", preserve_from=baseline, native_headers=[
            dict(archive=dependency, sha256=archive.stem, commit=approval, header=files[0], files=files),
        ])
        if coverage:
            report = check_export_coverage(binary, graph, policy, settings, snapshot, resource, probe)
            report["llvm_controls"] = sqlite_probe_coverage_controls.compare(
                work, project, archive, probe, report["approved"]["checked_c_exports"]
            )
            return report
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
    parser.add_argument("--coverage", action="store_true", help="check automatic coverage of additional C exports")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-persistence-") as tmp:
        result = run(args.binary.resolve(), args.archives.resolve(), Path(tmp).resolve(), coverage=args.coverage)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
