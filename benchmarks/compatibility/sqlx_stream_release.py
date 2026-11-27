"""Apply one producer trace contract to SQLx linked into Mizume release candidates."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import sqlx_stream_termination as sqlx
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.test_release_probe import compile_probe
from benchmarks.native.native_format import (
    SHARED_COMPILER_OPTIONS, exported_symbols, installed_names, library_identity_flag, library_name, loader_name,
)
from benchmarks.recovery.literal_repair_replay import call


def prepare_ffi(root, *, offline):
    archives, project, target = (root / name for name in ("archives", "project", "target"))
    archives.mkdir()
    sqlx.prepare_project(project)
    source = project / "src/lib.rs"
    with source.open("a") as lib:
        for name, entries in (("VIEWS", sqlx.APIS), ("CASES", sqlx.SCENARIOS)):
            lib.write(f"\nconst {name}: [&str; {len(entries)}] = {json.dumps(entries)};\n")
        lib.write((sqlx.FIXTURE / "bridge.rs").read_text())
    digests = {}
    for version in (sqlx.OLD, sqlx.FIXED):
        sqlx.pin_version(project, version)
        with (project / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[lib]\ncrate-type = ["staticlib"]\n')
        options = ["--offline"] if offline else []
        command(["cargo", "build", "--lib", "--locked", "--target-dir", target, *options], project)
        archive = target / "debug/libmizume_sqlx_replay.a"
        with archive.open("rb") as handle:
            digest = file_digest(handle, "sha256").hexdigest()
        archive.rename(archives / f"{digest}.a")
        digests[version] = digest
    return archives, digests


def adapter_graph(binary, graph, digest):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="SQLx", sha256=digest)
    declaration = edits.node("c_import", symbol="sqlx_observe_events", archive=dict(dependency=dependency),
                             signature=dict(params=["i32", "i32"], returns="i32"))
    functions = []
    for index, name in enumerate(sqlx.APIS):
        case, = edits.parameters(["case"])
        result = edits.node("unsafe_c_call", **{"import": declaration}, args=[edits.integer(index), edits.read(case)])
        function = edits.function(name, [case], result)
        functions.append(function)
        export = edits.node("c_export", symbol=name, function=function, arity=1)
        if name == "fetch":
            abi = export
    sentinel = edits.function("version_api", [], edits.integer(7))
    functions.append(sentinel)
    export = edits.node("c_export", symbol="version_api", function=sentinel, arity=0)
    edits.node("requirement", statement="Keep the compatibility entry point available",
               retained=True, targets=[export], inputs=[], expected_result=7)
    edits.node("module", name="SQLx", functions=functions, exports=functions)
    edits.commit(binary, graph)
    return dependency, declaration, abi


def event(sequence_value):
    if sequence_value == "end":
        return dict(kind="end")
    kind, number = sequence_value.split(":")
    if kind == "error":
        return dict(kind="error", code=number)
    return dict(kind="value", channel=kind, value=int(number))


def contract():
    cases = {}
    for name, prefix in sqlx.PRODUCER_PREFIX.items():
        trace = [event(item) for item in prefix]
        if name != "success":
            trace.append(dict(kind="error", code=sqlx.CONSTRAINT.split(":")[1]))
        cases[name] = [*trace, dict(kind="end")]
    return dict(cases=cases, views={
        "fetch_many": dict(mode="stream"),
        "fetch": dict(mode="stream", channel="row"),
        "execute_many": dict(mode="stream", channel="changes"),
        "fetch_all": dict(mode="collect", channel="row"),
        "fetch_optional": dict(mode="first", channel="row"),
    })


def graph_nodes(snapshot):
    return {int(key): node for key, node in snapshot["nodes"].items()}


def new_views(snapshot, *, change_argument=False):
    nodes = graph_nodes(snapshot)
    base, = [node for node in nodes.values() if node.get("symbol") == "fetch"]
    module_id, module = next((id_, node) for id_, node in nodes.items() if node["kind"] == "module")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    edits.node("c_export", symbol="fetch_alias", function=base["function"], arity=1)
    case, = edits.parameters(["case"])
    argument = edits.integer(0) if change_argument else edits.read(case)
    relay = edits.function("relay", [case], edits.node("call", function=base["function"], args=[argument]))
    case, = edits.parameters(["case"])
    wrapper = edits.function("fetch_v2", [case], edits.node("call", function=relay, args=[edits.read(case)]))
    edits.node("c_export", symbol="fetch_v2", function=wrapper, arity=1)
    members = dict(module, functions=[*module["functions"], relay, wrapper], exports=[*module["exports"], wrapper])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=members)]


def detach_view(snapshot, alternate=None):
    nodes = graph_nodes(snapshot)
    id_, view = next((id_, node) for id_, node in nodes.items() if node.get("symbol") == "fetch_v2")
    module_id, module = next((id_, node) for id_, node in nodes.items() if node["kind"] == "module")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    case, = edits.parameters(["case"])
    if alternate is None:
        result = edits.integer(0)
    else:
        archive = nodes[alternate]["archive"]
        import_id = edits.node("c_import", symbol="sqlx_observe_alternate", archive=archive,
                               signature=nodes[alternate]["signature"])
        result = edits.node("unsafe_c_call", **{"import": import_id},
                            args=[edits.integer(sqlx.APIS.index("fetch_all")), edits.read(case)])
    detached = edits.function("detached", [case], result)
    members = dict(module, functions=[*module["functions"], detached], exports=[*module["exports"], detached])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=members),
            dict(op="replace", id=id_, node=dict(view, function=detached))]


def check_following(binary, graph, policy, probe, import_id, abi):
    git(graph.parent, "init", "--quiet")
    base = checkpoint(graph, "Approve the original SQLx adapters")
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    request = dict(revision=snapshot["revision"], output=library_name("expanded"))
    following = dict(contract(), follow_exports=True)
    coverage = {"import": import_id, "abi_from": abi}

    def settings(events, *, export_contract=False):
        policy.write_text(json.dumps(dict(
            format=1, artifact="dylib", preserve_from=base,
            native_probe=dict(probe, c_exports_using=coverage, events=events, export_event_contract=export_contract),
        )))

    def refused(edits, view):
        reply, result = call(binary, graph, "deliver", dict(request, edits=edits))
        rejected, = result["diagnostics"]
        assert reply["isError"] and rejected["code"] == "missing_release_probe_view", result
        assert f"event view for {view};" in rejected["message"], rejected
        assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()
        return rejected["code"]

    # With a fixed probe list, adding two entry points leaves the old test count unchanged.
    reply, legacy = call(binary, graph, "deliver", dict(request, edits=new_views(snapshot), dry_run=True))
    assert not reply["isError"] and legacy["native_probe"]["checked_event_cases"] == 20, legacy
    settings(dict(following, views=dict(following["views"], fetch_alias=dict(mode="collect", channel="row"))))
    ambiguous = refused(new_views(snapshot), "fetch_v2")
    settings(following, export_contract=True)
    changes_arguments = refused(new_views(snapshot, change_argument=True), "fetch_v2")
    reply, result = call(binary, graph, "deliver", dict(request, edits=new_views(snapshot)))
    assert not reply["isError"] and result["artifact"]["status"] == "published", result
    observed = result["native_probe"]
    assert observed["checked_event_cases"] == 28
    assert observed["inherited_event_views"] == {"fetch_alias": "fetch", "fetch_v2": "fetch"}
    assert observed["checked_c_exports"] == sorted([*sqlx.APIS, "fetch_alias", "fetch_v2"])

    approved = graph.with_name("approved-events.json")
    approval_rounds = []

    def approve_contract(receipt, expected, message):
        returned = receipt["event_contract"]
        assert returned["events"] == expected and returned["c_exports_using"] == coverage, returned
        assert len(returned["graph_sha256"]) == 64
        approved.write_text(json.dumps(returned, separators=(",", ":")))
        git(graph.parent, "add", "--", approved.name)
        reference = checkpoint(graph, message)
        approval_rounds.append(receipt["checked_event_cases"])
        return reference

    base = approve_contract(observed, following, "Approve the expanded adapters and event contract")
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    request = dict(revision=snapshot["revision"], output=library_name("revised"))
    settings(following)
    lost_dependency = refused(detach_view(snapshot), "fetch_v2")
    nodes = graph_nodes(snapshot)
    id_, view = next((id_, node) for id_, node in nodes.items() if node.get("symbol") == "fetch_v2")
    collect, = [node for node in nodes.values() if node.get("symbol") == "fetch_all"]
    redirect = dict(op="replace", id=id_, node=dict(view, function=collect["function"]))

    def pinned(*revisions, **changes):
        return dict(baseline=dict(file=approved.name, revise_views=revisions), **changes)

    def protected(*revisions, **overrides):
        return {**following, **pinned(*revisions), **overrides}

    def reject_revision(events, detail):
        settings(events)
        reply, result = call(binary, graph, "deliver", dict(request, edits=[redirect]))
        rejected, = result["diagnostics"]
        assert reply["isError"] and rejected["code"] == "release_probe_contract_changed", result
        assert detail in rejected["message"], rejected
        assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()
        return rejected["code"]

    reply, unpinned = call(binary, graph, "deliver", dict(request, edits=[redirect], dry_run=True))
    assert not reply["isError"] and unpinned["native_probe"]["checked_event_cases"] == 28, unpinned
    assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()
    unapproved = reject_revision(pinned(), "fetch_v2")
    success = [dict(item, value=99) if i == 0 else item for i, item in enumerate(following["cases"]["success"])]
    altered_trace = reject_revision(protected("fetch_v2", cases=dict(following["cases"], success=success)), "success")
    other_view = dict(mode="first", channel="changes")
    unrelated = reject_revision(protected("fetch_v2", views=dict(following["views"], execute_many=other_view)),
                                "execute_many")
    extra = reject_revision(pinned("fetch_v2", "fetch_alias"), "fetch_alias")
    approved_modes = dict(following["views"], fetch_v2=following["views"]["fetch_all"],
                          fetch_alias=following["views"]["fetch"])
    settings(protected("fetch_v2", views=approved_modes))
    reply, result = call(binary, graph, "deliver", dict(request, edits=[]))
    mismatch, = result["diagnostics"]
    assert reply["isError"] and mismatch["code"] == "release_probe_event_mismatch", result
    assert mismatch["release_probe_events"]["view"] == "fetch_v2", mismatch
    assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()
    approved.write_text("Unapproved working-tree content")
    settings(pinned("fetch_v2"), export_contract=True)
    reply, result = call(binary, graph, "deliver", dict(request, edits=[redirect]))
    assert not reply["isError"] and result["artifact"]["status"] == "published", result
    revised = result["native_probe"]
    assert revised["checked_event_cases"] == 28
    assert revised["revised_event_views"] == ["fetch_v2"]
    assert revised["inherited_event_views"] == {"fetch_alias": "fetch", "fetch_v2": "fetch_all"}

    base = approve_contract(revised, following, "Approve the revised row collection")
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    request = dict(revision=snapshot["revision"], output=library_name("alternate"))
    settings(protected())
    without_explicit = refused(detach_view(snapshot, import_id), "fetch_v2")
    detached_view = {"fetch_v2": following["views"]["fetch_all"]}
    explicit = dict(following["views"], **detached_view)
    settings(pinned(set_views=detached_view), export_contract=True)
    reply, result = call(binary, graph, "deliver", dict(request, edits=detach_view(snapshot, import_id)))
    assert not reply["isError"] and result["artifact"]["status"] == "published", result
    base = approve_contract(result["native_probe"], dict(following, views=explicit),
                            "Keep the explicit view for the alternate implementation")
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    request = dict(revision=snapshot["revision"], output=library_name("retained"))
    settings(protected())
    omitted = refused([], "fetch_v2")
    settings(pinned())
    reply, result = call(binary, graph, "deliver", dict(request, edits=[], dry_run=True))
    assert not reply["isError"] and result["artifact"]["status"] == "verified", result
    retained = result["native_probe"]
    assert retained["checked_event_cases"] == 28 and "fetch_v2" in retained["checked_c_exports"]
    assert retained["inherited_event_views"] == {"fetch_alias": "fetch"}
    assert "revised_event_views" not in retained
    assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()

    event_policy_bytes = {
        task: {name: len(json.dumps(policy, separators=(",", ":")).encode("utf-8"))
               for name, policy in alternatives}
        for task, alternatives in (
            ("revise_view", (("inline", protected("fetch_v2")), ("pinned", pinned("fetch_v2")))),
            ("detach_view", (("inline", protected(views=explicit)), ("pinned", pinned(set_views=detached_view)))),
        )
    }
    return dict(reused_approval_checked_cases=approval_rounds, event_policy_bytes=event_policy_bytes,
                fixed_list_cases=legacy["native_probe"]["checked_event_cases"],
                inherited=observed["inherited_event_views"], checked_event_cases=observed["checked_event_cases"],
                rejected=dict(ambiguous=ambiguous, changed_arguments=changes_arguments, detached=lost_dependency),
                reviewed_revision=dict(checked_event_cases=revised["checked_event_cases"],
                                       inherited=revised["inherited_event_views"],
                                       approved=revised["revised_event_views"],
                                       unpinned_checked_event_cases=unpinned["native_probe"]["checked_event_cases"],
                                       retained_after_anchor_change=dict(
                                           checked_event_cases=retained["checked_event_cases"],
                                           refused_before_publish=without_explicit, refused_next_release=omitted),
                                       rejected=dict(unapproved=unapproved, altered_trace=altered_trace,
                                                     unrelated=unrelated, extra=extra,
                                                     old_implementation=mismatch["release_probe_events"])))


def registry_source(arm, registry):
    if arm == "cpp":
        lines = ['extern "C" int sqlx_observe_events(int, int);']
        for symbol, view in registry.items():
            lines.append(f'extern "C" int {symbol}(int c) {{ return sqlx_observe_events({sqlx.APIS.index(view)}, c); }}')
    else:
        lines = ['unsafe extern "C" { fn sqlx_observe_events(view: i32, case: i32) -> i32; }']
        for symbol, view in registry.items():
            lines += ["#[unsafe(no_mangle)]",
                      f'pub extern "C" fn {symbol}(case: i32) -> i32 {{',
                      f'    unsafe {{ sqlx_observe_events({sqlx.APIS.index(view)}, case) }}', '}']
    return "\n".join(lines) + "\n"


def registry_controls(root, archive, probe):
    counts_by_arm = {}
    stages = (
        ("original", {name: name for name in sqlx.APIS}, set()),
        ("expanded", {"fetch_alias": "fetch", "fetch_v2": "fetch"}, set()),
        ("revised", {"fetch_v2": "fetch_all"}, {"fetch_v2"}),
    )
    reused_by_arm = {}
    for arm in ("rust", "cpp"):
        work = root / arm
        work.mkdir()
        git(work, "init", "--quiet")
        registry_file = work / "registry.json"
        source = work / ("facade.rs" if arm == "rust" else "facade.cpp")
        counts = {}
        approved = None
        reused = []
        for label, amendments, allowed in stages:
            prior = {} if approved is None else json.loads(
                git(work, "show", f"{approved}:{registry_file.name}").stdout
            )
            entries = {**prior, **amendments}

            def permitted(candidate, approved_revisions):
                return prior.keys() <= candidate.keys() and {
                    name for name, old_view in prior.items() if old_view != candidate[name]
                } == approved_revisions

            assert permitted(entries, allowed)
            if label == "revised":
                assert not permitted(entries, set())
                assert not permitted(dict(entries, execute_many="fetch_all"), allowed)
            source.write_text(registry_source(arm, entries))
            with TemporaryDirectory(prefix="candidate-", dir=work) as staging:
                image = Path(staging) / library_name(label)
                identity = library_identity_flag(image.name)
                if arm == "rust":
                    command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                             "-C", f"link-arg={archive}", "-C", f"link-arg={identity}", "-o", image], work)
                else:
                    command(["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS,
                             identity, source, archive, "-o", image], work)
                artifact_sha256 = sha256(image.read_bytes()).hexdigest()
                assert entries.keys() <= exported_symbols(image), (arm, label)
                manifest, observed = Path(staging) / "exports.txt", Path(staging) / "events.json"
                manifest.write_text("\n".join(sorted(entries)) + "\n")
                command([probe["executable"], image, manifest, observed], work)
                expected = {symbol: {case: [event(item) for item in sqlx.expected_events(sqlx.FIXED, view, case)]
                                     for case in sqlx.SCENARIOS}
                            for symbol, view in entries.items()}
                assert json.loads(observed.read_text()) == expected, (arm, label)
                assert sha256(image.read_bytes()).hexdigest() == artifact_sha256
                published = work / image.name
                os.link(image, published)
                assert sha256(published.read_bytes()).hexdigest() == artifact_sha256
                assert installed_names(published) == [loader_name(published.name)]
            counts[label] = len(entries) * len(sqlx.SCENARIOS)
            registry_file.write_text(json.dumps(entries, separators=(",", ":")))
            git(work, "add", "--", registry_file.name, source.name)
            git(work, "commit", "--quiet", "-m", f"Approve {label} source registry")
            if approved is not None:
                reused.append(label)
            approved = git(work, "rev-parse", "HEAD").stdout.strip()
            registry_file.write_text("Ignore this unapproved working-tree registry")
        counts_by_arm[arm] = counts
        reused_by_arm[arm] = reused
    return counts_by_arm, reused_by_arm


def run(root, binary, *, offline):
    archives, digests = prepare_ffi(root, offline=offline)
    graph, policy = root / "release.spg.json", root / "approval.json"
    adapter = "".join(f"static const char *{name}[] = {{{', '.join(map(json.dumps, entries))}}};\n"
                      for name, entries in (("VIEWS", sqlx.APIS), ("CASES", sqlx.SCENARIOS)))
    probe = compile_probe(root, "sqlx-probe", adapter + (sqlx.FIXTURE / "probe.c").read_text())
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
        dependency, import_id, abi = adapter_graph(binary, graph, digests[sqlx.OLD])
        saved = graph.read_bytes()
        request = dict(revision=1, output=library_name("sqlx_release"), edits=[])
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=dict(probe, events=contract()))))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            reply, report = call(binary, graph, "deliver", request)
            rejected, = report["diagnostics"]
            assert reply["isError"] and rejected["code"] == "release_probe_event_mismatch", report
            assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()
            details = rejected["release_probe_events"]
            assert details == dict(view="execute_many", case="error_after_row", index=2,
                                   expected=dict(kind="end"), actual=dict(kind="error", code="1555")), rejected
            update = dict(op="replace", id=dependency, node=dict(kind="native_archive", name="SQLx",
                                                               sha256=digests[sqlx.FIXED]))
            reply, report = call(binary, graph, "deliver", dict(request, edits=[update]))
            assert not reply["isError"] and report["artifact"]["status"] == "published", report
            count = report["native_probe"]["checked_event_cases"]
            assert count == len(sqlx.APIS) * len(sqlx.SCENARIOS), report
            assert report["native_probe"]["artifact_sha256"] == sha256(graph.with_name(request["output"]).read_bytes()).hexdigest()
            following = check_following(binary, graph, policy, probe, import_id, abi)
    controls, reused = registry_controls(root, archives / f"{digests[sqlx.FIXED]}.a", probe)
    return dict(baseline=dict(sqlx=sqlx.OLD, code=rejected["code"], difference=details),
                release=dict(sqlx=sqlx.FIXED, checked_event_cases=count, status=report["artifact"]["status"]),
                follow_exports=following, registry_controls=controls, control_registry_reuse=reused)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlx-event-gate-") as tmp:
        report = run(Path(tmp).resolve(), args.binary.resolve(), offline=args.offline)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
