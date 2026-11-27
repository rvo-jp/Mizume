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
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.test_release_probe import compile_probe
from benchmarks.native.native_format import library_name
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
        edits.node("c_export", symbol=name, function=function, arity=1)
    sentinel = edits.function("version_api", [], edits.integer(7))
    functions.append(sentinel)
    export = edits.node("c_export", symbol="version_api", function=sentinel, arity=0)
    edits.node("requirement", statement="Keep the compatibility entry point available",
               retained=True, targets=[export], inputs=[], expected_result=7)
    edits.node("module", name="SQLx", functions=functions, exports=functions)
    edits.commit(binary, graph)
    return dependency


def event(sequence_value):
    kind, number = sequence_value.split(":")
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


def run(root, binary, *, offline):
    archives, digests = prepare_ffi(root, offline=offline)
    graph, policy = root / "release.spg.json", root / "approval.json"
    adapter = "".join(f"static const char *{name}[] = {{{', '.join(map(json.dumps, entries))}}};\n"
                      for name, entries in (("VIEWS", sqlx.APIS), ("CASES", sqlx.SCENARIOS)))
    probe = compile_probe(root, "sqlx-probe", adapter + (sqlx.FIXTURE / "probe.c").read_text())
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
        dependency = adapter_graph(binary, graph, digests[sqlx.OLD])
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
    return dict(baseline=dict(sqlx=sqlx.OLD, code=rejected["code"], difference=details),
                release=dict(sqlx=sqlx.FIXED, checked_event_cases=count, status=report["artifact"]["status"]))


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
