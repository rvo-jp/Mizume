"""Select one native fmt adapter using two individually ambiguous saved cases."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from statistics import median
import struct
from subprocess import run as run_process
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.fmt_state_probe import CAPACITY, observe
from benchmarks.compatibility.fmt_state_revisions import ALTERNATE, DIGESTS, SIGNATURE, digest
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


FORMATS = {"plain": "{}", "alternate": "{:#}", "padded": "{:08}", "both": "{:#08}"}
INPUTS = {"fraction": {"value": "1.125"}, "wide": {"value": "123456789"}}
EXPECTED = {
    "plain": {"fraction": "1.125", "wide": "123456789"},
    "alternate": {"fraction": "1.125", "wide": "123456789."},
    "padded": {"fraction": "0001.125", "wide": "123456789"},
    "both": {"fraction": "0001.125", "wide": "123456789."},
}
BRIDGE = r'''#define FMT_HEADER_ONLY
#include <fmt/format.h>
#include <cstdint>
#include <cstring>

template <typename Format>
int render(std::uint8_t* output, std::size_t capacity, const std::uint8_t* input,
           std::size_t length, Format format) {
    if (length != sizeof(double)) return -1;
    double value;
    std::memcpy(&value, input, length);
    auto text = format(value);
    if (text.size() > capacity) return -2;
    std::memcpy(output, text.data(), text.size());
    return static_cast<int>(text.size());
}
'''


def prepare(root, sources):
    source = sources / f"fmt-{ALTERNATE}.tar.gz"
    assert digest(source) == DIGESTS[ALTERNATE]
    release = root / "source"
    release.mkdir()
    command(["tar", "-xf", source, "--strip-components=1", "-C", release], root)
    bridge = root / "bridge.cpp"
    wrappers = [f'''extern "C" int native_{name}(std::uint8_t* out, std::size_t capacity,
                                       const std::uint8_t* in, std::size_t length) {{
    return render(out, capacity, in, length, [](double n) {{ return fmt::format("{pattern}", n); }});
}}
''' for name, pattern in FORMATS.items()]
    bridge.write_text(BRIDGE + "\n".join(wrappers))
    obj, archive, library = root / "bridge.o", root / "bridge.a", root / library_name("control")
    command(["clang++", "-std=c++17", "-O2", "-fPIC", "-Wno-deprecated-declarations",
             "-Wno-deprecated-literal-operator", "-I", release / "include", "-c", bridge, "-o", obj], root)
    command(["ar", "rcs", archive, obj], root)
    command(["clang++", *SHARED_COMPILER_OPTIONS, obj, "-o", library], root)
    actual = observe(library, [f"native_{name}" for name in FORMATS], INPUTS)
    observed = {name: {case: bytes(result["state"]).decode() for case, result in actual[f"native_{name}"].items()}
                for name in FORMATS}
    assert observed == EXPECTED, observed
    pinned = root / f"{digest(archive)}.a"
    archive.rename(pinned)
    return pinned, observed


def seed(binary, project, archive, missing):
    edit = GraphEdits()
    dependency = edit.node("native_archive", name="fmt", sha256=archive.stem)
    functions, exports, examples = [], {}, {}
    for name in FORMATS:
        native = edit.node("c_import", symbol=f"native_{name}", signature=SIGNATURE,
                           archive=dict(dependency=dependency))
        params = [edit.node("parameter", name="output", ty="byte_output"),
                  edit.node("parameter", name="input", ty="byte_view")]
        result = edit.node("unsafe_c_call", **{"import": native}, args=[edit.read(param) for param in params])
        function = edit.function(name, params, result)
        functions.append(function)
        exports[name] = edit.node("c_export", symbol=f"format_{name}", function=function, signature=SIGNATURE)
        for case, expected in EXPECTED[name].items():
            if (name, case) == missing:
                continue
            examples[name, case] = record_case(edit, exports[name], case, expected)
    edit.node("module", name="formatters", functions=functions, exports=functions)
    edit.commit(binary, project)
    return exports, examples


def record_case(edit, target, case, expected):
    value = list(struct.pack("=d", float(INPUTS[case]["value"])))
    output = dict(initial=[0] * CAPACITY, expected=list(expected.encode().ljust(CAPACITY, b"\x00")))
    return edit.node("requirement", targets=[target], retained=True,
                     statement="Keep the formatting result for this input", expected_result=len(expected),
                     inputs=[{"output":output}, value])


def bridge_header(root):
    header = root / "bridge.h"
    header.write_text("#include <stddef.h>\n#include <stdint.h>\n" + "\n".join(
        f"int32_t native_{name}(uint8_t *out, size_t capacity, const uint8_t *in, size_t length);"
        for name in FORMATS
    ))
    return header


def import_wrappers(root, binary, sources):
    archive, observed = prepare(root, sources)
    header = bridge_header(root)
    mode_results = {}
    for mode in ("explicit", "generated"):
        project = root / f"{mode}.spg.json"
        edit = GraphEdits()
        dependency = edit.node("native_archive", name="fmt", sha256=archive.stem)
        module = edit.node("module", name="formatters", functions=[], exports=[])
        arguments = [dict(kind="bytes", address=0, length=1), dict(kind="bytes", address=2, length=3)]
        bindings = [dict(symbol=f"native_{name}", arguments=arguments, archive=dict(dependency=dependency))
                    for name in FORMATS]
        if mode == "generated":
            for name, binding in zip(FORMATS, bindings, strict=True):
                binding["wrapper"] = dict(module="formatters", name=name, parameters=["output", "value"])
        edit.requests.append(dict(op="import_c_header", header=header.name, imports=bindings))
        functions = {}
        if mode == "explicit":
            allocated = range(edit.next_id, edit.next_id + len(FORMATS))
            edit.next_id += len(FORMATS)
            for name, imported in zip(FORMATS, allocated, strict=True):
                params = [edit.node("parameter", name="output", ty="byte_output"),
                          edit.node("parameter", name="value", ty="byte_view")]
                result = edit.node("unsafe_c_call", **{"import": imported}, args=[edit.read(param) for param in params])
                functions[name] = edit.function(name, params, result)
            edit.requests.append(dict(op="replace", id=module, node=dict(kind="module", name="formatters",
                                functions=list(functions.values()), exports=list(functions.values()))))
        request = dict(revision=0, edits=edit.requests[1:])
        reply, result = call(binary, project, "apply", request)
        assert not reply["isError"], result
        declared = result["refactorings"][0]["declared_imports"]
        if mode == "generated":
            functions = {item["symbol"].removeprefix("native_"): item["wrapper"] for item in declared}
        snapshot = json.loads(project.read_bytes())
        edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
        for name, cases in observed.items():
            for case, expected in cases.items():
                record_case(edits, functions[name], case, expected)
        edits.commit(binary, project)
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archive.parent)}):
            reply, checked = call(binary, project, "verify", dict(strict=True, summary=True))
        assert not reply["isError"] and checked["native_checks"] == 8, checked
        reply, api = call(binary, project, "overview", dict(view="public_api", module=module, include_file_effects=True))
        assert not reply["isError"], api
        signatures = {row["name"]: dict(parameters=row["parameters"], returns=row["returns"])
                      for row in api["functions"]}
        assert set(signatures) == FORMATS.keys()
        assert all("external_call" in row["file_effects"] for row in api["functions"])
        mode_results[mode] = dict(edits=len(request["edits"]),
                                  request_bytes=len(json.dumps(request, separators=(",", ":")).encode()),
                                  imported=len(declared), native_checks=checked["native_checks"], signatures=signatures)
        if mode == "generated":
            before = project.read_bytes()
            invalid = []
            for index, binding in enumerate(bindings[:2]):
                invalid.append(dict(binding, id=declared[index]["id"], wrapper=dict(module=module,
                    name=f"unused_{index}", parameters=["output", "value"] if index == 0 else ["value"])))
            revision = json.loads(before)["revision"]
            reply, failed = call(binary, project, "apply", dict(revision=revision, edits=[dict(
                op="import_c_header", header=header.name, imports=invalid,
            )]))
            assert reply["isError"] and failed["diagnostics"][0]["code"] == "invalid_wrapper_parameters", failed
            assert project.read_bytes() == before
    assert mode_results["explicit"]["signatures"] == mode_results["generated"]["signatures"]
    return dict(fmt=ALTERNATE, incorrect_parameter_count_preserved_snapshot=True, modes=mode_results)


def capture_fixture(root, binary, sources):
    _, independent = prepare(root, sources)
    header = bridge_header(root)
    old_library = root / library_name("control")
    template = root / "initial.spg.json"
    arguments = [dict(kind="bytes", address=0, length=1), dict(kind="bytes", address=2, length=3)]
    edit = dict(op="declare_c_contracts", header=header.name, module="formatters", contracts=[
        dict(symbol=f"native_{name}", arguments=arguments) for name in FORMATS
    ])
    reply, declared = call(binary, template, "apply", dict(revision=0, edits=[edit]))
    assert not reply["isError"], declared
    entries = declared["refactorings"][0]["declared_contracts"]
    exports = {entry["symbol"].removeprefix("native_"): entry["export"] for entry in entries}
    probes = [dict(statement="Preserve the native formatting result", inputs=[
        {"output": {"initial": [0] * CAPACITY}}, list(struct.pack("=d", float(spec["value"]))),
    ]) for spec in INPUTS.values()]
    return header, old_library, template, exports, probes, independent


def capture_wrappers(root, binary, sources):
    header, old_library, template, exports, probes, independent = capture_fixture(root, binary, sources)
    probe_path, report_path = root / "inputs.json", root / "recorded.json"
    raw = template.read_bytes()
    timings = {mode: [] for mode in ("serial", "batch")}
    modes = {}
    reference_records = None
    batch_proposal = None
    orders = (("serial", "batch"), ("batch", "serial"))
    schedule = ((index, mode) for index in range(6) for mode in orders[index % 2])
    for index, mode in schedule:
        project = root / f"{mode}-{index}.spg.json"
        project.write_bytes(raw)
        revision, native_records, approval_ids = 1, {}, {}
        requests = [dict(export=id) for id in exports.values()] if mode == "serial" else [dict(exports=list(exports.values()))]
        started = monotonic()
        for request in requests:
            probe_path.write_text(json.dumps(dict(request, cases=probes), separators=(",", ":")))
            proposal = json.loads(command([binary, "observe-library", project, old_library, header, probe_path], root))
            groups = ([dict(export=proposal["export"], cases=proposal["cases"])]
                      if mode == "serial" else proposal["exports"])
            native_records.update((group["export"], group["cases"]) for group in groups)
            if mode == "batch":
                batch_proposal = proposal
            report_path.write_text(json.dumps(proposal, separators=(",", ":")))
            reply, receipt = call(binary, project, "apply", dict(revision=revision, edits=[dict(
                op="retain_c_observations", observations=report_path.name,
            )]))
            assert not reply["isError"], receipt
            inserted = receipt["refactorings"][0]["retained_c_observations"]
            groups = [inserted] if mode == "serial" else inserted["exports"]
            approval_ids.update((group["export"], group["requirements"]) for group in groups)
            revision = receipt["revision"]
        elapsed = monotonic() - started
        verification = json.loads(command([binary, "check-library", project, old_library, header], root))
        assert verification["checked_examples"] == len(exports) * len(probes)
        for name, entry in exports.items():
            for (case, expected), row in zip(independent[name].items(), native_records[entry], strict=True):
                assert row["expected_result"] == len(expected), (case, row)
                assert bytes(row["inputs"][0]["output"]["expected"]) == expected.encode().ljust(CAPACITY, b"\x00")
        case = dict(all_of=[dict(from_requirement=approval_ids[exports["padded"]][0]),
                            dict(from_requirement=approval_ids[exports["alternate"]][1])])
        reply, selected = call(binary, project, "overview", dict(view="public_c_api", module="formatters",
                                                                    case=case, case_decision=True))
        assert not reply["isError"] and selected["status"] == "unique" and selected["entry"]["id"] == exports["both"]
        if reference_records is None:
            reference_records = native_records
        assert native_records == reference_records
        if index > 0:
            timings[mode].append(elapsed)
        modes[mode] = dict(captures=len(requests), approvals=len(requests),
                           verified_examples=verification["checked_examples"],
                           final_revision=revision)
    for mode, times in timings.items():
        modes[mode].update(median_seconds=median(times), seconds=times)
    refused_project = root / "refused.spg.json"
    refused_project.write_bytes(raw)
    batch_proposal["exports"][-1]["cases"][0]["expected_result"] = True
    report_path.write_text(json.dumps(batch_proposal))
    reply, refused = call(binary, refused_project, "apply", dict(revision=1, edits=[dict(
        op="retain_c_observations", observations=report_path.name,
    )]))
    assert reply["isError"] and refused["diagnostics"][0]["code"] == "invalid_library_observations"
    assert refused_project.read_bytes() == raw
    return dict(fmt=ALTERNATE, binary_sha256=digest(binary), invalid_batch_preserved_snapshot=True,
                selected="native_both", modes=modes)


def reuse_capture_inputs(root, binary, sources):
    header, library, project, exports, probes, independent = capture_fixture(root, binary, sources)
    probe_path = root / "inputs.json"
    report_path = root / "recorded.json"
    observe_command = [binary, "observe-library", project, library, header, probe_path]

    def receive(groups, suites):
        request = json.dumps(dict(groups, cases=suites), separators=(",", ":")).encode()
        probe_path.write_bytes(request)
        proposal = json.loads(command(observe_command, root))
        return len(request), proposal

    _, initial = receive(dict(export=exports["padded"]), probes)
    report_path.write_text(json.dumps(initial))
    reply, receipt = call(binary, project, "apply", dict(revision=1, edits=[
        dict(op="retain_c_observations", observations=report_path.name),
    ]))
    assert not reply["isError"], receipt
    ids = receipt["refactorings"][0]["retained_c_observations"]["requirements"]
    referenced = [dict(from_requirement=id) for id in ids]
    described = [dict(case, statement=f"Observe the result and output for the saved input in requirement {id}")
                 for case,id in zip(probes, ids, strict=True)]
    before = project.read_bytes()
    scope = dict(exports=list(exports.values()))
    raw_bytes, explicit = receive(scope, described)
    ref_bytes, by_reference = receive(scope, referenced)
    assert explicit == by_reference and project.read_bytes() == before
    for entry, (name, expected_cases) in zip(by_reference["exports"], independent.items(), strict=True):
        assert entry["export"] == exports[name]
        for row, expected in zip(entry["cases"], expected_cases.values(), strict=True):
            assert row["expected_result"] == len(expected)
            assert bytes(row["inputs"][0]["output"]["expected"]) == expected.encode().ljust(CAPACITY, b"\x00")
    for malformed in (
        dict(export=exports["plain"],cases=[dict(from_requirement=exports["padded"])]),
        dict(scope,cases=referenced*17),
    ):
        probe_path.write_text(json.dumps(malformed))
        result = run_process(observe_command, cwd=root, capture_output=True, timeout=15)
        assert result.returncode == 1 and json.loads(result.stdout)["diagnostics"][0]["code"] == "invalid_library_observations"
        assert project.read_bytes() == before
    report_path.write_text(json.dumps(by_reference))
    reply, confirmed = call(binary, project, "apply", dict(revision=2, edits=[
        dict(op="retain_c_observations", observations=report_path.name),
    ]))
    assert not reply["isError"], confirmed
    written = confirmed["refactorings"][0]["retained_c_observations"]["exports"]
    assert sum(len(group["requirements"]) for group in written) == len(exports)*len(probes)
    verified = json.loads(command([binary,"check-library",project,library,header],root))
    assert verified["checked_examples"] == 10, verified
    return dict(fmt=ALTERNATE, binary_sha256=digest(binary), explicit_request_bytes=raw_bytes,
                reference_request_bytes=ref_bytes, targets=len(exports), cases=len(probes),
                equivalent_proposals=True, verified_examples=10, bad_references_or_budget_rejected=True)


def run(root, binary, sources):
    archive, observed = prepare(root, sources)

    def request(project, name, arguments):
        reply, result = call(binary, project, name, arguments)
        assert not reply["isError"], result
        return result

    result = dict(fmt=ALTERNATE, input=INPUTS, observed=observed)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
        for missing in (None, ("both", "wide")):
            project = root / ("complete.spg.json" if missing is None else "partial.spg.json")
            exports, examples = seed(binary, project, archive, missing)
            before = project.read_bytes()
            cases = [dict(from_requirement=examples["padded", "fraction"]),
                     dict(from_requirement=examples["alternate", "wide"])]
            alias = dict(module="formatters", symbol="format_selected")
            arguments = dict(alias, case=dict(all_of=cases))
            if missing is not None:
                receipt = request(project, "alias_c_export", arguments)
                assert receipt == dict(status="unrecorded", revision=1, export=exports["both"], case_index=1)
                assert project.read_bytes() == before
                result["partial"] = receipt
                continue
            singles = [request(project, "alias_c_export", dict(alias, case=case)) for case in cases]
            assert [row["status"] for row in singles] == ["ambiguous", "ambiguous"]
            assert [row["exports"] for row in singles] == [
                [exports["padded"], exports["both"]], [exports["alternate"], exports["both"]]]
            assert project.read_bytes() == before
            receipt = request(project, "alias_c_export", arguments)
            assert receipt["status"] == "applied" and receipt["source"] == exports["both"]
            assert receipt["examples"] == [examples["both", case] for case in INPUTS]
            assert receipt["verified_requirements_count"] == len(examples)
            assert receipt["verified_alias_examples_count"] == len(cases)
            prior, current = (json.loads(raw)["nodes"] for raw in (before, project.read_bytes()))
            inserted = current.pop(str(receipt["export"]))
            original = current[str(exports["both"])]
            assert current == prior and inserted == dict(original, symbol="format_selected")
            assert receipt["verified_change"]["preserved_nodes"] == len(prior)
            image = root / library_name("selected")
            request(project, "build", dict(artifact="dylib", output=image.name))
            executed = observe(image, ["format_selected"], INPUTS)["format_selected"]
            assert {case: bytes(outcome["state"]).decode() for case, outcome in executed.items()} == observed["both"]
            result.update(singles=singles, request=arguments, receipt=receipt)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--import-wrappers", action="store_true", help="construct and verify four typed header wrappers")
    modes.add_argument("--capture-wrappers", action="store_true", help="capture and approve four available native exports")
    modes.add_argument("--reuse-capture-inputs", action="store_true", help="observe several native entries using retained inputs")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fmt-selection-") as temporary:
        if args.reuse_capture_inputs:
            experiment = reuse_capture_inputs
        elif args.capture_wrappers:
            experiment = capture_wrappers
        elif args.import_wrappers:
            experiment = import_wrappers
        else:
            experiment = run
        result = experiment(Path(temporary).resolve(), args.binary.resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
