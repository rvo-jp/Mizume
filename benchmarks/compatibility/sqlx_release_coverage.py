"""Keep a SQLx facade covered when new native exports miss its original dependency."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import sqlx_stream_release as release
from benchmarks.compatibility import sqlx_stream_termination as sqlx
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, exported_symbols, library_name
from benchmarks.recovery.literal_repair_replay import call


ADDED = "fetch_recent"


def module_named(snapshot, name):
    return next((id_, node) for id_, node in release.graph_nodes(snapshot).items()
                if node["kind"] == "module" and node["name"] == name)


def added_export(snapshot, *, incorrect=False):
    nodes = release.graph_nodes(snapshot)
    target, = [node["function"] for node in nodes.values() if node.get("symbol") == "fetch"]
    module_id, module = module_named(snapshot, "SQLx")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    params = release.observe_parameters(edits)
    args = list(map(edits.read, params))
    if incorrect:
        primary, = [node for node in nodes.values() if node.get("symbol") == "sqlx_observe_events"]
        alternate = edits.node("c_import", symbol="sqlx_observe_alternate",
                               archive=primary["archive"], signature=primary["signature"])
        observation = edits.node("unsafe_c_call", **{"import": alternate},
                                 args=[edits.integer(sqlx.APIS.index("fetch_all")), *args])
    else:
        observation = edits.node("call", function=target, args=args)
    function = edits.function(ADDED, list(params), observation)
    edits.node("c_export", symbol=ADDED, function=function, signature=dict(params=release.SQL_ARGUMENT, returns="i32"))
    updated = dict(module, functions=[*module["functions"], function], exports=[*module["exports"], function])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=updated)]


def incompatible_export(snapshot):
    module_id, module = module_named(snapshot, "SQLx")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    function = edits.function(ADDED, [], edits.integer(0))
    edits.node("c_export", symbol=ADDED, function=function, arity=0)
    updated = dict(module, functions=[*module["functions"], function], exports=[*module["exports"], function])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=updated)]


def move_to_compatibility(snapshot):
    function, = [node["function"] for node in release.graph_nodes(snapshot).values() if node.get("symbol") == ADDED]
    host_id, host = module_named(snapshot, "SQLx")
    elsewhere_id, elsewhere = module_named(snapshot, "Compatibility")
    return [
        dict(op="replace", id=host_id, node=dict(host, functions=[f for f in host["functions"] if f != function],
                                                 exports=[f for f in host["exports"] if f != function])),
        dict(op="replace", id=elsewhere_id, node=dict(
            elsewhere, functions=[*elsewhere["functions"], function], exports=[*elsewhere["exports"], function],
        )),
    ]


def graph_control(root, binary, archives, digests, observer):
    graph, policy = root / "facade.spg.json", root / "approval.json"
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives), "MIZUME_RELEASE_POLICY": str(policy)}):
        _, import_id, abi = release.adapter_graph(binary, graph, digests[sqlx.FIXED], separate_version=True)
        snapshot = json.loads(graph.read_bytes())
        module_id, _ = module_named(snapshot, "SQLx")
        git(root, "init", "--quiet")
        base = checkpoint(graph, "Approve the SQLx facade before adding a public export")
        exact = dict(release.contract(), follow_exports=True)
        explicit = dict(exact, views=dict(exact["views"], **{ADDED: exact["views"]["fetch"]}))
        scope = dict(module=module_id, abi_from=abi)
        result_count = len(exact["cases"])

        def deliver(label, selection, events, edits=(), *, dry=False, reject=None, export=False):
            policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=base,
                native_probe=dict(observer, c_exports_using=selection, events=events, export_event_contract=export))))
            prior = graph.read_bytes()
            candidate = graph.with_name(library_name(label))
            request = dict(revision=json.loads(prior)["revision"], edits=list(edits), output=candidate.name,
                           dry_run=dry)
            reply, result = call(binary, graph, "deliver", request)
            if reject is not None:
                assert reply["isError"] and not candidate.exists() and graph.read_bytes() == prior, result
                issue, = result["diagnostics"]
                assert issue["code"] == reject, issue
                return issue
            assert not reply["isError"] and result["artifact"]["status"] == ("verified" if dry else "published"), result
            native = result["native_probe"]
            if dry:
                assert not candidate.exists() and graph.read_bytes() == prior
            else:
                assert set((*sqlx.APIS, ADDED, "version_api")) <= exported_symbols(candidate)
                assert sha256(candidate.read_bytes()).hexdigest() == native["artifact_sha256"]
            return native

        deliver("conflicting_scope", dict(scope, resource=import_id), exact, reject="invalid_release_policy")
        incompatible = deliver("incompatible", scope, exact, incompatible_export(snapshot),
                               reject="invalid_release_probe_coverage")
        assert ADDED in incompatible["message"]
        faulty = added_export(snapshot, incorrect=True)
        old = deliver("anchored", {"import": import_id, "abi_from": abi},
                      exact, faulty, dry=True)
        assert old["checked_event_cases"] == len(sqlx.APIS) * result_count
        missing = deliver("missing_view", scope, exact, faulty, reject="missing_release_probe_view")
        assert ADDED in missing["message"]
        wrong = deliver("wrong_view", scope, explicit, faulty, reject="release_probe_event_mismatch")
        assert wrong["release_probe_events"]["view"] == ADDED
        added = deliver("new_export", scope, exact, added_export(snapshot), export=True)
        assert added["inherited_event_views"] == {ADDED: "fetch"}
        inherited_cases = (len(sqlx.APIS) + 1) * result_count
        assert added["checked_event_cases"] == inherited_cases
        assert added["event_contract"]["c_exports_using"] == scope

        base = checkpoint(graph, "Approve the facade with the inherited public entry")
        move = move_to_compatibility(json.loads(graph.read_bytes()))
        detached = deliver("detached_inline", scope, exact, move, reject="missing_release_probe_view", export=True)
        assert ADDED in detached["message"]
        recorded = deliver("detached_explicit", scope, explicit, move, export=True)
        retained_cases = recorded["checked_event_cases"]
        assert retained_cases == inherited_cases and recorded["event_contract"]["events"] == explicit
        file = root / "events.json"
        file.write_text(json.dumps(recorded["event_contract"], separators=(",", ":")))
        git(root, "add", "--", file.name)
        base = checkpoint(graph, "Approve the explicit view after moving its implementation")
        retained = deliver("retained", scope, dict(baseline=dict(file=file.name)))
        assert retained["checked_event_cases"] == inherited_cases
        return dict(dependency_only=old["checked_event_cases"], module_discovery=missing["code"],
                    incompatible_abi=incompatible["code"],
                    faulty_view=wrong["release_probe_events"], automatic=added["inherited_event_views"],
                    detached_inline=detached["code"], retained=retained["checked_event_cases"])


def source_controls(root, archive, observer):
    # Keep dependency symbols in another library so nm can inventory the facade's whole public ABI.
    backend = root / library_name("sqlx_backend")
    identity = "-soname" if LINUX else "-install_name"
    symbol = "sqlx_observe_events" if LINUX else "_sqlx_observe_events"
    command(["clang", *SHARED_COMPILER_OPTIONS, f"-Wl,{identity},{backend}",
             f"-Wl,-u,{symbol}", archive, "-o", backend], root)
    assert "sqlx_observe_events" in exported_symbols(backend)
    exact = release.contract()
    base = {name: name for name in sqlx.APIS}
    results = {}
    for arm in ("rust", "cpp"):
        work = root / arm
        work.mkdir()
        source = work / ("facade.rs" if arm == "rust" else "facade.cpp")
        source.write_text(release.registry_source(arm, dict(base, **{ADDED: "fetch_all"})))
        args = (arm, work, source)
        checks = (backend, observer)
        contract = (exact["cases"], exact["views"])
        _, passed = release.observe_control(*args, "registry_only", *checks, base, *contract)
        assert passed
        missing, passed = release.observe_control(
            *args, "scan_exports", *checks, base, *contract, check_all_exports=True,
        )
        assert not passed and missing == {"unregistered_exports": [ADDED]}
        registered = dict(base, **{ADDED: "fetch"})
        _, passed = release.observe_control(*args, "wrong_view", *checks, registered, *contract,
                                            check_all_exports=True)
        assert not passed
        source.write_text(release.registry_source(arm, registered))
        _, passed = release.observe_control(*args, "correct_view", *checks, registered, *contract,
                                            check_all_exports=True)
        assert passed
        results[arm] = dict(detected=missing["unregistered_exports"],
                            registered_cases=len(registered) * len(exact["cases"]))
    return results


def run(root, binary, *, offline):
    archives, digests = release.prepare_ffi(root, offline=offline)
    probe = root / "observe"
    probe.write_text(f"#!/usr/bin/env python3\nDEFAULT_VIEWS = {sqlx.APIS!r}\n"
                     + (sqlx.FIXTURE / "probe.py").read_text())
    probe.chmod(0o755)
    observer = dict(executable=str(probe), sha256=sha256(probe.read_bytes()).hexdigest())
    return dict(
        mizume=graph_control(root, binary, archives, digests, observer),
        source_controls=source_controls(root, archives / f"{digests[sqlx.FIXED]}.a", observer),
        upstream_sqlx=sqlx.FIXED,
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlx-release-coverage-") as path:
        result = run(Path(path).resolve(), args.binary.resolve(), offline=args.offline)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
