"""Choose a native Parquet query policy using approved results and observed work."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from math import isnan
import operator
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
MODES = {"full": 0, "ordered": 1, "unchecked": 2, "wrong_row": 3}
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
    parameters = ("file", "operation", "day", "low", "high")
    declaration = edits.node("c_import", symbol="run_parquet_query",
                             signature=dict(params=["i32"] * (1 + len(parameters)), returns="i32"),
                             archive=dict(dependency=package))
    strategy = edits.integer(MODES["full"])
    indices = edits.parameters(parameters)
    result = edits.node("unsafe_c_call", **{"import": declaration}, args=[strategy, *map(edits.read, indices)])
    query = edits.function("query", indices, result)
    identity = edits.function("product_version", [], edits.integer(1))
    edits.node("module", name="parquet_api", functions=[query, identity], exports=[query, identity])
    edits.node("c_export", symbol="query", function=query, arity=len(indices))
    sentinel = edits.node("c_export", symbol="product_version", function=identity, arity=0)
    edits.node("requirement", statement="Keep the public product version query", retained=True,
               targets=[sentinel], inputs=[], expected_result=1)
    edits.commit(binary, graph)
    return package, strategy


def reference_cases(root, fixtures, wheels):
    reference = parquet.build_cpp_reader(root, wheels, "26.0.1")
    data = []
    for name in CASES:
        parquet.observe(reference, fixtures[name])
        raw = parquet.read_rows(reference, fixtures[name])
        decode = parquet.decimal if name == "legacy_nan" else parquet.chronological
        data.append(list(map(decode, raw)))

    def timestamp(file, operation, value):
        day, nanos = value
        return dict(file=file, operation=operation, day=day, nanos=nanos)

    compare = {"equal": operator.eq, "less": operator.lt, "at_least": operator.ge}

    def approved_case(query):
        file, operation = query["file"], query["operation"]
        if operation == "is_nan":
            matches = isnan
        else:
            value = float(query["value"]) if file == 2 else (query["day"], query["nanos"])
            test = compare[operation]

            def matches(row):
                return test(row, value)

        trace = [dict(kind="value", channel="row_index", value=index)
                 for index, row in enumerate(data[file]) if matches(row)]
        return dict(input=query, trace=[*trace, dict(kind="end")])

    times = (*parquet.TIMESTAMPS, (parquet.EARLY[0] - 1, 0), (parquet.NEXT_DAY[0] + 1, 0))
    initial = {f"file_{file}_query_{i}": approved_case(timestamp(file, "equal", value))
               for file in (0, 1) for i, value in enumerate(times)}
    decimal_cases = [dict(file=2, operation="equal", value=value) for value in ("1", "0.5", "2")]
    decimal_cases.append(dict(file=2, operation="is_nan"))
    initial.update({f"file_2_query_{i}": approved_case(spec) for i, spec in enumerate(decimal_cases)})
    added = {
        name: approved_case(query) for name, query in (
            ("modern_before_next_day", timestamp(0, "less", parquet.NEXT_DAY)),
            ("legacy_at_or_after_late", timestamp(1, "at_least", parquet.LATE)),
            ("decimal_below_lower_bound", dict(file=2, operation="less", value="0.5")),
            ("modern_before_earliest", timestamp(0, "less", parquet.EARLY)),
            ("decimal_at_least_two", dict(file=2, operation="at_least", value="2")),
        )
    }
    return initial, added


def approve(root, project, graph, cases):
    events = dict(cases=cases, views={"queries": {"mode": "stream"}})
    contract = project / "approved-query-results.json"
    contract.write_text(json.dumps(dict(events=events)))
    git(project, "init", "--quiet")
    git(project, "add", "--", contract.name)
    commit = checkpoint(graph, "Approve query results against the independent full scan")
    observer = root / "observe"
    source = (parquet.SOURCE / "pruning_probe.py").read_text()
    observer.write_text("#!/usr/bin/env python3\n" + source)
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
    return policy, settings, contract, observer, event_policy_bytes


def inspect(candidate, observer, work, approval):
    metric_file, event_file, inputs_file = (work / name for name in ("metrics.json", "events.json", "inputs.json"))
    inputs_file.write_text(json.dumps({name: case["input"] for name, case in approval["cases"].items()}))
    parquet.command([observer, candidate, metric_file, event_file, inputs_file], work)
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
            'unsafe extern "C" { fn run_parquet_query(mode: i32, file: i32, op: i32, day: i32, low: i32, high: i32) -> i32; }\n'
            '#[unsafe(no_mangle)]\npub extern "C" fn query(file: i32, op: i32, day: i32, low: i32, high: i32) -> i32 {\n'
            f'    unsafe {{ run_parquet_query({mode}, file, op, day, low, high) }}\n'
            '}\n')
        args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                "-C", f"link-arg={archive}", "-C", f"link-arg={identity}"]
    else:
        source = work / "query.cpp"
        source.write_text(
            'extern "C" int run_parquet_query(int mode, int file, int op, int day, int low, int high);\n'
            f'extern "C" int query(int file, int op, int day, int low, int high) {{ return run_parquet_query({mode}, file, op, day, low, high); }}\n')
        args = ["clang++", "-O2", *SHARED_COMPILER_OPTIONS, identity, source, archive]
    parquet.command([*args, "-o", output], work)


def select_control(arm, work, archive, observer, approval):
    work.mkdir()
    target = work / library_name("selected")
    checked = {}
    trials = {}
    expected = {name: case["trace"] for name, case in approval["cases"].items()}
    for mode, number in MODES.items():
        stage = work / mode
        stage.mkdir()
        candidate = stage / target.name
        compile_control(arm, stage, archive, number, candidate)
        before = digest(candidate)
        metrics, results = inspect(candidate, observer, stage, approval)
        assert digest(candidate) == before
        assert results.keys() == {"queries"} and results["queries"].keys() == expected.keys()
        assert metrics.keys() == {METRIC} and type(metrics[METRIC]) is int and metrics[METRIC] >= 0
        eligible = results["queries"] == expected
        if mode == "wrong_row":
            observed_counts = {name: len(trace) for name, trace in results["queries"].items()}
            assert observed_counts == {name: len(trace) for name, trace in expected.items()} and not eligible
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


def measure(root, binary, archives, initial, added):
    project = root / "project"
    project.mkdir()
    graph = project / "product.spg.json"
    stages = (("initial", "59.0.0", 15), ("upgrade", "60.2.0", 16), ("rollback", "59.0.0", 19))
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(next(iter(archives.values())).parent)}):
        package, strategy = initial_graph(binary, graph, archives[stages[0][1]])
        policy, settings, contract, observer, event_policy_bytes = approve(root, project, graph, initial)
        observer_hashes = set()
        results = {}
        for phase, version, expected_reads in stages:
            work = root / phase
            work.mkdir()
            archive = archives[version]
            options = settings["native_probe"]
            observer_hashes.add(digest(observer))
            assert options["sha256"] in observer_hashes
            if phase == "upgrade":
                options["events"]["add_cases"] = added
            approved = json.loads(
                git(project, "show", f"{settings['preserve_from']}:{contract.name}").stdout
            )["events"]
            approved["cases"].update(options["events"].get("add_cases", {}))
            expected_cases = initial if phase == "initial" else {**initial, **added}
            assert approved["cases"] == expected_cases
            policy.write_text(json.dumps(settings))
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                selected, output, event_contract = select_mizume(binary, graph, phase, archive, package, strategy)
            assert event_contract["events"] == dict(approved, follow_exports=False), event_contract
            assert len(event_contract["graph_sha256"]) == 64
            metrics, events = inspect(output, observer, work, approved)
            expected = {name: case["trace"] for name, case in expected_cases.items()}
            assert events == {"queries": expected} and metrics == {METRIC: expected_reads}
            assert selected["selected"] == "ordered" and selected["value"] == expected_reads
            trials = {row["name"]: dict(reads=row["metrics"][METRIC], eligible=row["status"] == "passed")
                      for row in selected["candidates"]}
            assert trials == {
                "full": dict(reads=len(expected_cases), eligible=True),
                "ordered": dict(reads=expected_reads, eligible=True),
                "unchecked": dict(reads=1, eligible=False),
                "wrong_row": dict(reads=len(expected_cases), eligible=False),
            }, trials
            rejected = {}
            for candidate in selected["candidates"]:
                if candidate["status"] == "rejected":
                    reason, = candidate["diagnostics"]
                    assert reason["code"] == "release_probe_event_mismatch"
                    rejected[candidate["name"]] = reason["release_probe_events"]
            wrong_row = rejected["wrong_row"]
            assert wrong_row["actual"]["channel"] == wrong_row["expected"]["channel"] == "row_index"
            assert wrong_row["actual"]["value"] != wrong_row["expected"]["value"]
            controls = {arm: select_control(arm, work / arm, archive, observer, approved)
                        for arm in ("rust", "cpp")}
            assert all(arm == dict(trials=trials, selected="ordered") for arm in controls.values())
            results[phase] = dict(version=version, checked_cases=len(expected_cases),
                                  mizume=dict(trials=trials, selected="ordered", rejected=rejected), **controls)
            if phase != stages[-1][0]:
                contract.write_text(json.dumps(event_contract, separators=(",", ":")))
                git(project, "add", "--", contract.name)
                settings["preserve_from"] = checkpoint(graph, f"Approve Parquet after {phase}")
                options["events"].pop("add_cases", None)
    assert len(observer_hashes) == 1
    return dict(reference="Arrow C++ 26.0.1 full scan", approved_cases_added=len(added), observer_versions=len(observer_hashes),
                event_policy_bytes=event_policy_bytes, phases=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("wheels", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-parquet-pruning-release-") as temp:
        root = Path(temp).resolve()
        assets = root / "archives"
        assets.mkdir()
        fixtures = parquet.prepare_fixtures(args.fixtures.resolve(), root)
        initial, added = reference_cases(root, fixtures, args.wheels.resolve())
        archives = compile_archives(root, assets, fixtures, offline=args.offline)
        results = measure(root, args.binary.resolve(), archives, initial, added)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
