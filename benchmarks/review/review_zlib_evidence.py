"""Keep the approved physical length outputs across a zlib upgrade."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import zlib_count_contract as oracle
from benchmarks.compatibility import zlib_count_workflow as zlib
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call as raw_call


RELEASES = {"v1.2.9": "uncompress2", "v1.3.2": "uncompress2_z"}
ALIAS = "decode_counts_compatible"


def inherit_alias(binary, graph, publish, boundary, export, cases, observed):
    saved = graph.read_bytes()
    state = json.loads(saved)
    alias = state["next_id"]
    lengths = list(reversed(boundary["result"]["lengths"]))
    declaration = dict(boundary, symbol=ALIAS, result=dict(boundary["result"], lengths=lengths))
    explicit = [
        dict(op="derive_example", from_requirement=int(identifier), function=alias,
             inputs=[dict(from_input=0), dict(from_input=1)], expected_result=node["expected_result"],
             statement="Keep the approved output in the new C name", retained=True)
        for identifier, node in state["nodes"].items()
        if node["kind"] == "requirement" and node["targets"] == [export]
    ]
    inheritance = dict(op="inherit_c_examples", id=alias, from_export=export)
    bad_slots = [dict(length, field=replacement["field"])
                 for length, replacement in zip(lengths, reversed(lengths), strict=True)]
    incompatible = dict(declaration, result=dict(declaration["result"], lengths=bad_slots))
    rejected_name = library_name("incompatible-alias")
    reply, refused = raw_call(binary, graph, "deliver", dict(
        publish, revision=state["revision"], output=rejected_name,
        edits=[dict(op="insert", node=incompatible), inheritance]))
    [issue] = refused["diagnostics"]
    if (not reply["isError"] or issue["code"] != "incompatible_c_example_source"
            or graph.read_bytes() != saved or graph.with_name(rejected_name).exists()):
        raise ValueError("copying the examples must reject a change to the physical length slots", refused)

    measured = {}
    examples = {}
    for mode, actions in (("manual", explicit), ("kernel", [inheritance])):
        edits = [dict(op="insert", node=declaration), *actions]
        output = library_name(f"alias-{mode}")
        request = dict(publish, revision=state["revision"], output=output, edits=edits)
        reply, delivered, wire = zlib.request(binary, graph, "deliver", request)
        if (reply["isError"] or delivered["artifact"]["status"] != "published"
                or len(delivered["verified_requirements"]) != 2 * len(cases)):
            raise ValueError("both workflows should publish with all C examples", delivered)
        if mode == "kernel":
            inherited, = [row for row in delivered["refactorings"] if "inherited_examples" in row]
            if inherited != dict(edit=1, c_export=alias, source_export=export, inherited_examples=len(cases)):
                raise ValueError("the receipt must identify every inherited case and its committed source", inherited)
        client = zlib.grade_counts(graph.with_name(output), cases, observed, symbol=ALIAS)
        examples[mode] = [(node["inputs"], node["expected_result"])
                          for node in json.loads(graph.read_bytes())["nodes"].values()
                          if node["kind"] == "requirement" and node["targets"] == [alias]]
        measured[mode] = dict(edits=len(edits), request_bytes=wire, client=client)
        graph.write_bytes(saved)
    if examples["manual"] != examples["kernel"] or measured["manual"]["client"] != measured["kernel"]["client"]:
        raise ValueError("the manual and automatic alias should keep the same native conditions", measured)
    return dict(measurements=measured, incompatible_alias=issue["code"])


def source_image(arm, root, release, swapped=False):
    """Build the same C boundary using the source-language build."""
    version = root / release["version"]
    output = root / library_name(f"{arm}-{'swapped' if swapped else 'alias'}")
    lengths = ("consumed", "written") if swapped else ("written", "consumed")
    if arm == "cpp":
        source = output.with_suffix(".cpp")
        body = zlib.cpp_control(release["symbol"], True, "consumed", lengths)
        source.write_text(body + f'''
extern "C" int32_t {ALIAS}(uint8_t *out, std::size_t *capacity, const uint8_t *in, std::size_t *total) {{
    return {zlib.COUNTS}(out, capacity, in, total);
}}
''')
        command(["clang++", "-std=c++17", "-O2", "-dynamiclib", "-I", version,
                 source, release["archive"], "-o", output], root)
    else:
        source = output.with_suffix(".rs")
        body = zlib.rust_control(release["symbol"], True, "consumed", lengths)
        source.write_text(body + f'''
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {ALIAS}(out: *mut u8, capacity: *mut usize, input: *const u8, total: *mut usize) -> i32 {{
    unsafe {{ {zlib.COUNTS}(out, capacity, input, total) }}
}}
''')
        command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", source,
                 "-C", f"link-arg={release['archive']}", "-o", output], root)
    return output


def source_alias_checks(root, release, cases, correct, images):
    controls = {}
    for arm, path in images.items():
        observed = zlib.grade_counts(path, cases, release["observations"], symbol=ALIAS)
        if observed != correct:
            raise ValueError("the source alias should preserve every existing client case", observed)
        controls[arm] = observed
    return controls


def check_external(binary, graph, header, root, release, cases, images):
    approved = graph.read_bytes()

    def check(image):
        return subprocess.run([binary, "check-library", graph, image, header], cwd=root,
                              capture_output=True, timeout=90)

    results = {}
    for arm, path in images.items():
        verification = check(path)
        report = json.loads(verification.stdout)
        library = report.get("baseline_evidence", {}).get("library", {})
        if (verification.returncode != 0 or report["checked_examples"] != len(cases)
                or library.get("sha256") != sha256(path.read_bytes()).hexdigest()
                or len(library.get("passed", [])) != len(cases)):
            raise ValueError("the same approved C contract should verify the external library", arm, report)
        mutated = source_image(arm, root, release, swapped=True)
        rejected = check(mutated)
        diagnostic = json.loads(rejected.stdout)
        summary = next((issue["native_failure_summary"] for issue in diagnostic.get("diagnostics", [])
                        if "native_failure_summary" in issue), {})
        independent = zlib.grade_counts(mutated, cases, release["observations"], swapped=True)
        if (rejected.returncode != 1 or summary.get("total_examples") != len(cases)
                or "baseline_evidence" in diagnostic or independent[zlib.COUNTS]["passed"] != 0
                or graph.read_bytes() != approved):
            raise ValueError("the external check should reject the same-typed output swap", arm, diagnostic)
        results[arm] = dict(verified=len(library["passed"]), sha256=library["sha256"],
                            swapped_rejected=summary["total_examples"], independent_client=independent)
    return results


def declared_contract(binary, graph, header):
    bindings = [dict(kind="bytes", address=0, length=1), dict(kind="bytes", address=2, length=3)]
    edit = dict(op="declare_c_contracts", header=header.name, module="decoder",
                contracts=[dict(symbol=zlib.COUNTS, arguments=bindings,
                                returned_lengths=[dict(parameter=0, name="written"),
                                                  dict(parameter=1, name="consumed")])])
    reply, body, wire = zlib.request(binary, graph, "apply", dict(revision=0, edits=[edit]))
    if reply["isError"]:
        raise ValueError("the public header should create a checked C boundary", body)
    refactoring, = body["refactorings"]
    export, = refactoring["declared_contracts"]
    created = json.loads(graph.read_bytes())
    if created["nodes"][str(export["result_hole"])]["kind"] != "hole":
        raise ValueError("only the interface is approved before selecting a native implementation")

    manual = GraphEdits()
    returned = manual.node("record_field", name="returned", ty="i32")
    written = manual.node("record_field", name="written", ty="size")
    consumed = manual.node("record_field", name="consumed", ty="size")
    record = manual.node("record_type", name=f"{zlib.COUNTS}_result", fields=[returned, written, consumed])
    parameters = [manual.node("parameter", name=f"argument_{index}", ty=ty)
                  for index, (_, ty) in enumerate(zlib.GRAPH_PARAMS)]
    body = manual.node("block", statements=[])
    hole = manual.node("hole", ty=dict(record=record))
    function = manual.node("function", name=zlib.COUNTS, params=parameters,
                           body=body, result=hole, returns=dict(record=record))
    manual.node("c_export", symbol=zlib.COUNTS, function=function,
                signature=dict(params=zlib.C_PARAMS, returns="i32"),
                result=dict(record=record, returned=returned, lengths=[
                    dict(parameter=0, field=written), dict(parameter=1, field=consumed)]))
    manual.node("module", name="decoder", functions=[function], exports=[function])
    manual_graph = graph.with_name("manual-contract.spg.json")
    manual_edits = manual.requests[1:]
    reply, report, manual_wire = zlib.request(binary, manual_graph, "apply", dict(revision=0, edits=manual_edits))
    if reply["isError"] or json.loads(manual_graph.read_bytes()) != created:
        raise ValueError("the header and explicit declarations must create the same contract", report)
    return export, dict(automatic_edits=1, explicit_edits=len(manual_edits),
                        automatic_request_bytes=wire, explicit_request_bytes=manual_wire)


def compare_mixed_upgrade(binary, graph, publish, header, old, new, cases, update, swap):
    from benchmarks.review.zlib_source_repair import compare

    parent = graph.parent
    # Keep the same repository-relative graph and evidence paths for deliver.
    before = graph.read_bytes()
    export = str(swap["id"])
    boundary = json.loads(before)["nodes"][export]
    faulty = dict(publish, output=library_name("mixed-fault"), edits=[*update, swap])
    reply, rejected, first_wire = zlib.request(binary, graph, "deliver", faulty)
    if not reply["isError"] or graph.read_bytes() != before or graph.with_name(faulty["output"]).exists():
        raise ValueError("the combined release must fail atomically", rejected)
    [diagnostic] = rejected["diagnostics"]
    if diagnostic["code"] != "release_preservation_failed":
        raise ValueError("the combined release failed for a different reason", rejected)
    checks = diagnostic["release_preservation"]["checks"]
    repair = checks["c_output_slot_edits"]
    if (checks["baseline_comparison"]["regression"] != len(cases)
            or repair != [dict(op="replace", id=swap["id"], node=boundary)]):
        raise ValueError("the mixed repair must only restore the physical outputs", rejected)
    retry = dict(publish, output=library_name("mixed-repaired"), edits=[*faulty["edits"], *repair],
                 export_library_evidence=True)
    reply, delivered, retry_wire = zlib.request(binary, graph, "deliver", retry)
    if (reply["isError"] or delivered["artifact"]["status"] != "published"
            or delivered["preservation"]["baseline_evidence"]["used"] != len(cases)
            or len(delivered["verified_requirements"]) != len(cases)):
        raise ValueError("the combined release should preserve the dependency update", delivered)
    state = json.loads(graph.read_bytes())
    nodes = state["nodes"]
    declaration = nodes[export]
    function = nodes[str(declaration["function"])]
    call = nodes[str(function["result"])]
    imported = nodes[str(call["import"])]
    if (declaration != boundary or call["kind"] != "unsafe_c_call"
            or imported["symbol"] != new["symbol"] or imported["archive"] != new["digest"]):
        raise ValueError("the fixed graph must still use the requested release and symbol")
    image = graph.with_name(retry["output"])
    evidence = delivered["baseline_evidence"]["library"]
    if evidence["sha256"] != sha256(image.read_bytes()).hexdigest():
        raise ValueError("the verified artifact must be the published file")
    independent = zlib.grade_counts(image, cases, old["observations"])
    graph.write_bytes(before)

    contract = parent / "mixed-approved-contract.spg.json"
    reference = publish["preserve_from"]
    contract.write_bytes(command(["git", "show", f"{reference}:{graph.name}"], parent))
    source = compare(binary, parent, contract, header, old, new, cases)
    if any(entry["independent_client"] != independent for entry in source.values()):
        raise ValueError("all three repairs must pass the same independent client")
    return dict(mizume=dict(failed_regressions=len(cases), verified=len(cases), repair_edits=len(repair),
                            rejected_request_bytes=first_wire, retry_request_bytes=retry_wire,
                            archive_sha256=imported["archive"], called=imported["symbol"],
                            independent_client=independent),
                **source)


def collect(binary, repository, root, baseline_arm, from_header, mixed_repair=False):
    assets = root / "archives"
    assets.mkdir()
    cases = list(oracle.fixtures())
    references = {}
    for version, symbol in RELEASES.items():
        commit = oracle.RELEASES[version][0]
        library = oracle.build(repository, version, commit, root / version, "clang")
        digest, archive = zlib.archive(root / version, version, assets)
        observe = oracle.bind(library, symbol)
        references[version] = dict(version=version, symbol=symbol, digest=digest, archive=archive,
                                   observations=[observe(case) for case in cases])
    old, new = references.values()
    if old["observations"] != new["observations"]:
        raise ValueError("the two upstream releases must agree on the chosen physical slots and output")

    graph = root / "decoder.spg.json"
    manifest = root / "verified-library.json"
    header = root / "decode.h"
    header.write_text("#include <stddef.h>\n#include <stdint.h>\n"
                      f"int32_t {zlib.COUNTS}(uint8_t *, size_t *, const uint8_t *, size_t *);\n")
    if from_header:
        planned, declaration_cost = declared_contract(binary, graph, header)
        snapshot = json.loads(graph.read_bytes())
        export = planned["export"]
        boundary = snapshot["nodes"][str(export)]
        record = planned["result"]["record"]
        status = planned["result"]["returned"]
        written, consumed = (length["field"] for length in planned["result"]["lengths"])
        edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
    else:
        edit = GraphEdits()
        status = edit.node("record_field", name="status", ty="i32")
        written = edit.node("record_field", name="written", ty="size")
        consumed = edit.node("record_field", name="consumed", ty="size")
        record = edit.node("record_type", name="DecodeResult", fields=[status, written, consumed])
        binding = edit.node(**zlib.decode_import(old["symbol"], old["digest"], record, status, written, consumed))
        params = zlib.parameters(edit)
        output = edit.node("unsafe_c_call", **{"import": binding, "args": [edit.read(param) for param in params]})
        function = edit.node("function", name="decode", params=params, returns=dict(record=record),
                             body=edit.node("block", statements=[]), result=output)
        edit.node("module", name="decoder", functions=[function], exports=[function])
        lengths = [dict(parameter=0, field=written), dict(parameter=1, field=consumed)]
        boundary = dict(kind="c_export", symbol=zlib.COUNTS, function=function,
                        signature=dict(params=zlib.C_PARAMS, returns="i32"),
                        result=dict(record=record, returned=status, lengths=lengths))
        export = edit.node(**boundary)
    example_lengths = {}
    for case, (code, count, used, _) in zip(cases, old["observations"], strict=True):
        expected = {str(status): code, str(written): {"size": count}, str(consumed): {"size": used}}
        example = edit.node("requirement", statement="Keep the C length slots and decoded bytes",
                            targets=[export], retained=True, inputs=zlib.input_fixture(case),
                            expected_result=dict(record=record, fields=expected))
        example_lengths[example] = (count, used)
    edit.commit(binary, graph)
    git(root, "init", "--quiet")

    def call(tool, **kwargs):
        reply, result = raw_call(binary, graph, tool, kwargs)
        if reply["isError"]:
            raise ValueError(tool, result)
        return result

    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        if baseline_arm == "mizume":
            approved_library = root / library_name("accepted")
            publication = call("deliver", revision=1, artifact="dylib", output=approved_library.name, edits=[],
                               export_library_evidence=True)
        else:
            approved_library = source_image(baseline_arm, root, old)
            publication = json.loads(command([binary, "check-library", graph, approved_library, header], root))
        evidence = publication["baseline_evidence"]
        if (len(evidence["library"]["passed"]) != len(cases) or
                evidence["library"]["sha256"] != sha256(approved_library.read_bytes()).hexdigest()):
            raise ValueError("the record must bind the exact library and all the approved cases")
        original = zlib.grade_counts(approved_library, cases, old["observations"])
        manifest.write_text(json.dumps(evidence, separators=(",", ":")) + "\n")
        git(root, "add", graph.name, manifest.name)
        git(root, "commit", "--quiet", "-m", "Approve both returned physical length slots")
        approved = git(root, "rev-parse", "HEAD").stdout.strip()
        partial = dict(evidence, library=dict(evidence["library"], passed=evidence["library"]["passed"][1:]))
        manifest.write_text(json.dumps(partial, separators=(",", ":")) + "\n")
        git(root, "add", manifest.name)
        git(root, "commit", "--quiet", "-m", "Approve a record that omits one observation")
        partial_approval = git(root, "rev-parse", "HEAD").stdout.strip()

        (assets / f"{old['digest']}.a").rename(root / "unavailable.a")
        publish = dict(revision=publication["revision"], artifact="dylib", output=library_name("upgraded"),
                       preserve_from=approved, baseline_evidence=manifest.name)
        imported = zlib.decode_import(new["symbol"], new["digest"], record, status, written, consumed)
        if from_header:
            snapshot = json.loads(graph.read_bytes())
            implementation = GraphEdits(snapshot["revision"], snapshot["next_id"])
            binding = implementation.node(**imported)
            args = [implementation.read(parameter) for parameter in planned["parameters"]]
            update = [*implementation.requests[1:],
                      dict(op="replace", id=planned["result_hole"],
                           node={"kind": "unsafe_c_call", "import": binding, "args": args})]
        else:
            update = [dict(op="replace", id=binding, node=imported)]
        swapped = dict(boundary, result=dict(boundary["result"], lengths=[
            dict(parameter=0, field=consumed), dict(parameter=1, field=written),
        ]))
        swap = dict(op="replace", id=export, node=swapped)
        mixed = None
        if mixed_repair:
            mixed = compare_mixed_upgrade(binary, graph, publish, header, old, new, cases, update, swap)
        before_upgrade = graph.read_bytes()
        reply, rejected = raw_call(binary, graph, "deliver", dict(
            publish, preserve_from=partial_approval, edits=update))
        [partial_diagnostic] = rejected["diagnostics"]
        partial_comparison = partial_diagnostic["release_preservation"]["checks"]["baseline_comparison"]
        if (not reply["isError"] or partial_diagnostic["code"] != "release_preservation_needs_review"
                or partial_comparison["baseline_unchecked"] != 1
                or partial_comparison["passes_in_both"] != len(cases) - 1
                or (root / publish["output"]).exists() or graph.read_bytes() != before_upgrade):
            raise ValueError("an omitted observation must block the publication", rejected)
        upgraded = call("deliver", **publish, edits=update)
        current = zlib.grade_counts(root / publish["output"], cases, new["observations"])
        if (upgraded["artifact"]["status"] != "published" or original != current
                or upgraded["preservation"]["baseline_evidence"]["used"] != len(cases)):
            raise ValueError("the upgraded artifact should preserve the independently measured length slots", upgraded)

        result_approval = None
        if mixed_repair:
            from benchmarks.review.zlib_release_result import compare

            result_approval = compare(binary, graph, publish, old, new, cases, boundary)
        aliases = inherit_alias(binary, graph, publish, boundary, export, cases, new["observations"])
        images = {arm: source_image(arm, root, new) for arm in ("rust", "cpp")}
        aliases["source_controls"] = source_alias_checks(
            root, new, cases, aliases["measurements"]["kernel"]["client"], images)
        approved_graph = root / "approved-contract.spg.json"
        approved_graph.write_bytes(command(["git", "show", f"{approved}:{graph.name}"], root))
        external = check_external(binary, approved_graph, header, root, new, cases, images)

        if result_approval is not None:
            from benchmarks.review.zlib_source_export_results import compare

            result_approval["source_controls"] = compare(
                binary, root, approved_graph, header, old, new, cases, result_approval["required_return"],
                "other_decode_counts",
            )

        healthy = json.loads(graph.read_bytes())
        harmless_to_local_checks = call("apply", revision=upgraded["revision"], edits=[swap], verify=True)
        if len(harmless_to_local_checks["verified_requirements"]) != len(cases):
            raise ValueError("the local typed examples must pass with the swapped physical slots")
        saved = graph.read_bytes()
        faulty = dict(publish, revision=harmless_to_local_checks["revision"], output=library_name("swapped"))
        reply, refused = raw_call(binary, graph, "deliver", dict(faulty, edits=[]))
        [diagnostic] = refused["diagnostics"]
        count = sum(expected_written != expected_consumed
                    for _, expected_written, expected_consumed, _ in old["observations"])
        if not reply["isError"] or diagnostic["code"] != "release_preservation_failed":
            raise ValueError("the physical length mismatch should prevent release", refused)
        comparison = diagnostic["release_preservation"]["checks"]["baseline_comparison"]
        if (comparison["regression"] != count or comparison["passes_in_both"] != len(cases) - count
                or graph.read_bytes() != saved or (root / faulty["output"]).exists()):
            raise ValueError("the old observations must detect every actual length change", comparison)
        physical_slot_diagnostics = []
        for item in diagnostic["release_preservation"]["items"]:
            if item["category"] != "old_example":
                continue
            expected_written, expected_consumed = example_lengths[item["id"]]
            differences = item["c_output_differences"]
            if differences != {"lengths": [
                dict(argument=1, parameter=0, field=consumed,
                     expected={"size": expected_written}, actual={"size": expected_consumed}),
                dict(argument=3, parameter=1, field=written,
                     expected={"size": expected_consumed}, actual={"size": expected_written}),
            ]}:
                raise ValueError("the release diagnostic must identify the actual C arguments", item)
            physical_slot_diagnostics.append(dict(id=item["id"], **differences))
        if not physical_slot_diagnostics:
            raise ValueError("the rejected release must show a physical slot difference")

        probe = library_name("inspection-only")
        call("build", artifact="dylib", output=probe)
        external_swap = zlib.grade_counts(root / probe, cases, old["observations"], swapped=True)
        if external_swap[zlib.COUNTS]["failed"] < count:
            raise ValueError("the independent client must also detect the physical mismatch", external_swap)

        repair_edits = diagnostic["release_preservation"]["checks"]["c_output_slot_edits"]
        if repair_edits != [dict(op="replace", id=export, node=boundary)]:
            raise ValueError("the kernel should propose restoring only the original slot mapping", repair_edits)
        repaired_output = library_name("repaired")
        reply, repaired, wire = zlib.request(binary, graph, "deliver", dict(
            publish, revision=harmless_to_local_checks["revision"], output=repaired_output, edits=repair_edits,
        ))
        if reply["isError"] or repaired["artifact"]["status"] != "published":
            raise ValueError("the proposed edit should pass normal publication", repaired)
        if (json.loads(graph.read_bytes()) != dict(healthy, revision=repaired["revision"])
                or len(repaired["verified_requirements"]) != len(cases)
                or repaired["preservation"]["baseline_evidence"]["used"] != len(cases)):
            raise ValueError("the repair must keep the real dependency upgrade and all old observations", repaired)
        repaired_client = zlib.grade_counts(root / repaired_output, cases, old["observations"])
        if repaired_client != current:
            raise ValueError("the published repair must pass the independent client", repaired_client)

    return dict(
        approved_commit=approved, native_target=f"{system()} {machine()}", baseline_arm=baseline_arm,
        processor_sha256=sha256(binary.read_bytes()).hexdigest(),
        archives={version: value["digest"] for version, value in references.items()},
        approved_library_sha256=evidence["library"]["sha256"], examples=len(cases),
        independent_native_client=current, independent_client_with_swapped_slots=external_swap,
        old_observations_used=upgraded["preservation"]["baseline_evidence"]["used"],
        local_examples_passing_on_swap=len(harmless_to_local_checks["verified_requirements"]),
        physical_slot_comparison=comparison, wrong_release_rejected=diagnostic["code"],
        physical_slot_diagnostics=physical_slot_diagnostics,
        slot_repair=dict(edits=len(repair_edits), request_bytes=wire, independent_client=repaired_client,
                         verified_requirements=len(repaired["verified_requirements"]),
                         old_observations_used=repaired["preservation"]["baseline_evidence"]["used"]),
        partial_evidence=dict(comparison=partial_comparison, rejected=partial_diagnostic["code"]),
        alias_inheritance=aliases,
        external_contract_audit=external,
        **({"mixed_repair": mixed, "result_approval": result_approval} if mixed is not None else {}),
        **({"header_declaration": dict(declaration_cost, implementation_edits=len(update))} if from_header else {}),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="zlib Git repository with the approved release tags")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--baseline", choices=("mizume", "rust", "cpp"), default="mizume")
    parser.add_argument("--from-header", action="store_true", help="approve a contract before implementing its body")
    parser.add_argument("--mixed-repair", action="store_true",
                        help="compare mixed repairs and validate approved export results")
    args = parser.parse_args()
    if args.from_header and args.baseline == "mizume":
        parser.error("--from-header needs an already built Rust or C++ baseline")
    with TemporaryDirectory(prefix="mizume-zlib-evidence-") as temporary:
        result = collect(args.binary.resolve(), args.repository.resolve(), Path(temporary).resolve(),
                         args.baseline, args.from_header, args.mixed_repair)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
