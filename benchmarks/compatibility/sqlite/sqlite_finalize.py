"""Check the SQLite statement outcome after RETURNING has produced a row."""

from argparse import ArgumentParser
from contextlib import closing, contextmanager
import ctypes as c
from hashlib import sha256, sha3_256
import json
import os
from pathlib import Path
from shutil import copyfile
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from benchmarks.compatibility.sqlite.sqlite_json_formats import RELEASES
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name, loader_name
from benchmarks.recovery.literal_repair_replay import call


BASE = Path(__file__).parent
SCENARIOS = ("unlocked", "blocked_at_finish", "unlocked_after_row", "duplicate_key", "unavailable")
ROW = 100
EXPECTED = ((0, [1, 2]), (5, [1]), (0, [1, 2]), (19, [1]), (-77, []))


def build(archives, root, assets, version, *, release, threadsafe,
          fixture_source=BASE / "sqlite_finalize_fixture.c"):
    distribution, checksum = release
    prefix = f"sqlite-amalgamation-{distribution}"
    root.mkdir()
    with ZipFile(archives / f"{prefix}.zip") as bundle:
        sqlite = bundle.read(f"{prefix}/sqlite3.c")
        if sha3_256(sqlite).hexdigest() != checksum:
            raise ValueError("SQLite source does not match the published digest", version)
        (root / "sqlite3.c").write_bytes(sqlite)
        (root / "sqlite3.h").write_bytes(bundle.read(f"{prefix}/sqlite3.h"))
    source, fixture = root / "sqlite3.o", root / "fixture.o"
    command(["clang", "-std=c17", "-O1", "-fPIC", f"-DSQLITE_THREADSAFE={threadsafe}", "-DSQLITE_OMIT_LOAD_EXTENSION",
             "-c", root / "sqlite3.c", "-o", source], root)
    command(["clang", "-std=c17", "-O2", "-fPIC", "-Wall", "-Wextra", "-Werror", "-I", root,
             "-c", fixture_source, "-o", fixture], root)
    archive = root / "sqlite.a"
    command(["ar", "-rcs", archive, source, fixture], root)
    digest = sha256(archive.read_bytes()).hexdigest()
    approved = assets / f"{digest}.a"
    archive.rename(approved)
    reference = root / library_name("reference")
    command(["clang", *SHARED_COMPILER_OPTIONS, source, fixture, "-o", reference], root)
    return approved, reference


@contextmanager
def isolated_case(root):
    previous = Path.cwd()
    with TemporaryDirectory(dir=root) as tmp:
        os.chdir(tmp)
        try:
            yield
        finally:
            os.chdir(previous)


def inspect_rows():
    if not Path("statement.sqlite").exists():
        return []
    with closing(sqlite3.connect("file:statement.sqlite?mode=ro", uri=True)) as observer:
        return [value for value, in observer.execute("SELECT id FROM jobs ORDER BY id")]


def bind(image, symbol, result, *params):
    function = getattr(image, symbol)
    function.restype = result
    function.argtypes = params
    return function


def raw_results(reference, version):
    library = c.CDLL(str(reference))
    assert bind(library, "sqlite3_libversion", c.c_char_p)().decode() == version
    acquire = bind(library, "fixture_statement", c.c_void_p, c.c_int)
    finish = bind(library, "fixture_complete", c.c_int)
    unlock = bind(library, "fixture_maybe_unlock", c.c_int, c.c_int)
    step = bind(library, "sqlite3_step", c.c_int, c.c_void_p)
    reset = bind(library, "sqlite3_reset", c.c_int, c.c_void_p)
    finalize = bind(library, "sqlite3_finalize", c.c_int, c.c_void_p)
    observations = {}
    for label, close in (("finalize", finalize), ("reset", reset)):
        cases = {}
        for mode, name in enumerate(SCENARIOS[:-1]):
            with isolated_case(reference.parent):
                statement = acquire(mode)
                assert statement
                stepped = step(statement)
                assert unlock(mode) == 0
                closed = close(statement)
                finalizing = finalize(statement) if label == "reset" else None
                assert finalizing in (0, None)
                assert finish() == 0
                rows = inspect_rows()
                assert (closed, rows) == EXPECTED[mode], (mode, stepped, closed, rows)
                assert stepped == (19 if mode == 3 else ROW)
                cases[name] = dict(step=stepped, completion=closed, persisted_rows=rows)
                if finalizing is not None:
                    cases[name]["finalize_after_reset"] = finalizing
        observations[label] = cases
    return observations


def graph_for(binary, path, header, digest):
    edits = GraphEdits()
    archive = edits.node("native_archive", name="SQLite", sha256=digest)
    pinned = dict(dependency=archive)
    resource_node = dict(kind="c_resource", c_tag="sqlite3_stmt", acquire="fixture_statement", acquire_params=["i32"],
                         release="sqlite3_finalize", release_returns="i32", require_release_result=True, archive=pinned)
    resource = edits.node(**resource_node)
    step, unlock, close = range(edits.next_id, edits.next_id + 3)
    edits.next_id += 3
    edits.requests.append(dict(op="import_c_header", header=header, imports=[
        dict(symbol="sqlite3_step", arguments=[dict(kind="resource", parameter=0, resource=resource)]),
        dict(symbol="fixture_maybe_unlock", archive=pinned, arguments=[dict(kind="value", parameter=0)]),
        dict(symbol="fixture_complete", archive=pinned, arguments=[]),
    ]))
    mode, = edits.parameters(["mode"])
    result = edits.node("let", name="result", ty="i32", value=edits.integer(-77))
    completed = edits.node("let", name="completion", ty="i32", value=edits.integer(0))
    unlocked = edits.node("let", name="unlock", ty="i32", value=edits.integer(0))
    scope_node = dict(kind="with_c_resource", resource=resource, args=[edits.read(mode)], body=0,
                      on_unavailable=0, release_result=completed)
    scope = edits.node(**scope_node)

    def invoke(imported, args, **fields):
        return edits.node("unsafe_c_call", args=args, **{"import": imported}, **fields)

    def assign(binding, value):
        return edits.node("set", binding=binding, value=value)

    def branch(condition, then, otherwise=()):
        return edits.node("if", condition=condition, then_block=edits.node("block", statements=list(then)),
                          else_block=edits.node("block", statements=list(otherwise)))

    success = edits.node("block", statements=[assign(result, invoke(step, [], scope=scope)),
                                               assign(unlocked, invoke(unlock, [edits.read(mode)]))])
    scope_node.update(body=success, on_unavailable=edits.node("block", statements=[]))
    edits.requests.append(dict(op="replace", id=scope, node=scope_node))
    use_completion = branch(edits.binary("equal", edits.read(unlocked), edits.integer(0)),
                            [assign(result, edits.read(completed))], [assign(result, edits.read(unlocked))])
    after_row = branch(edits.binary("equal", edits.read(result), edits.integer(ROW)), [use_completion])
    cleanup = edits.node("let", name="cleanup", ty="i32", value=invoke(close, []))
    clean = branch(edits.binary("equal", edits.read(result), edits.integer(0)), [assign(result, edits.read(cleanup))])
    body = edits.node("block", statements=[result, completed, unlocked, scope, after_row, cleanup, clean])
    function = edits.node("function", name="statement_result", params=[mode], body=body,
                          returns="i32", result=edits.read(result))
    export = edits.node("c_export", symbol="statement_result", function=function, arity=1)
    edits.node("module", name="transactions", functions=[function], exports=[function])
    for number, name in enumerate(SCENARIOS):
        edits.node("requirement", statement=f"Preserve the complete result for the {name} scenario", targets=[export],
                   retained=True, inputs=[number], expected_result=EXPECTED[number][0])
    edits.commit(binary, path)
    return archive, (resource, resource_node), (scope, scope_node)


def check_product(path):
    product = c.CDLL(str(path))
    status = bind(product, "statement_result", c.c_int, c.c_int)
    observations = {}
    for mode, name in enumerate(SCENARIOS):
        with isolated_case(path.parent):
            verdict = status(mode)
            rows = inspect_rows()
            assert (verdict, rows) == EXPECTED[mode], (mode, verdict, rows)
            observations[name] = dict(result=verdict, persisted_rows=rows)
    return observations


def compare_sources(root, archive, *, control="sqlite_finalize_control", inspect=check_product):
    observations = {}
    for tool, extension in (("cpp", "cpp"), ("rust", "rs")):
        image = root / library_name(f"control-{tool}")
        linker = ("-Wl,-soname," if LINUX else "-Wl,-install_name,") + loader_name(image.name)
        source = BASE / f"{control}.{extension}"
        if tool == "cpp":
            command(["clang++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", *SHARED_COMPILER_OPTIONS,
                     "-I", root, source, archive, linker, "-o", image], root)
        else:
            command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", "-D", "warnings", source,
                     "-C", f"link-arg={archive}", "-C", f"link-arg={linker}", "-o", image], root)
        observations[tool] = inspect(image)
    return observations


def verify_refusals(binary, graph, resource, scope, revision):
    resource_id, resource_node = resource
    scope_id, scope_node = scope
    omitted = dict(op="replace", id=scope_id, node={name: value for name, value in scope_node.items() if name != "release_result"})
    relaxed = dict(op="replace", id=resource_id, node=dict(resource_node, require_release_result=False))
    snapshot = graph.read_bytes()
    output = library_name("bad")
    codes = []
    for changes, expected in (((omitted,), "missing_c_release_result"), ((relaxed, omitted), "function_example_failed")):
        reply, result = call(binary, graph, "deliver", dict(revision=revision, output=output, edits=changes))
        assert reply["isError"], result
        assert [diagnostic["code"] for diagnostic in result["diagnostics"]] == [expected], result
        assert graph.read_bytes() == snapshot and not graph.with_name(output).exists()
        codes.append(expected)
    return codes


def run(binary, archives, root, *, releases=RELEASES, threadsafe=0):
    project, assets = root / "project", root / "archives"
    project.mkdir()
    assets.mkdir()
    graph, policy = project / "job.spg.json", root / "approval.json"
    git(project, "init", "--quiet")
    baseline, revision, results = None, 1, {}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        for version, release in releases.items():
            work = root / version
            archive, reference = build(archives, work, assets, version, release=release, threadsafe=threadsafe)
            raw = raw_results(reference, version)
            headers = project / version
            headers.mkdir()
            copyfile(work / "sqlite3.h", headers / "sqlite3.h")
            copyfile(BASE / "sqlite_finalize_fixture.h", headers / "fixture.h")
            names = [f"{version}/fixture.h", f"{version}/sqlite3.h"]
            git(project, "add", "--", *names)
            git(project, "commit", "--quiet", "-m", f"Approve the SQLite {version} declarations")
            approval = git(project, "rev-parse", "HEAD").stdout.strip()
            if baseline is None:
                dependency, resource, scope = graph_for(binary, graph, names[0], archive.stem)
                edits = []
            else:
                edits = [dict(op="update_native_archive", id=dependency, header=names[0], sha256=archive.stem)]
            policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=baseline, native_headers=[
                dict(archive=dependency, sha256=archive.stem, commit=approval, header=names[0], files=names),
            ])))
            output = library_name(f"statement-{version}")
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                if baseline is None:
                    refusals = verify_refusals(binary, graph, resource, scope, revision)
                reply, receipt = call(binary, graph, "deliver", dict(revision=revision, output=output, edits=edits))
            assert not reply["isError"] and receipt["artifact"]["status"] == "published", receipt
            assert len(receipt["verified_requirements"]) == len(SCENARIOS)
            assert receipt["native_headers"] == [dict(archive=dependency, checked_import_symbols=5)], receipt
            if baseline:
                assert receipt["preservation"]["checks"]["old_examples"]["passed"] == len(SCENARIOS), receipt
                assert receipt["refactorings"] == [dict(edit=0, native_archive=dependency, checked_import_symbols=5)]
            product = check_product(project / output)
            controls = compare_sources(work, archive)
            assert all(observed == product for observed in controls.values())
            results[version] = dict(native=raw, result=product, agreeing_controls=sorted(controls),
                                    publication_edits=len(edits), checked_import_symbols=5)
            revision = receipt["revision"]
            baseline = checkpoint(graph, f"Approve completed statements using SQLite {version}")
    return dict(versions=results, rejected_missing_result=refusals,
                mizume_sha256=sha256(binary.read_bytes()).hexdigest())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-finalize-") as tmp:
        report = run(args.binary.resolve(), args.archives.resolve(), Path(tmp).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
