"""Replay independent output-contract revisions across four native fmt releases."""

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import file_digest, sha256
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


def generator_for(root, cases):
    output = json.dumps(cases, separators=(",", ":"), sort_keys=True)
    identity = sha256(output.encode()).hexdigest()
    path = root / f"generator-{identity}"
    path.write_text("#!/usr/bin/env python3\nfrom pathlib import Path\nimport sys\n"
                    + f"Path(sys.argv[1]).write_bytes({output.encode()!r})\n")
    path.chmod(0o755)
    return identity, dict(executable=str(path), sha256=digest(path))


def mizume(root, binary, archives, probe, stages, *, generated=False):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("fmt.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    dependency, coverage = seed(binary, graph, archives[OLD])
    anchor = checkpoint(graph, "Pin the initial formatting adapter")
    pinned = dict(baseline=dict(file=approval.name))
    initial = dict(cases=contract(), follow_exports=True,
                   views={name: dict(mode="stream", state=group) for name, group in ROOT_VIEWS.items()})
    rows = {}
    approved_cases = contract()
    previous_generator = None

    def ship(stage, version, events, **programs):
        native_probe = dict(probe, c_exports_using=coverage, events=events,
                            export_event_contract=True, **programs)
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=anchor,
                                          native_probe=native_probe)))
        previous = graph.read_bytes()
        snapshot = json.loads(previous)
        archive = dict(kind="native_archive", name="fmt", sha256=archives[version].stem)
        edits = [] if snapshot["nodes"][str(dependency)] == archive else [dict(
            op="replace", id=dependency, node=archive,
        )]
        image = root / library_name(stage)
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives[OLD].parent),
                                     "MIZUME_RELEASE_POLICY": str(policy)}):
            reply, result = call(binary, graph, "deliver",
                                 dict(revision=snapshot["revision"], edits=edits, output=image.name))
        if reply["isError"]:
            assert graph.read_bytes() == previous and not image.exists(), result
            issue, = result["diagnostics"]
            return issue
        assert result["artifact"]["status"] == "published", result
        summary = result["native_probe"]
        assert digest(image) == summary["artifact_sha256"]
        assert summary["inherited_event_views"] == {"report_number_compat": "report_number"}
        return summary

    def retain(stage, summary):
        approval.write_text(json.dumps(summary["event_contract"], separators=(",", ":")))
        git(root, "add", "--", approval.name)
        return checkpoint(graph, f"Approve {stage}")

    def generated_policy(source, revisions):
        case_hash, program = generator_for(root, source)
        programs = dict(case_generator=program)
        if previous_generator is None:
            events = dict(initial, cases={}, generated_cases_sha256=case_hash)
        elif program != previous_generator:
            events = dict(baseline=dict(pinned["baseline"], revise_generated_states={
                name: sorted(groups) for name, groups in revisions.items()
            }), replace_generated_cases_sha256=case_hash)
            programs["previous_case_generator"] = previous_generator
        else:
            events = pinned
        return events, programs, case_hash

    for stage, version, _, revisions, expected in stages:
        programs = {}
        if generated:
            proposed = amend(approved_cases, revisions)
            events, programs, case_hash = generated_policy(proposed, revisions)
            if stage == "padding_approved":
                mutations = {
                    "unauthorized_state": (proposed, {}),
                    "dropped_case": ({name: case for name, case in proposed.items() if name != "fractional"}, revisions),
                    "changed_input": (dict(proposed, fractional=dict(proposed["fractional"], input={"value": "2.25"})), revisions),
                    "changed_trace": (dict(proposed, fractional=dict(proposed["fractional"], trace=[
                        dict(kind="value", channel="extra", value=1), dict(kind="end"),
                    ])), revisions),
                    "unused_approval": (proposed, dict(revisions, fractional={"padded": []})),
                }
                for label, (cases, scope) in mutations.items():
                    altered, executables, _ = generated_policy(cases, scope)
                    issue = ship(label, version, altered, **executables)
                    assert issue["code"] == "release_probe_contract_changed", (label, issue)
                    rows[label] = dict(published=False, diagnostic=issue["code"])
                wrong = dict(programs, previous_case_generator=programs["case_generator"])
                issue = ship("wrong_previous_corpus", version, events, **wrong)
                assert issue["code"] == "release_probe_generated_cases_changed", issue
                rows["wrong_previous_corpus"] = dict(published=False, diagnostic=issue["code"])
                issue = ship("missing_previous_generator", version, events,
                             case_generator=programs["case_generator"])
                assert issue["code"] == "invalid_release_probe_case_generator", issue
                rows["missing_previous_generator"] = dict(published=False, diagnostic=issue["code"])
        else:
            events = initial if stage == "initial" else dict(pinned, **({"revise_states": revisions} if revisions else {}))
        summary = ship(stage, version, events, **programs)
        if expected is not None:
            assert summary.get("revised_event_states", {}) == {case: sorted(groups) for case, groups in revisions.items()}
            if generated:
                data = summary["event_contract"]["events"]
                assert data["cases"] == {} and data["generated_cases_sha256"] == case_hash
                approved_cases = expected
                previous_generator = programs["case_generator"]
            else:
                assert summary["event_contract"]["events"]["cases"] == expected
            anchor = retain(stage, summary)
            rows[stage] = dict(published=True, checked=summary["checked_event_cases"],
                               revised_states=summary.get("revised_event_states", {}))
        else:
            assert summary["code"] == "release_probe_event_mismatch", summary
            rows[stage] = dict(published=False, mismatch=summary["release_probe_events"])

    if generated:
        extra = dict(input={"value": "2.25"}, trace=[dict(kind="end")],
                     state={"alternate": list(b"2.25"), "padded": list(b"00002.25")})
        events, programs, case_hash = generated_policy(dict(approved_cases, extra_fraction=extra), {})
        summary = ship("generated_case_addition", ALTERNATE, events, **programs)
        assert summary["checked_event_cases"] == (len(approved_cases) + 1) * len(ALL_VIEWS), summary
        assert summary["event_contract"]["events"]["generated_cases_sha256"] == case_hash
        assert "revised_event_states" not in summary
        rows["generated_case_addition"] = dict(published=True, checked=summary["checked_event_cases"])
        anchor = retain("generated_case_addition", summary)
        following = ship("replay_added_case", ALTERNATE, pinned, case_generator=programs["case_generator"])
        assert following["checked_event_cases"] == summary["checked_event_cases"]
        rows["replay_added_case"] = dict(published=True, checked=following["checked_event_cases"])
    return rows


def control_source(arm, views=ALL_VIEWS):
    if arm == "cpp":
        params = "uint8_t* output, size_t capacity, const uint8_t* input, size_t size"
        lines = ["#include <stdint.h>", "#include <stddef.h>"]
        lines.extend(f'extern "C" int32_t fmt_{group}({params});' for group in ROOT_VIEWS.values())
        lines.extend(f'extern "C" __attribute__((visibility("default"))) int32_t {symbol}({params}) {{ '
                     f'return fmt_{group}(output, capacity, input, size); }}' for symbol, group in views.items())
    else:
        params = "output: *mut u8, capacity: usize, input: *const u8, size: usize"
        lines = ['unsafe extern "C" {']
        lines.extend(f"    fn fmt_{group}({params}) -> i32;" for group in ROOT_VIEWS.values())
        lines.append("}")
        for symbol, group in views.items():
            lines.extend(("#[unsafe(no_mangle)]", f'pub unsafe extern "C" fn {symbol}({params}) -> i32 {{ '
                          f'unsafe {{ fmt_{group}(output, capacity, input, size) }} }}'))
    return "\n".join(lines) + "\n"


def link_control(arm, source, archive, output):
    if arm == "rust":
        runtime = "-lstdc++" if LINUX else "-lc++"
        args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                "-C", f"link-arg={archive}", "-C", f"link-arg={runtime}"]
    else:
        args = ["clang++", "-O2", "-fvisibility=hidden", *SHARED_COMPILER_OPTIONS, source, archive]
    command([*args, "-o", output], source.parent)
    assert exported_symbols(output) == ALL_VIEWS.keys(), (arm, output)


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
            link_control(arm, source, archive, image)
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


def run(root, binary, sources, *, generated=False):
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
    kernel = mizume(root / "mizume", binary, archives, specification, stages, generated=generated)
    source = controls(root, archives, stages)
    for name, expected in source["cpp"].items():
        applied = kernel[name]
        assert applied["published"] == expected["published"]
        if "mismatch" in applied:
            mismatch = applied["mismatch"]
            assert mismatch["case"] in expected["mismatches"][mismatch["view"]]
    return dict(mizume=kernel, source_controls=source)


def check_api_alias(root, binary, sources):
    archive = prepare(root, sources)[ALTERNATE]
    control = root / "control.cpp"
    control.write_text(control_source("cpp"))
    image = root / library_name("source-control")
    link_control("cpp", control, archive, image)
    cases = {"negative_scientific": {"value": "-1e100"}}
    expected = {"report_number": b"-1.e+100", "report_column": b"-01e+100"}
    observed = observe(image, expected, cases)
    assert {name: bytes(views["negative_scientific"]["state"])
            for name, views in observed.items()} == expected, observed

    graph = root / "fmt.spg.json"
    seed(binary, graph, archive)
    snapshot = json.loads(graph.read_bytes())
    exports = {node["symbol"]: int(node_id) for node_id, node in snapshot["nodes"].items()
               if node["kind"] == "c_export"}
    edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
    saved = {}
    inputs = list(struct.pack("=d", -1e100))
    for name, output in expected.items():
        saved[name] = edit.node("requirement", targets=[exports[name]], retained=True,
                                statement="Keep the formatted bytes and count", expected_result=len(output),
                                inputs=[{"output":{"initial":[0] * CAPACITY,
                                    "expected":list(output.ljust(CAPACITY, b"\x00"))}}, inputs])
    edit.commit(binary, graph)
    selector = dict(module="reports", names=list(expected),
                    case=dict(from_requirement=saved["report_column"]))
    reply, view = call(binary, graph, "overview", dict(selector, view="public_c_api"))
    verdicts = {entry["symbol"]: entry["saved_example"] for entry in view["exports"]}
    assert not reply["isError"] and verdicts == {
        "report_number": dict(status="differs", id=saved["report_number"]),
        "report_column": dict(status="matches", id=saved["report_column"]),
    }, view
    alias = "report_requested"
    request = dict(selector, symbol=alias, inherit_examples=True)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archive.parent)}):
        reply, receipt = call(binary, graph, "alias_c_export", request)
        assert not reply["isError"] and receipt["status"] == "applied", receipt
        assert receipt["source"] == exports["report_column"] and receipt["verified_requirements_count"] == 4
        assert receipt["verified_alias_examples_count"] == 1
        built = root / library_name("alias")
        reply, result = call(binary, graph, "build", dict(artifact="dylib", output=built.name))
        assert not reply["isError"], result
    after = observe(built, [*exports, alias], cases)
    assert after[alias] == observed["report_column"] and after[alias] != observed["report_number"]
    assert all(after[name] == outcome for name, outcome in observed.items()), after
    def compact(value):
        return len(json.dumps(value, separators=(",", ":")).encode())

    return dict(fmt=ALTERNATE, input="-1e100", output={name: value.decode() for name, value in expected.items()},
                returned_count=8, verdicts=verdicts, request=request, receipt=receipt,
                case_request_bytes=compact(dict(selector, view="public_c_api")),
                case_response_bytes=compact(view), alias_request_bytes=compact(request),
                alias_response_bytes=compact(receipt))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--generated", action="store_true", help="carry a case generator across releases")
    modes.add_argument("--check-api-alias", action="store_true", help="select an alias by saved output bytes")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fmt-state-") as path:
        inputs = Path(path).resolve(), args.binary.resolve(), args.archives.resolve()
        result = check_api_alias(*inputs) if args.check_api_alias else run(*inputs, generated=args.generated)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
