"""Trace immediate close, retained ownership, retry, and deferred close in SQLite."""

from argparse import ArgumentParser
import ctypes as c
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.sqlite.sqlite_finalize import BASE, RELEASES, bind, build, compare_sources
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


BUSY = 5
CASES = {
    "close_result": {0: 100, 1: 210, 2: 5211, 3: -77000},
    "defer_result": {0: 100, 1: 5101},
}


def trace(value):
    status, counts = divmod(value, 1000)
    return dict(status=status, attempts=counts // 100, recovery_blocks=counts // 10 % 10, fallbacks=counts % 10)


def observe_reference(image, version):
    engine = c.CDLL(str(image))
    assert bind(engine, "sqlite3_libversion", c.c_char_p)().decode() == version
    open_connection = bind(engine, "fixture_connection", c.c_void_p, c.c_int)
    attempt = bind(engine, "fixture_try_close", c.c_int, c.c_void_p)
    recover = bind(engine, "fixture_settle", c.c_int, c.c_void_p, c.c_int)
    fallback = bind(engine, "fixture_defer_close", c.c_int, c.c_void_p)
    check_trace = bind(engine, "fixture_close_trace", c.c_int)
    first, last = {}, {}
    for mode in CASES["close_result"]:
        connection = open_connection(mode)
        if connection:
            first[mode] = status = attempt(connection)
            if status == BUSY:
                assert recover(connection, mode) == 0
                status = attempt(connection)
            if status == BUSY:
                assert fallback(connection) == 0
        else:
            assert mode == 3
            first[mode] = status = -77
        observed = status * 1000 + check_trace()
        assert observed == CASES["close_result"][mode], (mode, observed)
        last[mode] = status
    assert first == {0: 0, 1: BUSY, 2: BUSY, 3: -77}
    return dict(first_close=first, last_close=last)


def graph_for(binary, graph, header, digest):
    e = GraphEdits()
    archive = e.node("native_archive", name="SQLite", sha256=digest)
    pin = dict(dependency=archive)
    retry = dict(retained_result=BUSY, fallback="fixture_defer_close", fallback_returns="i32")
    declaration = dict(kind="c_resource", c_tag="sqlite3", acquire="fixture_connection", acquire_params=["i32"],
                       release="fixture_try_close", release_returns="i32", require_release_result=True,
                       release_retry=retry, archive=pin)
    resource = e.node(**declaration)
    settle, observe = e.next_id, e.next_id + 1
    e.next_id += 2
    e.requests.append(dict(op="import_c_header", header=header, imports=[
        dict(symbol="fixture_settle", arguments=[dict(kind="resource", parameter=0, resource=resource),
                                                 dict(kind="value", parameter=1)]),
        dict(symbol="fixture_close_trace", archive=pin, arguments=[]),
    ]))
    functions = []
    for symbol, cases in CASES.items():
        mode, = e.parameters(["mode"])
        status = e.node("let", name="status", ty="i32", value=e.integer(-77))
        scope_node = dict(kind="with_c_resource", resource=resource, args=[e.read(mode)],
                          body=e.node("block", statements=[]), on_unavailable=e.node("block", statements=[]),
                          release_result=status)
        scope = e.node(**scope_node)
        if symbol == "close_result":
            call_settle = e.node("unsafe_c_call", **{"import": settle}, args=[e.read(mode)], scope=scope)
            checked = e.node("let", name="settled", ty="i32", value=call_settle)
            first_status = e.binary("equal", e.read(status), e.integer(BUSY))
            settle_after_busy = e.node("if", condition=first_status, then_block=e.node("block", statements=[checked]),
                                       else_block=e.node("block", statements=[]))
            scope_node["on_release_retained"] = e.node("block", statements=[settle_after_busy])
            e.requests.append(dict(op="replace", id=scope, node=scope_node))
            recover_scope = scope, scope_node
        observed = e.node("unsafe_c_call", **{"import": observe}, args=[])
        result = e.binary("add", e.binary("multiply", e.read(status), e.integer(1000)), observed)
        function = e.node("function", name=symbol, params=[mode], body=e.node("block", statements=[status, scope]),
                          returns="i32", result=result)
        functions.append(function)
        export = e.node("c_export", symbol=symbol, function=function, arity=1)
        for before, expected in cases.items():
            e.node("requirement", statement=f"Preserve {symbol} lifecycle for fixture {before}",
                   targets=[export], inputs=[before], expected_result=expected, retained=True)
    e.node("module", name="connections", functions=functions, exports=functions)
    e.commit(binary, graph)
    return archive, resource, declaration, recover_scope


def inspect_product(image):
    library = c.CDLL(str(image))
    report = {}
    for symbol, cases in CASES.items():
        run = bind(library, symbol, c.c_int, c.c_int)
        report[symbol] = {}
        for mode, expected in cases.items():
            value = run(mode)
            assert value == expected, (symbol, mode, value, expected)
            report[symbol][mode] = trace(value)
    return report


def check_mutations(binary, graph, resource, declaration, recover_scope, revision):
    old = graph.read_bytes()
    output = library_name("invalid")
    retry = declaration["release_retry"]
    invalid = [
        (resource, dict(declaration, release_retry=change), code)
        for change, code in ((None, "invalid_c_release_retry"),
                             (dict(retry, retained_result={"size": BUSY}), "invalid_c_release_retry"),
                             (dict(retry, fallback_returns="size"), "c_header_binding_mismatch"),
                             (dict(retry, retained_result=7), "function_example_failed"))
    ]
    scope_id, scope = recover_scope
    swapped = dict(scope, on_release_retained=scope["on_unavailable"], on_unavailable=scope["on_release_retained"])
    invalid.append((scope_id, swapped, "invalid_c_resource_scope"))
    for identifier, node, code in invalid:
        reply, report = call(binary, graph, "deliver", dict(revision=revision, output=output,
                             edits=[dict(op="replace", id=identifier, node=node)]))
        assert reply["isError"], report
        assert {item["code"] for item in report["diagnostics"]} == {code}, report
        assert graph.read_bytes() == old and not graph.with_name(output).exists()
    return [code for _, _, code in invalid]


def run(binary, archives, root, *, releases=RELEASES, threadsafe=0):
    project, assets = root / "project", root / "archives"
    project.mkdir()
    assets.mkdir()
    graph, policy = project / "connection.spg.json", root / "release.json"
    git(project, "init", "--quiet")
    baseline, revision, reports = None, 1, {}
    examples = sum(len(cases) for cases in CASES.values())
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        for version, release in releases.items():
            work = root / version
            archive, reference = build(archives, work, assets, version,
                                       fixture_source=BASE / "sqlite_close_fixture.c", release=release, threadsafe=threadsafe)
            raw = observe_reference(reference, version)
            headers = project / version
            headers.mkdir()
            files = [f"{version}/sqlite_close_fixture.h", f"{version}/sqlite3.h"]
            copyfile(BASE / "sqlite_close_fixture.h", project / files[0])
            copyfile(work / "sqlite3.h", project / files[1])
            git(project, "add", "--", *files)
            git(project, "commit", "--quiet", "-m", f"Approve the SQLite {version} declarations")
            approved = git(project, "rev-parse", "HEAD").stdout.strip()
            if not baseline:
                dependency, resource, declaration, recover_scope = graph_for(binary, graph, files[0], archive.stem)
                edits = []
            else:
                edits = [dict(op="update_native_archive", id=dependency, header=files[0], sha256=archive.stem)]
            configuration = dict(format=1, artifact="dylib", preserve_from=baseline, native_headers=[
                dict(archive=dependency, sha256=archive.stem, commit=approved, header=files[0], files=files),
            ])
            policy.write_text(json.dumps(configuration))
            output = library_name(f"connection-{version}")
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                if not baseline:
                    refused = check_mutations(binary, graph, resource, declaration, recover_scope, revision)
                reply, receipt = call(binary, graph, "deliver", dict(revision=revision, output=output, edits=edits))
            assert not reply["isError"] and receipt["artifact"]["status"] == "published", receipt
            assert receipt["native_headers"] == [dict(archive=dependency, checked_import_symbols=5)], receipt
            assert len(receipt["verified_requirements"]) == examples
            if baseline:
                assert receipt["preservation"]["checks"]["old_examples"]["passed"] == examples, receipt
                assert receipt["refactorings"] == [dict(edit=0, native_archive=dependency, checked_import_symbols=5)]
            product = inspect_product(project / output)
            controls = compare_sources(work, archive, control="sqlite_close_control", inspect=inspect_product)
            assert all(control == product for control in controls.values())
            reports[version] = dict(raw=raw, release=product, publication_edits=len(edits),
                                    agreeing_controls=sorted(controls), checked_import_symbols=5)
            revision = receipt["revision"]
            baseline = checkpoint(graph, f"Approve SQLite {version} connection lifecycle")
    return dict(versions=reports, rejected_changes=refused, mizume_sha256=sha256(binary.read_bytes()).hexdigest())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-close-") as tmp:
        result = run(args.binary.resolve(), args.archives.resolve(), Path(tmp).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
