"""Apply one producer trace contract to SQLx linked into Mizume release candidates."""

from argparse import ArgumentParser
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import sqlx_stream_termination as sqlx
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import (
    SHARED_COMPILER_OPTIONS, exported_symbols, installed_names, library_identity_flag, library_name, loader_name,
)
from benchmarks.recovery.literal_repair_replay import call


SQL_ARGUMENT = ["i32", "const_u8_bytes"]
FAULT = "lost_write"
NEW_CASE = "write_before_and_after_row"
CASE_STATEMENTS = {
    NEW_CASE: (
        "INSERT INTO jobs VALUES (3);", "SELECT id FROM jobs WHERE id = 3;",
        "INSERT INTO jobs VALUES (4);", "INSERT INTO jobs VALUES (1);", "INSERT INTO jobs VALUES (5);",
    ),
}


def prepare_ffi(root, *, offline):
    archives, project, target = (root / name for name in ("archives", "project", "target"))
    archives.mkdir()
    sqlx.prepare_project(project)
    source = project / "src/lib.rs"
    with source.open("a") as lib:
        lib.write(f"\nconst VIEWS: [&str; {len(sqlx.APIS)}] = {json.dumps(sqlx.APIS)};\n")
        lib.write((sqlx.FIXTURE / "bridge.rs").read_text())
    digests = {}
    for name, version in ((sqlx.OLD, sqlx.OLD), (sqlx.FIXED, sqlx.FIXED), (FAULT, sqlx.FIXED)):
        sqlx.pin_version(project, version)
        with (project / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[lib]\ncrate-type = ["staticlib"]\n')
        options = ["--offline"] if offline else []
        if name == FAULT:
            options.extend(("--features", "lose-state"))
        command(["cargo", "build", "--lib", "--locked", "--target-dir", target, *options], project)
        archive = target / "debug/libmizume_sqlx_replay.a"
        with archive.open("rb") as handle:
            digest = file_digest(handle, "sha256").hexdigest()
        archive.rename(archives / f"{digest}.a")
        digests[name] = digest
    return archives, digests


def observe_parameters(edits):
    case, = edits.parameters(["case"])
    return case, edits.node("parameter", name="sql", ty="byte_view")


def adapter_graph(binary, graph, digest, *, separate_version=False):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="SQLx", sha256=digest)
    declaration = edits.node("c_import", symbol="sqlx_observe_events", archive=dict(dependency=dependency),
                             signature=dict(params=["i32", *SQL_ARGUMENT], returns="i32"))
    functions = []
    for index, name in enumerate(sqlx.APIS):
        params = observe_parameters(edits)
        result = edits.node("unsafe_c_call", **{"import": declaration},
                            args=[edits.integer(index), *map(edits.read, params)])
        function = edits.function(name, list(params), result)
        functions.append(function)
        export = edits.node("c_export", symbol=name, function=function,
                            signature=dict(params=SQL_ARGUMENT, returns="i32"))
        if name == "fetch":
            abi = export
    sentinel = edits.function("version_api", [], edits.integer(7))
    export = edits.node("c_export", symbol="version_api", function=sentinel, arity=0)
    edits.node("requirement", statement="Keep the compatibility entry point available",
               retained=True, targets=[export], inputs=[], expected_result=7)
    if not separate_version:
        functions.append(sentinel)
    edits.node("module", name="SQLx", functions=functions, exports=functions)
    if separate_version:
        edits.node("module", name="Compatibility", functions=[sentinel], exports=[sentinel])
    edits.commit(binary, graph)
    return dependency, declaration, abi


def event(sequence_value):
    if sequence_value == "end":
        return dict(kind="end")
    kind, number = sequence_value.split(":")
    if kind == "error":
        return dict(kind="error", code=number)
    return dict(kind="value", channel=kind, value=int(number))


def case_from_reference(statements):
    def persisted(db):
        return [row for row, in db.execute("SELECT id FROM jobs ORDER BY id")]

    trace = []
    first = None
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript(sqlx.SETUP)
        for statement in statements:
            try:
                cursor = db.execute(statement)
            except sqlite3.IntegrityError as error:
                trace.append(event(f"error:{error.sqlite_errorcode}"))
                break
            for row, in cursor.fetchall():
                if first is None:
                    first = persisted(db)
                trace.append(event(f"row:{row}"))
            (changes,), = db.execute("SELECT changes()").fetchall()
            trace.append(event(f"changes:{changes}"))
        final = persisted(db)
    return dict(input={"sql": " ".join(statements)}, trace=[*trace, dict(kind="end")],
                state={"all": final, "first": final if first is None else first})


def contract():
    cases = {name: case_from_reference(statements) for name, statements in sqlx.STATEMENTS.items()}
    for name, case in cases.items():
        assert case["trace"] == [event(item) for item in sqlx.expected_events(sqlx.FIXED, "fetch_many", name)]
    return dict(cases=cases, views={
        "fetch_many": dict(mode="stream", state="all"),
        "fetch": dict(mode="stream", channel="row", state="all"),
        "execute_many": dict(mode="stream", channel="changes", state="all"),
        "fetch_all": dict(mode="collect", channel="row", state="all"),
        "fetch_optional": dict(mode="first", channel="row", state="first"),
    })


def without_state(items):
    return {name: {key: value for key, value in item.items() if key != "state"}
            for name, item in items.items()}


def trace_contract(full):
    return dict(cases=without_state(full["cases"]), views=without_state(full["views"]))


def projected(case, view):
    events = [item for item in case["trace"]
              if item["kind"] != "value" or "channel" not in view or view["channel"] == item["channel"]]
    if view["mode"] == "first":
        events = [item for item in events if item["kind"] != "end"][:1]
    elif view["mode"] == "collect":
        error = next((item for item in events if item["kind"] == "error"), None)
        events = [error] if error is not None else [item for item in events if item["kind"] == "value"]
    result = dict(trace=events)
    if "state" in view:
        result["state"] = case["state"][view["state"]]
    return result


def graph_nodes(snapshot):
    return {int(key): node for key, node in snapshot["nodes"].items()}


def new_views(snapshot, *, change_argument=False):
    nodes = graph_nodes(snapshot)
    base, = [node for node in nodes.values() if node.get("symbol") == "fetch"]
    module_id, module = next((id_, node) for id_, node in nodes.items() if node["kind"] == "module")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    signature = dict(params=SQL_ARGUMENT, returns="i32")
    edits.node("c_export", symbol="fetch_alias", function=base["function"], signature=signature)
    case, query = observe_parameters(edits)
    argument = edits.integer(0) if change_argument else edits.read(case)
    relay = edits.function("relay", [case, query], edits.node("call", function=base["function"],
                                                            args=[argument, edits.read(query)]))
    params = observe_parameters(edits)
    wrapper = edits.function("fetch_v2", list(params), edits.node("call", function=relay, args=list(map(edits.read, params))))
    edits.node("c_export", symbol="fetch_v2", function=wrapper, signature=signature)
    members = dict(module, functions=[*module["functions"], relay, wrapper], exports=[*module["exports"], wrapper])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=members)]


def detach_view(snapshot, alternate=None):
    nodes = graph_nodes(snapshot)
    id_, view = next((id_, node) for id_, node in nodes.items() if node.get("symbol") == "fetch_v2")
    module_id, module = next((id_, node) for id_, node in nodes.items() if node["kind"] == "module")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    params = observe_parameters(edits)
    if alternate is None:
        result = edits.integer(0)
    else:
        archive = nodes[alternate]["archive"]
        import_id = edits.node("c_import", symbol="sqlx_observe_alternate", archive=archive,
                               signature=nodes[alternate]["signature"])
        result = edits.node("unsafe_c_call", **{"import": import_id},
                            args=[edits.integer(sqlx.APIS.index("fetch_all")), *map(edits.read, params)])
    detached = edits.function("detached", list(params), result)
    members = dict(module, functions=[*module["functions"], detached], exports=[*module["exports"], detached])
    return [*edits.requests[1:], dict(op="replace", id=module_id, node=members),
            dict(op="replace", id=id_, node=dict(view, function=detached))]


def check_following(binary, graph, policy, probe, import_id, abi, dependency, digests, added):
    git(graph.parent, "init", "--quiet")
    base = checkpoint(graph, "Approve the original SQLx adapters")
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    request = dict(revision=snapshot["revision"], output=library_name("expanded"))
    full = contract()
    following = dict(trace_contract(full), follow_exports=True)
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
    success = following["cases"]["success"]
    changed = dict(success, trace=[dict(item, value=99) if i == 0 else item for i, item in enumerate(success["trace"])])
    altered_trace = reject_revision(protected("fetch_v2", cases=dict(following["cases"], success=changed)), "success")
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

    trace_cases = dict(following["cases"], **without_state(added))
    trace_only = dict(following, cases=trace_cases, views=explicit)
    request["output"] = library_name("additional_input")
    settings(pinned(add_cases=without_state(added)), export_contract=True)
    reply, collected = call(binary, graph, "deliver", dict(request, edits=[]))
    assert not reply["isError"] and collected["artifact"]["status"] == "published", collected
    base = approve_contract(collected["native_probe"], trace_only, "Approve the partial-write input and trace")
    assert collected["native_probe"]["checked_event_cases"] == 35

    request["output"] = library_name("additional_state")
    fault = dict(op="replace", id=dependency, node=dict(kind="native_archive", name="SQLx", sha256=digests[FAULT]))
    settings(pinned())
    reply, report = call(binary, graph, "deliver", dict(request, edits=[fault], dry_run=True))
    assert not reply["isError"] and report["native_probe"]["checked_event_cases"] == 35, report
    assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()

    stateful_cases = dict(full["cases"], **added)
    added_states = {name: case["state"] for name, case in stateful_cases.items()}
    view_updates = dict(full["views"], fetch_v2=full["views"]["fetch_all"])
    revisions = sorted([*view_updates, "fetch_alias"])
    augmentation = pinned(*revisions, add_states=added_states, set_views=view_updates)
    settings(augmentation, export_contract=True)
    reply, report = call(binary, graph, "deliver", dict(request, edits=[fault]))
    diagnostic, = report["diagnostics"]
    assert reply["isError"] and diagnostic["code"] == "release_probe_event_mismatch", report
    difference = diagnostic["release_probe_events"]
    assert difference == dict(view="execute_many", case=NEW_CASE, state="all",
                              index=2, expected=4, actual=None), difference
    assert graph.read_bytes() == saved and not graph.with_name(request["output"]).exists()

    reply, report = call(binary, graph, "deliver", dict(request, edits=[]))
    assert not reply["isError"] and report["artifact"]["status"] == "published", report
    receipt = report["native_probe"]
    assert receipt["checked_event_cases"] == 35 and receipt["revised_event_views"] == revisions
    assert receipt["artifact_sha256"] == sha256(graph.with_name(request["output"]).read_bytes()).hexdigest()
    stateful = dict(following, cases=stateful_cases, views=view_updates)
    base = approve_contract(receipt, stateful, "Approve the new state checks for the existing cases")
    settings(pinned())
    next_request = dict(request, output=library_name("after_state_approval"))
    reply, inherited = call(binary, graph, "deliver", dict(next_request, edits=[], dry_run=True))
    assert not reply["isError"] and inherited["native_probe"]["checked_event_cases"] == 35, inherited
    reply, failed = call(binary, graph, "deliver", dict(next_request, edits=[fault]))
    assert reply["isError"] and failed["diagnostics"][0]["release_probe_events"] == difference, failed
    assert graph.read_bytes() == saved and not graph.with_name(next_request["output"]).exists()

    event_policy_bytes = {
        task: {name: len(json.dumps(policy, separators=(",", ":")).encode("utf-8"))
               for name, policy in alternatives}
        for task, alternatives in (
            ("revise_view", (("inline", protected("fetch_v2")), ("pinned", pinned("fetch_v2")))),
            ("detach_view", (("inline", protected(views=explicit)), ("pinned", pinned(set_views=detached_view)))),
            ("add_state_checks", (("inline", dict(stateful, baseline=augmentation["baseline"])),
                                  ("pinned", augmentation))),
        )
    }
    return dict(reused_approval_checked_cases=approval_rounds, event_policy_bytes=event_policy_bytes,
                added_state_checks=dict(previous_cases=35, checked_cases=receipt["checked_event_cases"],
                                        preserved_inputs=len(stateful_cases), revised_views=len(revisions),
                                        state_difference=difference,
                                        inherited_cases=inherited["native_probe"]["checked_event_cases"]),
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
        lines = ["#include <stddef.h>", "#include <stdint.h>",
                 'extern "C" int32_t sqlx_observe_events(int32_t, int32_t, const uint8_t *, size_t);']
        for symbol, view in registry.items():
            lines.append(f'extern "C" int32_t {symbol}(int32_t c, const uint8_t *sql, size_t n) {{'
                         f' return sqlx_observe_events({sqlx.APIS.index(view)}, c, sql, n); }}')
    else:
        lines = ['unsafe extern "C" { fn sqlx_observe_events(view: i32, case: i32, sql: *const u8, n: usize) -> i32; }']
        for symbol, view in registry.items():
            lines += ["#[unsafe(no_mangle)]",
                      f'pub unsafe extern "C" fn {symbol}(case: i32, sql: *const u8, n: usize) -> i32 {{',
                      f'    unsafe {{ sqlx_observe_events({sqlx.APIS.index(view)}, case, sql, n) }}', '}']
    return "\n".join(lines) + "\n"


def observe_control(arm, work, source, label, archive, probe, entries, cases, views, *, check_all_exports=False):
    with TemporaryDirectory(prefix="candidate-", dir=work) as staging:
        stage = Path(staging)
        image = stage / library_name(label)
        identity = library_identity_flag(image.name)
        if arm == "rust":
            command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                     "-C", f"link-arg={archive}", "-C", f"link-arg={identity}", "-o", image], work)
        else:
            command(["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS,
                     identity, source, archive, "-o", image], work)
        artifact_sha256 = sha256(image.read_bytes()).hexdigest()
        exported = exported_symbols(image)
        assert entries.keys() <= exported, (arm, label)
        if check_all_exports:
            unregistered = sorted(exported - entries.keys())
            if unregistered:
                return {"unregistered_exports": unregistered}, False
        manifest, report, inputs = (stage / name for name in ("exports.txt", "events.json", "inputs.json"))
        manifest.write_text("\n".join(sorted(entries)) + "\n")
        inputs.write_text(json.dumps({name: case["input"] for name, case in cases.items()}))
        command([probe["executable"], image, manifest, report, inputs], stage)
        observed = json.loads(report.read_text())
        assert sha256(image.read_bytes()).hexdigest() == artifact_sha256
        expected = {symbol: {case: projected(spec, views[view]) for case, spec in cases.items()}
                    for symbol, view in entries.items()}
        checked = {symbol: values if "state" in views[entries[symbol]] else without_state(values)
                   for symbol, values in observed.items()}
        accepted = checked == expected
        if accepted:
            published = work / image.name
            os.link(image, published)
            assert sha256(published.read_bytes()).hexdigest() == artifact_sha256
            assert installed_names(published) == [loader_name(published.name)]
        return observed, accepted


def registry_controls(root, archive, faulty, probe, added):
    counts_by_arm, reused_by_arm, faults = {}, {}, {}
    full = contract()
    template = trace_contract(full)
    states = {name: case["state"] for name, case in dict(full["cases"], **added).items()}
    stages = (
        ("original", {name: name for name in sqlx.APIS}, set(), template["cases"]),
        ("expanded", {"fetch_alias": "fetch", "fetch_v2": "fetch"}, set(), {}),
        ("revised", {"fetch_v2": "fetch_all"}, {"fetch_v2"}, {}),
        ("added_input", {}, set(), without_state(added)),
        ("added_state", {}, set(), {}),
    )
    for arm in ("rust", "cpp"):
        work = root / arm
        work.mkdir()
        git(work, "init", "--quiet")
        registry_file = work / "registry.json"
        source = work / ("facade.rs" if arm == "rust" else "facade.cpp")
        counts = {}
        approved = None
        reused = []
        for label, amendments, allowed, new_cases in stages:
            prior = dict(entries={}, cases={}, views=template["views"]) if approved is None else json.loads(
                git(work, "show", f"{approved}:{registry_file.name}").stdout
            )
            entries = {**prior["entries"], **amendments}
            assert not (prior["cases"].keys() & new_cases.keys())
            cases = {**prior["cases"], **new_cases}
            views = prior["views"]
            if label == "added_state":
                assert cases.keys() == states.keys() and cases == without_state(cases)
                cases = {name: dict(case, state=states[name]) for name, case in cases.items()}
                views = full["views"]

            def permitted(candidate, approved_revisions):
                return prior["entries"].keys() <= candidate.keys() and {
                    name for name, old_view in prior["entries"].items() if old_view != candidate[name]
                } == approved_revisions

            assert permitted(entries, allowed)
            if label == "revised":
                assert not permitted(entries, set())
                assert not permitted(dict(entries, execute_many="fetch_all"), allowed)
            source.write_text(registry_source(arm, entries))
            observed, accepted = observe_control(arm, work, source, label, archive, probe, entries, cases, views)
            assert accepted, (arm, label, observed)
            if label == "added_input":
                _, accepted = observe_control(arm, work, source, "before_state", faulty, probe, entries, cases, views)
                assert accepted
            if label == "added_state":
                fault, accepted = observe_control(arm, work, source, FAULT, faulty, probe, entries, cases, views)
                assert not accepted and not (work / library_name(FAULT)).exists()
                streams_match = all(expected["trace"] == fault[view][case]["trace"]
                                    for view, values in observed.items() for case, expected in values.items())
                state_mismatches = sorted((view, case) for view, values in observed.items()
                                          for case, expected in values.items()
                                          if expected["state"] != fault[view][case]["state"])
                assert streams_match and state_mismatches == [(view, NEW_CASE) for view in sorted(entries)
                                                               if view != "fetch_optional"]
                faults[arm] = dict(matching_streams=streams_match, state_mismatches=len(state_mismatches))
            counts[label] = len(entries) * len(cases)
            registry_file.write_text(json.dumps(dict(entries=entries, cases=cases, views=views),
                                                separators=(",", ":")))
            git(work, "add", "--", registry_file.name, source.name)
            git(work, "commit", "--quiet", "-m", f"Approve {label} source registry")
            if approved is not None:
                reused.append(label)
            approved = git(work, "rev-parse", "HEAD").stdout.strip()
            registry_file.write_text("Ignore this unapproved working-tree registry")
        counts_by_arm[arm] = counts
        reused_by_arm[arm] = reused
    return counts_by_arm, reused_by_arm, faults


def run(root, binary, *, offline):
    archives, digests = prepare_ffi(root, offline=offline)
    graph, policy = root / "release.spg.json", root / "approval.json"
    observer = root / "sqlx-probe"
    observer.write_text(f"#!/usr/bin/env python3\nDEFAULT_VIEWS = {sqlx.APIS!r}\n"
                        + (sqlx.FIXTURE / "probe.py").read_text())
    observer.chmod(0o755)
    probe = dict(executable=str(observer), sha256=sha256(observer.read_bytes()).hexdigest())
    added = {name: case_from_reference(statements) for name, statements in CASE_STATEMENTS.items()}
    assert added[NEW_CASE]["state"] == {"all": [1, 3, 4], "first": [1, 3]}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
        dependency, import_id, abi = adapter_graph(binary, graph, digests[sqlx.OLD])
        saved = graph.read_bytes()
        request = dict(revision=1, output=library_name("sqlx_release"), edits=[])
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=dict(probe, events=trace_contract(contract())))))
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
            following = check_following(binary, graph, policy, probe, import_id, abi, dependency, digests, added)
    assert sha256(observer.read_bytes()).hexdigest() == probe["sha256"]
    controls, reused, faults = registry_controls(
        root, archives / f"{digests[sqlx.FIXED]}.a", archives / f"{digests[FAULT]}.a", probe, added,
    )
    return dict(baseline=dict(sqlx=sqlx.OLD, code=rejected["code"], difference=details),
                release=dict(sqlx=sqlx.FIXED, checked_event_cases=count, status=report["artifact"]["status"]),
                follow_exports=following, registry_controls=controls, control_registry_reuse=reused,
                control_state_faults=faults, observer_versions=1, added_case_state=added[NEW_CASE]["state"])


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
