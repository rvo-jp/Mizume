"""Approve a checked cJSON ordering candidate without rebuilding it."""

from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.compatibility.cjson_sort_probe import observe
from benchmarks.compatibility.cjson_sort_release import (
    ADDED, BROKEN, FIXED, HERE, OLD, VIEWS, append_sort, contract, controls, digest, prepare,
)
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.support import GraphEdits, ROOT, git
from benchmarks.migration.retained_preflight import confirmation, project
from benchmarks.native.native_format import library_name


def comparison(binary, root, archives, probe, cases, order):
    root.mkdir()
    graph, header, policy = (root / name for name in ("sort.spg.json", "provider.h", "policy.json"))
    edits = GraphEdits()
    archive = edits.node("native_archive", name="cjson", sha256=archives[OLD].stem)
    folded, boundary = append_sort(edits, "sort_folded", backend="cjson_sort_folded", archive=archive)
    module = edits.node("module", name="key_order", functions=[folded], exports=[folded])
    edits.node("requirement", statement="Keep a single key", retained=True, targets=[boundary],
               inputs=[list(b"x")], expected_result=ord("x"))
    edits.commit(binary, graph)
    git(root, "init", "--quiet")
    header.write_text("#include <stdint.h>\n#include <stddef.h>\n"
                      "int32_t cjson_sort_folded(const uint8_t *, size_t);\n"
                      "int32_t cjson_sort_sensitive(const uint8_t *, size_t);\n")
    git(root, "add", header.name)
    baseline = checkpoint(graph, "Approve the old adapter and fixed provider declarations")
    coverage = dict(module=module, abi_from=boundary)
    native_probe = dict(probe, c_exports_using=coverage, export_event_contract=True)
    observation = dict(cases=cases, follow_exports=True, views={"sort_folded": VIEWS["sort_folded"]})
    policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=baseline,
                                     native_probe=dict(native_probe, events=observation))))
    environment = dict(MIZUME_NATIVE_ARCHIVES=str(archives[OLD].parent))
    with project(binary, graph, policy, **environment) as call:
        old, _ = call(dict(revision=1, edits=[], output=library_name("old")))
    reference = root / "events.json"
    reference.write_text(json.dumps(old["native_probe"]["event_contract"]))
    git(root, "add", reference.name)
    baseline = checkpoint(graph, "Approve the baseline contract")

    events = dict(baseline=dict(file=reference.name), set_views={"sort_sensitive": VIEWS["sort_sensitive"]})
    offered_versions = (ADDED, BROKEN, FIXED)
    providers = [dict(
        archive=archive, sha256=archives[version].stem, commit=baseline,
        header=header.name, files=[header.name],
        return_from=[dict(export=name, **{"import": f"cjson_{name}"}) for name in VIEWS],
    ) for version in offered_versions]
    policy.write_text(json.dumps(dict(
        format=1, artifact="dylib", preserve_from=baseline, retain_native_preflight=True,
        native_headers=providers, native_probe=dict(native_probe, events=events, retain_preflight=True),
    )))
    original = graph.read_bytes()
    before = json.loads(original)
    edits = GraphEdits(1, before["next_id"])
    sensitive, _ = append_sort(edits, "sort_sensitive", backend="cjson_sort_sensitive", archive=archive)
    shared = [*edits.requests[1:],
              dict(op="replace", id=module, node=dict(before["nodes"][str(module)], functions=[folded, sensitive],
                                                      exports=[folded, sensitive]))]
    candidates = [dict(name="cjson_" + version.replace(".", "_"), edits=[dict(
        op="replace", id=archive, node=dict(kind="native_archive", name="cjson", sha256=archives[version].stem),
    )]) for version in offered_versions]
    output = root / library_name("release")
    request = dict(revision=1, edits=shared, output=output.name, selection=dict(candidates=candidates))
    records = {}
    accepted = None
    for mode in order:
        graph.write_bytes(original)
        output.unlink(missing_ok=True)
        with project(binary, graph, policy, **environment) as call:
            if mode == "retained":
                preview, preview_ms = call(dict(request, dry_run=True, retain_preflight=True))
                assert preview["artifact"]["status"] == "verified" and not output.exists()
                assert graph.read_bytes() == original and "event_contract" not in preview["native_probe"]
                submitted = confirmation(preview)
            else:
                preview_ms = None
                submitted = request
            receipt, approval_ms = call(submitted)
        data = output.read_bytes()
        binary_hash = digest(output)
        assert receipt["artifact"]["status"] == "published"
        assert receipt["native_probe"]["artifact_sha256"] == binary_hash
        assert receipt["native_probe"]["checked_event_cases"] == 2 * len(cases)
        assert receipt["release_selection"]["selected"] == candidates[-1]["name"]
        trials = receipt["release_selection"]["candidates"]
        assert [item["status"] for item in trials] == ["rejected", "rejected", "passed"]
        assert {item["diagnostics"][0]["code"] for item in trials[:-1]} == {"release_probe_event_mismatch"}
        assert json.loads(graph.read_text())["nodes"][str(archive)]["sha256"] == archives[FIXED].stem
        assert receipt["native_headers"] == [
            dict(archive=archive, checked_import_symbols=2, checked_export_results=2)
        ]
        independent = output.with_stem(mode)
        independent.write_bytes(data)
        observations = observe(independent, VIEWS, {name: case["input"] for name, case in cases.items()})
        for symbol, sequence in observations.items():
            for name, result in sequence.items():
                assert result["state"] == cases[name]["state"][VIEWS[symbol]["state"]]
        receipt.pop("preflight_sha256", None)
        current = (receipt, graph.read_bytes(), data)
        accepted = accepted or current
        assert accepted == current
        records[mode] = dict(preview_ms=preview_ms, approval_ms=approval_ms,
                             approval_bytes=len(json.dumps(submitted, separators=(",", ":")).encode()),
                             artifact_sha256=binary_hash, independent_checks=2 * len(cases))
    return records


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-cjson-approve-") as path:
        root = Path(path).resolve()
        archives = prepare(root, args.archives.resolve())
        code = root / "sort-probe"
        code.write_text("#!/usr/bin/env python3\n" + (HERE / "cjson_sort_probe.py").read_text())
        code.chmod(0o755)
        probe = dict(executable=str(code), sha256=digest(code))
        cases = contract()
        runs = [comparison(args.binary.resolve(), root / f"trial-{i}", archives, probe, cases,
                           ("retained", "direct") if i % 2 else ("direct", "retained"))
                for i in range(args.repetitions)]
        existing_tools = controls(root, archives, cases)
    values = {mode: median(run[mode]["approval_ms"] for run in runs) for mode in ("direct", "retained")}
    print(json.dumps(dict(approval_ms=values, preview_ms=median(run["retained"]["preview_ms"] for run in runs),
                          identical=True, runs=runs, source_controls=existing_tools), indent=2))


if __name__ == "__main__":
    main()
