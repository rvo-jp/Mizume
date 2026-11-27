"""Choose a native Parquet query policy using approved results and observed work."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import parquet_order as parquet
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import (
    SHARED_COMPILER_OPTIONS, installed_names, library_identity_flag, library_name, loader_name,
)
from benchmarks.recovery.literal_repair_replay import call


CASES = ("int96", "legacy_int96", "legacy_nan")
MODES = {"full": 0, "ordered": 1, "unchecked": 2}
METRIC = "row_group_reads"


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def compile_archives(root, assets, fixtures, *, offline):
    project = root / "parquet-source"
    project.mkdir()
    for name in ("Cargo.toml", "Cargo.lock", "reader.rs", "pruning.rs"):
        copyfile(parquet.SOURCE / name, project / name)
    with (project / "Cargo.toml").open("a") as manifest:
        manifest.write('\n[lib]\nname = "parquet_order_query"\ncrate-type = ["staticlib"]\npath = "pruning.rs"\n')
        # Remove unused Chrono code before linking the archive from the three host languages.
        manifest.write('\n[profile.release]\nlto = "fat"\ncodegen-units = 1\n')
    for name in CASES:
        copyfile(fixtures[name], project / f"{name}.parquet")
    archives = {}
    with patch.dict(os.environ, {"MIZUME_PARQUET_FIXTURES": str(project)}):
        for version, feature in (("59.0.0", "legacy"), ("60.2.0", "modern")):
            options = ["--offline"] if offline else []
            parquet.command(["cargo", "build", "--release", "--lib", "--locked",
                             "--no-default-features", "--features", feature, *options], project)
            archive = project / "target/release/libparquet_order_query.a"
            published = assets / f"{digest(archive)}.a"
            archive.rename(published)
            archives[version] = published
    return archives


def initial_graph(binary, graph, archive):
    edits = GraphEdits()
    package = edits.node("native_archive", name="Parquet", sha256=archive.stem)
    declaration = edits.node("c_import", symbol="run_parquet_query",
                             signature=dict(params=["i32", "i32", "i32"], returns="i32"),
                             archive=dict(dependency=package))
    strategy = edits.integer(MODES["full"])
    indices = edits.parameters(("file", "ordinal"))
    result = edits.node("unsafe_c_call", **{"import": declaration}, args=[strategy, *map(edits.read, indices)])
    query = edits.function("query", indices, result)
    identity = edits.function("product_version", [], edits.integer(1))
    edits.node("module", name="parquet_api", functions=[query, identity], exports=[query, identity])
    edits.node("c_export", symbol="query", function=query, arity=2)
    sentinel = edits.node("c_export", symbol="product_version", function=identity, arity=0)
    edits.node("requirement", statement="Keep the public product version query", retained=True,
               targets=[sentinel], inputs=[], expected_result=1)
    edits.commit(binary, graph)
    return package, strategy


def approve(root, project, graph):
    # This independent full-scan reference was produced by the published Arrow C++ reader.
    reference = json.loads((ROOT / "docs/measurements/parquet-order.json").read_text())["cpp-26.0.1"]
    answers = [reference[name]["full_scan_results"] for name in CASES]
    cases = {
        f"file_{file_number}_query_{ordinal}": [
            dict(kind="value", channel="matches", value=matches), dict(kind="end"),
        ]
        for file_number, values in enumerate(answers) for ordinal, matches in enumerate(values)
    }
    events = dict(cases=cases, views={"queries": {"mode": "stream"}})
    contract = project / "approved-query-results.json"
    contract.write_text(json.dumps(dict(events=events)))
    git(project, "init", "--quiet")
    git(project, "add", "--", contract.name)
    commit = checkpoint(graph, "Approve query results against the independent full scan")
    observer = root / "observe"
    source = (parquet.SOURCE / "pruning_probe.py").read_text()
    observer.write_text(f"#!/usr/bin/env python3\nQUERIES = {tuple(map(len, answers))!r}\n" + source)
    observer.chmod(0o755)
    stored = json.loads(git(project, "show", f"{commit}:{contract.name}").stdout)["events"]
    assert stored == events
    policy = project / "host-policy.json"
    pinned_events = dict(baseline=dict(file=contract.name))
    settings = dict(
        format=1, artifact="dylib", preserve_from=commit,
        native_probe=dict(executable=str(observer), sha256=digest(observer), metrics=True,
                          events=pinned_events, export_event_contract=True),
    )
    policy.write_text(json.dumps(settings))
    event_policy_bytes = {
        name: len(json.dumps(settings, separators=(",", ":")).encode("utf-8"))
        for name, settings in (("inline", dict(events, **pinned_events)), ("pinned", pinned_events))
    }
    return policy, settings, contract, observer, stored, event_policy_bytes


def inspect(candidate, observer, work):
    metric_file, event_file = (work / name for name in ("metrics.json", "events.json"))
    parquet.command([observer, candidate, metric_file, event_file], work)
    return json.loads(metric_file.read_text()), json.loads(event_file.read_text())


def edits_for(archive, package, strategy, number):
    return [
        dict(op="replace", id=package, node=dict(kind="native_archive", name="Parquet", sha256=archive.stem)),
        dict(op="replace", id=strategy, node=dict(kind="i32", value=number)),
    ]


def select_mizume(binary, graph, phase, archive, package, strategy):
    before = json.loads(graph.read_text())
    output = graph.with_name(library_name(phase))
    candidates = [dict(name=name, edits=edits_for(archive, package, strategy, number))
                  for name, number in MODES.items()]
    request = dict(revision=before["revision"], output=output.name, edits=[],
                   selection=dict(metric=METRIC, candidates=candidates))
    reply, result = call(binary, graph, "deliver", request)
    assert not reply["isError"] and result["artifact"]["status"] == "published", result
    selection = result["release_selection"]
    assert result["artifact"]["sha256"] == result["native_probe"]["artifact_sha256"] == digest(output)
    after = json.loads(graph.read_text())
    assert before["revision"] + 1 == after["revision"]
    assert after["nodes"][str(package)]["sha256"] == archive.stem
    assert after["nodes"][str(strategy)]["value"] == MODES[selection["selected"]]
    return selection, output, result["native_probe"]["event_contract"]


def compile_control(arm, work, archive, mode, output):
    identity = library_identity_flag(output.name)
    if arm == "rust":
        source = work / "query.rs"
        source.write_text(
            'unsafe extern "C" { fn run_parquet_query(mode: i32, file: i32, ordinal: i32) -> i32; }\n'
            '#[unsafe(no_mangle)]\npub extern "C" fn query(file: i32, ordinal: i32) -> i32 {\n'
            f'    unsafe {{ run_parquet_query({mode}, file, ordinal) }}\n'
            '}\n')
        args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                "-C", f"link-arg={archive}", "-C", f"link-arg={identity}"]
    else:
        source = work / "query.cpp"
        source.write_text(
            'extern "C" int run_parquet_query(int mode, int file, int ordinal);\n'
            f'extern "C" int query(int file, int ordinal) {{ return run_parquet_query({mode}, file, ordinal); }}\n')
        args = ["clang++", "-O2", *SHARED_COMPILER_OPTIONS, identity, source, archive]
    parquet.command([*args, "-o", output], work)


def select_control(arm, work, archive, observer, approval):
    work.mkdir()
    target = work / library_name("selected")
    checked = {}
    trials = {}
    for mode, number in MODES.items():
        stage = work / mode
        stage.mkdir()
        candidate = stage / target.name
        compile_control(arm, stage, archive, number, candidate)
        before = digest(candidate)
        metrics, results = inspect(candidate, observer, stage)
        assert digest(candidate) == before
        assert results.keys() == {"queries"} and results["queries"].keys() == approval["cases"].keys()
        assert metrics.keys() == {METRIC} and type(metrics[METRIC]) is int and metrics[METRIC] >= 0
        eligible = results["queries"] == approval["cases"]
        trials[mode] = dict(reads=metrics[METRIC], eligible=eligible)
        if eligible:
            checked[mode] = (metrics[METRIC], candidate, before)
    best = min(trial[0] for trial in checked.values())
    winner, = (name for name, trial in checked.items() if trial[0] == best)
    _, candidate, baseline = checked[winner]
    assert digest(candidate) == baseline
    os.link(candidate, target)
    assert digest(target) == baseline
    assert installed_names(target) == [loader_name(target.name)]
    return dict(trials=trials, selected=winner)


def measure(root, binary, archives):
    project = root / "project"
    project.mkdir()
    graph = project / "product.spg.json"
    stages = (("initial", "59.0.0", 15), ("upgrade", "60.2.0", 13), ("rollback", "59.0.0", 15))
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(next(iter(archives.values())).parent)}):
        package, strategy = initial_graph(binary, graph, archives[stages[0][1]])
        policy, settings, contract, observer, approval, event_policy_bytes = approve(root, project, graph)
        results = {}
        approved_rounds = []
        for phase, version, expected_reads in stages:
            work = root / phase
            work.mkdir()
            archive = archives[version]
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                selected, output, event_contract = select_mizume(binary, graph, phase, archive, package, strategy)
            assert event_contract["events"] == dict(approval, follow_exports=False), event_contract
            assert len(event_contract["graph_sha256"]) == 64
            metrics, events = inspect(output, observer, work)
            assert events == {"queries": approval["cases"]} and metrics == {METRIC: expected_reads}
            assert selected["selected"] == "ordered" and selected["value"] == expected_reads
            trials = {row["name"]: dict(reads=row["metrics"][METRIC], eligible=row["status"] == "passed")
                      for row in selected["candidates"]}
            assert trials == dict(full=dict(reads=16, eligible=True), ordered=dict(reads=expected_reads, eligible=True),
                                  unchecked=dict(reads=1, eligible=False))
            rejected, = [row for row in selected["candidates"] if row["name"] == "unchecked"]
            reason, = rejected["diagnostics"]
            assert reason["code"] == "release_probe_event_mismatch"
            controls = {arm: select_control(arm, work / arm, archive, observer, approval)
                        for arm in ("rust", "cpp")}
            assert all(arm == dict(trials=trials, selected="ordered") for arm in controls.values())
            results[phase] = dict(version=version, mizume=dict(trials=trials, selected="ordered",
                                  rejected=reason["release_probe_events"]), **controls)
            if phase != stages[-1][0]:
                contract.write_text(json.dumps(event_contract, separators=(",", ":")))
                git(project, "add", "--", contract.name)
                settings["preserve_from"] = checkpoint(graph, f"Approve Parquet after {phase}")
                policy.write_text(json.dumps(settings))
                approved_rounds.append(phase)
    return dict(approved_cases=len(approval["cases"]), event_policy_bytes=event_policy_bytes,
                phases=results, reused_approval_after=approved_rounds)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-parquet-pruning-release-") as temp:
        root = Path(temp).resolve()
        assets = root / "archives"
        assets.mkdir()
        fixtures = parquet.prepare_fixtures(args.fixtures.resolve(), root)
        archives = compile_archives(root, assets, fixtures, offline=args.offline)
        results = measure(root, args.binary.resolve(), archives)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
