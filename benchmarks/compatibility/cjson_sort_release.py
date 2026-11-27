"""Compare an actual cJSON public API addition and correction at native release gates."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.cjson_sort_probe import observe
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import (
    SHARED_COMPILER_OPTIONS, exported_symbols, library_identity_flag, library_name,
)
from benchmarks.recovery.literal_repair_replay import call


VERSIONS = {
    "1.4.7": "d320a180be80726d13b399b17dcaf226484dc362a8d7a1c6a9a9e3bd8eb184fd",
    "1.5.0": "27a0031be64c9755bceacad3351d74147af02f23531e9c42f411a0873b743b8d",
    "1.7.8": "e2544bd48d98005b1d0f7dc8a02e1559f9d303b9d8120f130362a40b548bcfcd",
    "1.7.9": "7a5c8595ea6cd1f3c8c9b8fc549bc93acccf91c57d0ee4a4c9b56fe8dbd6153d",
}
OLD, ADDED, BROKEN, FIXED = VERSIONS
HERE = Path(__file__).resolve().parent
SIGNATURE = dict(params=["const_u8_bytes"], returns="i32")
VIEWS = {"sort_folded": {"mode": "stream", "state": "folded"},
         "sort_sensitive": {"mode": "stream", "state": "sensitive"}}
KEYS = ("baZ", "cBa", "bYXa", "AbCd", "abc", "aZ", "Xc", "Zbca")
ALIAS = "sort_sensitive_compat"


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def prepare(root, inputs):
    archives = root / "archives"
    archives.mkdir()
    libraries = {}
    for version, expected in VERSIONS.items():
        source = inputs / f"cjson-{version}.tar.gz"
        assert digest(source) == expected, source
        files = root / version
        files.mkdir()
        command(["tar", "-xf", source, "--strip-components=1", "-C", files], root)
        flags = ["-DCJSON_SORT_SENSITIVE"] if version != OLD else []
        objects = []
        for file in (files / "cJSON.c", files / "cJSON_Utils.c", HERE / "cjson_sort_bridge.c"):
            output = files / f"{file.stem}.o"
            command(["clang", "-std=c17", "-O2", "-fPIC", "-fvisibility=hidden",
                     "-I", files, *flags, "-c", file, "-o", output], files)
            objects.append(output)
        archive = files / "operations.a"
        command(["ar", "rcs", archive, *objects], files)
        pinned = archives / f"{digest(archive)}.a"
        archive.rename(pinned)
        libraries[version] = pinned
    return libraries


def contract():
    for keys in KEYS:
        assert len(set(keys.lower())) == len(keys) <= 4
    return {
        f"keys_{i}": dict(input={"keys": keys}, trace=[dict(kind="end")], state={
            "folded": list(map(ord, sorted(keys, key=str.lower))),
            "sensitive": list(map(ord, sorted(keys))),
        })
        for i, keys in enumerate(KEYS)
    }


def append_sort(edits, symbol, *, backend=None, archive=None, delegate=None):
    params = [edits.node("parameter", name="keys", ty="byte_view")]
    args = [edits.read(params[0])]
    if delegate is None:
        imported = edits.node("c_import", symbol=backend, signature=SIGNATURE, archive=dict(dependency=archive))
        expr = edits.node("unsafe_c_call", **{"import": imported}, args=args)
    else:
        expr = edits.node("call", function=delegate, args=args)
    function = edits.function(symbol, params, expr)
    exported = edits.node("c_export", symbol=symbol, function=function, signature=SIGNATURE)
    return function, exported


def mizume(root, binary, archives, probe, cases):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("sort.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    initial = GraphEdits()
    dependency = initial.node("native_archive", name="cjson", sha256=archives[OLD].stem)
    folded, abi = append_sort(initial, "sort_folded", backend="cjson_sort_folded", archive=dependency)
    module = initial.node("module", name="key_order", functions=[folded], exports=[folded])
    initial.node("requirement", statement="Keep a single key", retained=True, targets=[abi],
                 inputs=[list(b"x")], expected_result=ord("x"))
    initial.commit(binary, graph)
    base = checkpoint(graph, "Approve the original sort adapter")
    scope = dict(module=module, abi_from=abi)
    baseline = dict(baseline=dict(file=approval.name))
    strict = dict(baseline, set_views={"sort_sensitive": VIEWS["sort_sensitive"]})

    def save(receipt):
        approval.write_text(json.dumps(receipt["event_contract"], separators=(",", ":")))
        git(root, "add", "--", approval.name)
        return checkpoint(graph, "Approve the checked graph and observations")

    def update(version):
        return dict(op="replace", id=dependency, node=dict(kind="native_archive", name="cjson",
                                                           sha256=archives[version].stem))

    def add(name, *, delegate=None):
        snapshot = json.loads(graph.read_bytes())
        existing = snapshot["nodes"][str(module)]
        edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
        function, _ = append_sort(edits, name, backend="cjson_sort_sensitive", archive=dependency, delegate=delegate)
        members = dict(existing, functions=[*existing["functions"], function], exports=[*existing["exports"], function])
        return [*edits.requests[1:], dict(op="replace", id=module, node=members)]

    def deliver(label, events, edits=(), *, dry=False, reject=None, selection=None):
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=base, native_probe=dict(
            probe, c_exports_using=scope, events=events, export_event_contract=True,
        ))))
        prior = graph.read_bytes()
        artifact = root / library_name(label)
        request = dict(revision=json.loads(prior)["revision"], edits=list(edits), output=artifact.name, dry_run=dry)
        if selection is not None:
            request["selection"] = selection
        reply, result = call(binary, graph, "deliver", request)
        if reject is not None:
            assert graph.read_bytes() == prior and not artifact.exists() and reply["isError"], result
            issue, = result["diagnostics"]
            assert issue["code"] == reject, issue
            return issue
        assert not reply["isError"] and result["artifact"]["status"] == ("verified" if dry else "published"), result
        if dry:
            assert graph.read_bytes() == prior and not artifact.exists()
        else:
            assert digest(artifact) == result["native_probe"]["artifact_sha256"]
        return result

    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives[OLD].parent),
                                 "MIZUME_RELEASE_POLICY": str(policy)}):
        receipt = deliver("baseline", dict(cases=cases, views={"sort_folded": VIEWS["sort_folded"]},
                                           follow_exports=True))
        base = save(receipt["native_probe"])
        assumed = deliver("incorrect_alias", baseline, add("sort_sensitive", delegate=folded),
                          dry=True)["native_probe"]
        assert assumed["inherited_event_views"] == {"sort_sensitive": "sort_folded"}
        approved_alias = deliver("reject_incorrect_alias", strict, add("sort_sensitive", delegate=folded),
                                 reject="release_probe_event_mismatch")
        assert approved_alias["release_probe_events"]["state"] == "sensitive"
        unclassified = deliver("missing_view", baseline, [update(ADDED), *add("sort_sensitive")],
                               reject="missing_release_probe_view")
        mismatches = {}
        for version in (ADDED, BROKEN):
            issue = deliver(f"failed_{version}", strict, [update(version), *add("sort_sensitive")],
                            reject="release_probe_event_mismatch")
            mismatches[version] = issue["release_probe_events"]
            assert mismatches[version]["view"] == "sort_sensitive"
        versions = (ADDED, BROKEN, FIXED)
        shared = add("sort_sensitive")
        candidates = [dict(name="cjson_" + version.replace(".", "_"), edits=[update(version)])
                      for version in versions]
        result = deliver("corrected", strict, shared, selection=dict(candidates=candidates))
        selection = result["release_selection"]
        assert selection["selected"] == candidates[-1]["name"]
        trials = [dict(version=version, status=row["status"]) for version, row in
                  zip(versions, selection["candidates"], strict=True)]
        assert [row["status"] for row in trials] == ["rejected", "rejected", "passed"]
        for version, row in zip(versions[:-1], selection["candidates"][:-1], strict=True):
            issue, = row["diagnostics"]
            assert issue["release_probe_events"] == mismatches[version]

        def edits_bytes(edits, candidates):
            return len(json.dumps(dict(edits=edits, selection=dict(candidates=candidates)),
                                  separators=(",", ":")).encode())

        repeated = [dict(candidate, edits=[*shared, *candidate["edits"]]) for candidate in candidates]
        comparison = dict(selected=FIXED, trials=trials, shared_edits=len(shared), candidate_edits=len(candidates),
                          edit_payload_bytes=edits_bytes(shared, candidates),
                          repeated_edit_payload_bytes=edits_bytes([], repeated))
        fixed = result["native_probe"]
        assert fixed["checked_event_cases"] == 2 * len(cases)
        base = save(fixed)
        rolled_back = deliver("rollback", baseline, [update(BROKEN)], reject="release_probe_event_mismatch")
        assert rolled_back["release_probe_events"] == mismatches[BROKEN]
        nodes = json.loads(graph.read_bytes())["nodes"]
        sensitive, = [node["function"] for node in nodes.values() if node.get("symbol") == "sort_sensitive"]
        alias = deliver("compatible", baseline, add(ALIAS, delegate=sensitive))["native_probe"]
        assert alias["checked_event_cases"] == 3 * len(cases)
        assert alias["inherited_event_views"] == {ALIAS: "sort_sensitive"}
    return dict(assumed_alias=assumed["inherited_event_views"], assumed_cases=assumed["checked_event_cases"],
                explicit_alias_error=approved_alias["release_probe_events"],
                unclassified=unclassified["code"], upstream_faults=mismatches,
                selection=comparison, corrected_cases=fixed["checked_event_cases"],
                after_alias=alias["checked_event_cases"])


def control_source(arm, mapping):
    modes = sorted(set(mapping.values()))
    if arm == "rust":
        sources = [f'unsafe extern "C" {{ fn cjson_sort_{mode}(p: *const u8, n: usize) -> i32; }}'
                   for mode in modes]
        for symbol, mode in mapping.items():
            sources.extend((
                "#[unsafe(no_mangle)]",
                f'pub unsafe extern "C" fn {symbol}(p: *const u8, n: usize) -> i32 {{ '
                f'unsafe {{ cjson_sort_{mode}(p, n) }} }}',
            ))
    else:
        sources = ["#include <stdint.h>", "#include <stddef.h>"]
        sources.extend(f'extern "C" int32_t cjson_sort_{mode}(const uint8_t *, size_t);' for mode in modes)
        sources.extend(f'extern "C" int32_t {symbol}(const uint8_t *p, size_t n) {{ return cjson_sort_{mode}(p, n); }}'
                       for symbol, mode in mapping.items())
    return "\n".join(sources) + "\n"


def controls(root, archives, cases):
    inputs = {name: case["input"] for name, case in cases.items()}
    stages = (
        ("original", OLD, {"sort_folded": "folded"}, {}),
        ("wrong_alias", ADDED, {"sort_folded": "folded", "sort_sensitive": "sensitive"}, {"sort_sensitive": "folded"}),
        ("added", ADDED, {"sort_folded": "folded", "sort_sensitive": "sensitive"}, {}),
        ("still_broken", BROKEN, {"sort_folded": "folded", "sort_sensitive": "sensitive"}, {}),
        ("corrected", FIXED, {"sort_folded": "folded", "sort_sensitive": "sensitive"}, {}),
        ("alias", FIXED, {"sort_folded": "folded", "sort_sensitive": "sensitive", ALIAS: "sensitive"}, {}),
    )
    results = {}
    for arm in ("rust", "cpp"):
        build = root / arm
        build.mkdir()
        published = build / "published"
        published.mkdir()
        rows = {}
        for name, version, approved, fault in stages:
            source = build / (f"{name}.rs" if arm == "rust" else f"{name}.cpp")
            source.write_text(control_source(arm, dict(approved, **fault)))
            image = build / library_name(name)
            identity = library_identity_flag(image.name)
            archive = archives[version]
            if arm == "rust":
                args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                        "-C", f"link-arg={identity}", "-C", f"link-arg={archive}"]
            else:
                args = ["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS, identity, source, archive]
            command([*args, "-o", image], build)
            assert exported_symbols(image) == approved.keys(), (arm, name)
            artifact_digest = digest(image)
            observations = observe(image, approved, inputs)
            assert digest(image) == artifact_digest
            errors = {symbol: [key for key, item in results.items() if item["state"] != cases[key]["state"][approved[symbol]]]
                      for symbol, results in observations.items()}
            assert not errors["sort_folded"]
            if name in ("wrong_alias", "added", "still_broken"):
                assert errors["sort_sensitive"] and "keys_0" in errors["sort_sensitive"]
            else:
                assert all(not failed for failed in errors.values())
            accepted = not any(errors.values())
            output = published / image.name
            if accepted:
                os.link(image, output)
                assert digest(output) == artifact_digest
            assert output.exists() == accepted
            rows[name] = dict(mismatches=errors, published=accepted)
        results[arm] = rows
    assert results["rust"] == results["cpp"]
    for rows in results.values():
        selected, = [version for name, version, _, _ in stages
                     if name in {"added", "still_broken", "corrected"} and rows[name]["published"]]
        assert selected == FIXED
    return results


def run(root, binary, inputs):
    archives = prepare(root, inputs)
    observer = root / "sort-probe"
    observer.write_text("#!/usr/bin/env python3\n" + (HERE / "cjson_sort_probe.py").read_text())
    observer.chmod(0o755)
    cases = contract()
    probe = dict(executable=str(observer), sha256=digest(observer))
    return dict(keys=KEYS, mizume=mizume(root / "mizume", binary, archives, probe, cases),
                source_controls=controls(root, archives, cases))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-cjson-release-") as path:
        result = run(Path(path).resolve(), args.binary.resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
