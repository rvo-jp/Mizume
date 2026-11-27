"""Replay independent output-contract revisions across four native fmt releases."""

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import file_digest
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.fmt_state_probe import CAPACITY, observe
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, exported_symbols, library_name
from benchmarks.recovery.literal_repair_replay import call


HERE = Path(__file__).resolve().parent
DIGESTS = {
    "7.1.3": "5cae7072042b3043e12d53d50ef404bbb76949dad1de368d7f993a15c8c05ecc",
    "8.0.0": "7bce0e9e022e586b178b150002e7c2339994e3c2bbe44027e9abb0d60f9cce83",
    "9.1.0": "5dea48d1fcddc3ec571ce2058e13910a0d4a6bab4cc09a809d8b1dd1c88ae6f2",
    "10.0.0": "ede1b6b42188163a3f2e0f25ad5c0637eca564bd8df74d02e31a311dd6b37ad8",
}
OLD, PADDING, INTERMEDIATE, ALTERNATE = DIGESTS
FAULT = "10.0.0_fault"
SIGNATURE = dict(params=["mutable_u8_bytes", "const_u8_bytes"], returns="i32")
ROOT_VIEWS = {"report_number": "alternate", "report_column": "padded"}
ALL_VIEWS = dict(ROOT_VIEWS, report_number_compat="alternate")
OLD_CASES = {
    "positive_inf": ("inf", "inf", "00000inf"),
    "negative_inf": ("-inf", "-inf", "0000-inf"),
    "nan": ("nan", "nan", "00000nan"),
    "positive_integer": ("1.0", "1.0", "00000001"),
    "negative_integer": ("-12.0", "-12.0", "-0000012"),
    "zero": ("0.0", "0.0", "00000000"),
    "negative_zero": ("-0.0", "-0.0", "-0000000"),
    "fractional": ("1.125", "1.125", "0001.125"),
    "scientific_large": ("1e23", "1.e+23", "0001e+23"),
    "scientific_small": ("1e-12", "1.e-12", "0001e-12"),
}


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def contract():
    return {
        name: dict(input={"value": value}, trace=[{"kind": "end"}],
                   state={"alternate": list(alternate.encode()), "padded": list(padded.encode())})
        for name, (value, alternate, padded) in OLD_CASES.items()
    }


def padding_revision():
    return {name: {"padded": list(OLD_CASES[name][1].rjust(8).encode())}
            for name in ("positive_inf", "negative_inf", "nan")}


def alternate_revision():
    return {name: {"alternate": list(OLD_CASES[name][1][:-1].encode())}
            for name in ("positive_integer", "negative_integer", "zero", "negative_zero")}


def amend(cases, revisions):
    revised = deepcopy(cases)
    for name, groups in revisions.items():
        revised[name]["state"].update(groups)
    return revised


def prepare(root, sources):
    archives = root / "archives"
    archives.mkdir()
    built = {}
    for version, expected in DIGESTS.items():
        source = sources / f"fmt-{version}.tar.gz"
        assert digest(source) == expected, source
        directory = root / version
        directory.mkdir()
        command(["tar", "-xf", source, "--strip-components=1", "-C", directory], root)
        variants = (version, FAULT) if version == ALTERNATE else (version,)
        for name in variants:
            obj, archive = (directory / f"{name}.{ext}" for ext in ("o", "a"))
            flag = ["-DMIZUME_INJECT_FORMAT_REGRESSION"] if name == FAULT else []
            command(["clang++", "-std=c++17", "-O2", "-fPIC", "-fvisibility=hidden",
                     "-Wno-deprecated-declarations", "-Wno-deprecated-literal-operator",
                     "-I", directory / "include", *flag, "-c", HERE / "fmt_state_bridge.cpp", "-o", obj], root)
            command(["ar", "rcs", archive, obj], root)
            pinned = archives / f"{digest(archive)}.a"
            archive.rename(pinned)
            built[name] = pinned
    return built


def seed(binary, graph, archive):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="fmt", sha256=archive.stem)
    functions = []
    for symbol, group in ROOT_VIEWS.items():
        imported = edits.node("c_import", symbol="fmt_" + group, signature=SIGNATURE,
                              archive=dict(dependency=dependency))
        params = [edits.node("parameter", name="output", ty="byte_output"),
                  edits.node("parameter", name="value", ty="byte_view")]
        render = edits.node("unsafe_c_call", **{"import": imported}, args=list(map(edits.read, params)))
        function = edits.function(symbol, params, render)
        functions.append(function)
        boundary = edits.node("c_export", symbol=symbol, function=function, signature=SIGNATURE)
        if group == "alternate":
            abi = boundary
            edits.node("c_export", symbol="report_number_compat", function=function, signature=SIGNATURE)
            initial = [0] * CAPACITY
            expected = list(b"1.125") + initial[5:]
            edits.node("requirement", statement="Preserve a representative fractional value", retained=True,
                       targets=[abi], inputs=[dict(output=dict(initial=initial, expected=expected)),
                                               list(struct.pack("=d", 1.125))], expected_result=5)
    module = edits.node("module", name="reports", functions=functions, exports=functions)
    edits.commit(binary, graph)
    return dependency, dict(module=module, abi_from=abi)


def mizume(root, binary, archives, probe, stages):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("fmt.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    dependency, coverage = seed(binary, graph, archives[OLD])
    anchor = checkpoint(graph, "Pin the initial formatting adapter")
    pinned = dict(baseline=dict(file=approval.name))
    initial = dict(cases=contract(), follow_exports=True,
                   views={name: dict(mode="stream", state=group) for name, group in ROOT_VIEWS.items()})
    rows = {}
    for stage, version, _, revisions, expected in stages:
        events = initial if stage == "initial" else dict(pinned, **({"revise_states": revisions} if revisions else {}))
        native_probe = dict(probe, c_exports_using=coverage, events=events, export_event_contract=True)
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=anchor, native_probe=native_probe)))
        previous = graph.read_bytes()
        revision = json.loads(previous)["revision"]
        edits = [] if stage == "initial" else [dict(op="replace", id=dependency, node=dict(
            kind="native_archive", name="fmt", sha256=archives[version].stem,
        ))]
        image = root / library_name(stage)
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives[OLD].parent),
                                     "MIZUME_RELEASE_POLICY": str(policy)}):
            reply, result = call(binary, graph, "deliver", dict(revision=revision, edits=edits, output=image.name))
        if expected:
            assert not reply["isError"] and result["artifact"]["status"] == "published", result
            summary = result["native_probe"]
            assert digest(image) == summary["artifact_sha256"]
            assert summary["inherited_event_views"] == {"report_number_compat": "report_number"}
            assert summary.get("revised_event_states", {}) == {case: sorted(groups) for case, groups in revisions.items()}
            assert summary["event_contract"]["events"]["cases"] == expected
            approval.write_text(json.dumps(summary["event_contract"]))
            git(root, "add", "--", approval.name)
            anchor = checkpoint(graph, f"Approve {stage}")
            rows[stage] = dict(published=True, checked=summary["checked_event_cases"],
                               revised_states=summary.get("revised_event_states", {}))
        else:
            assert reply["isError"] and graph.read_bytes() == previous and not image.exists(), result
            issue, = result["diagnostics"]
            assert issue["code"] == "release_probe_event_mismatch", issue
            rows[stage] = dict(published=False, mismatch=issue["release_probe_events"])
    return rows


def control_source(arm):
    if arm == "cpp":
        params = "uint8_t* output, size_t capacity, const uint8_t* input, size_t size"
        lines = ["#include <stdint.h>", "#include <stddef.h>"]
        lines.extend(f'extern "C" int32_t fmt_{group}({params});' for group in ROOT_VIEWS.values())
        lines.extend(f'extern "C" __attribute__((visibility("default"))) int32_t {symbol}({params}) {{ '
                     f'return fmt_{group}(output, capacity, input, size); }}' for symbol, group in ALL_VIEWS.items())
    else:
        params = "output: *mut u8, capacity: usize, input: *const u8, size: usize"
        lines = ['unsafe extern "C" {']
        lines.extend(f"    fn fmt_{group}({params}) -> i32;" for group in ROOT_VIEWS.values())
        lines.append("}")
        for symbol, group in ALL_VIEWS.items():
            lines.extend(("#[unsafe(no_mangle)]", f'pub unsafe extern "C" fn {symbol}({params}) -> i32 {{ '
                          f'unsafe {{ fmt_{group}(output, capacity, input, size) }} }}'))
    return "\n".join(lines) + "\n"


def controls(root, archives, stages):
    results = {}
    for arm in ("cpp", "rust"):
        directory = root / arm
        directory.mkdir()
        git(directory, "init", "--quiet")
        approval = directory / "approved.json"
        checkpoint_id = None
        published = directory / "published"
        published.mkdir()
        source = directory / ("adapter.rs" if arm == "rust" else "adapter.cpp")
        source.write_text(control_source(arm))
        binaries = {}
        for version, archive in archives.items():
            image = directory / library_name(version)
            if arm == "rust":
                runtime = "-lstdc++" if LINUX else "-lc++"
                args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                        "-C", f"link-arg={archive}", "-C", f"link-arg={runtime}"]
            else:
                args = ["clang++", "-O2", "-fvisibility=hidden", *SHARED_COMPILER_OPTIONS, source, archive]
            command([*args, "-o", image], directory)
            assert exported_symbols(image) == ALL_VIEWS.keys(), (arm, version, exported_symbols(image))
            binaries[version] = image
        rows = {}
        for stage, version, expected_mismatches, revisions, expected in stages:
            candidate = binaries[version]
            original = digest(candidate)
            if checkpoint_id is None:
                approved = contract()
            else:
                approved = json.loads(git(directory, "show", f"{checkpoint_id}:{approval.name}").stdout)
            revised = amend(approved, revisions)
            inputs = {name: case["input"] for name, case in revised.items()}
            observed = observe(candidate, ALL_VIEWS, inputs)
            mismatches = {symbol: sorted(name for name, case in output.items()
                                         if case != dict(trace=revised[name]["trace"],
                                                         state=revised[name]["state"][ALL_VIEWS[symbol]]))
                          for symbol, output in observed.items()}
            mismatches = {symbol: cases for symbol, cases in mismatches.items() if cases}
            assert mismatches == expected_mismatches, (arm, stage, mismatches)
            assert digest(candidate) == original
            accepted = not mismatches
            if accepted:
                assert revised == expected
                output = published / library_name(stage)
                os.link(candidate, output)
                assert digest(output) == original
                approval.write_text(json.dumps(revised))
                git(directory, "add", "--", approval.name)
                git(directory, "commit", "--allow-empty", "--quiet", "-m", f"Approve {stage}")
                checkpoint_id = git(directory, "rev-parse", "HEAD").stdout.strip()
            rows[stage] = dict(published=accepted, mismatches=mismatches)
        results[arm] = rows
    assert results["cpp"] == results["rust"]
    return results


def run(root, binary, sources):
    archives = prepare(root, sources)
    probe = root / "fmt-probe"
    probe.write_text("#!/usr/bin/env python3\n" + (HERE / "fmt_state_probe.py").read_text())
    probe.chmod(0o755)
    base, padding, alternate = contract(), padding_revision(), alternate_revision()
    after_padding = amend(base, padding)
    after_alternate = amend(after_padding, alternate)
    by_column = {"report_column": sorted(padding)}
    by_number = {symbol: sorted(alternate) for symbol in ("report_number", "report_number_compat")}
    out_of_scope = {symbol: ["scientific_large"] for symbol in by_number}
    stages = (
        ("initial", OLD, {}, {}, base),
        ("padding_unapproved", PADDING, by_column, {}, None),
        ("padding_approved", PADDING, {}, padding, after_padding),
        ("next_version", INTERMEDIATE, {}, {}, after_padding),
        ("alternate_unapproved", ALTERNATE, by_number, {}, None),
        ("unrelated_fault", FAULT, out_of_scope, alternate, None),
        ("alternate_approved", ALTERNATE, {}, alternate, after_alternate),
        ("rollback", INTERMEDIATE, by_number, {}, None),
    )
    specification = dict(executable=str(probe), sha256=digest(probe))
    kernel = mizume(root / "mizume", binary, archives, specification, stages)
    source = controls(root, archives, stages)
    for name, applied in kernel.items():
        expected = source["cpp"][name]
        assert applied["published"] == expected["published"]
        if "mismatch" in applied:
            mismatch = applied["mismatch"]
            assert mismatch["case"] in expected["mismatches"][mismatch["view"]]
    return dict(mizume=kernel, source_controls=source)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fmt-state-") as path:
        result = run(Path(path).resolve(), args.binary.resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
