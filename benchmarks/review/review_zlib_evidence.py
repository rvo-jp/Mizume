"""Keep the approved physical length outputs across a zlib upgrade."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import zlib_count_contract as oracle
from benchmarks.compatibility import zlib_count_workflow as zlib
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call as raw_call


RELEASES = {"v1.2.9": "uncompress2", "v1.3.2": "uncompress2_z"}


def collect(binary, repository, root):
    assets = root / "archives"
    assets.mkdir()
    cases = list(oracle.fixtures())
    references = {}
    for version, symbol in RELEASES.items():
        commit = oracle.RELEASES[version][0]
        library = oracle.build(repository, version, commit, root / version, "clang")
        digest, _ = zlib.archive(root / version, version, assets)
        observe = oracle.bind(library, symbol)
        references[version] = dict(symbol=symbol, digest=digest, observations=[observe(case) for case in cases])
    old, new = references.values()
    if old["observations"] != new["observations"]:
        raise ValueError("the two upstream releases must agree on the chosen physical slots and output")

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
    for case, (code, count, used, _) in zip(cases, old["observations"], strict=True):
        expected = {str(status): code, str(written): {"size": count}, str(consumed): {"size": used}}
        edit.node("requirement", statement="Keep the C length slots and decoded bytes",
                  targets=[export], retained=True, inputs=zlib.input_fixture(case),
                  expected_result=dict(record=record, fields=expected))

    graph = root / "decoder.spg.json"
    manifest = root / "verified-library.json"
    edit.commit(binary, graph)
    git(root, "init", "--quiet")

    def call(tool, **kwargs):
        reply, result = raw_call(binary, graph, tool, kwargs)
        if reply["isError"]:
            raise ValueError(tool, result)
        return result

    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        filename = library_name("accepted")
        publication = call("deliver", revision=1, artifact="dylib", output=filename, edits=[],
                           export_library_evidence=True)
        evidence = publication["baseline_evidence"]
        if (len(evidence["library"]["passed"]) != len(cases) or
                evidence["library"]["sha256"] != sha256((root / filename).read_bytes()).hexdigest()):
            raise ValueError("the record must bind the exact library and all the approved cases")
        original = zlib.grade_counts(root / filename, cases, old["observations"])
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
        update = dict(op="replace", id=binding, node=zlib.decode_import(
            new["symbol"], new["digest"], record, status, written, consumed))
        before_upgrade = graph.read_bytes()
        reply, rejected = raw_call(binary, graph, "deliver", dict(
            publish, preserve_from=partial_approval, edits=[update]))
        [partial_diagnostic] = rejected["diagnostics"]
        partial_comparison = partial_diagnostic["release_preservation"]["checks"]["baseline_comparison"]
        if (not reply["isError"] or partial_diagnostic["code"] != "release_preservation_needs_review"
                or partial_comparison["baseline_unchecked"] != 1
                or partial_comparison["passes_in_both"] != len(cases) - 1
                or (root / publish["output"]).exists() or graph.read_bytes() != before_upgrade):
            raise ValueError("an omitted observation must block the publication", rejected)
        upgraded = call("deliver", **publish, edits=[update])
        current = zlib.grade_counts(root / publish["output"], cases, new["observations"])
        if (upgraded["artifact"]["status"] != "published" or original != current
                or upgraded["preservation"]["baseline_evidence"]["used"] != len(cases)):
            raise ValueError("the upgraded artifact should preserve the independently measured length slots", upgraded)

        swapped = dict(boundary, result=dict(boundary["result"], lengths=[
            dict(parameter=0, field=consumed), dict(parameter=1, field=written),
        ]))
        swap = dict(op="replace", id=export, node=swapped)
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

        probe = library_name("inspection-only")
        call("build", artifact="dylib", output=probe)
        external_swap = zlib.grade_counts(root / probe, cases, old["observations"], swapped=True)
        if external_swap[zlib.COUNTS]["failed"] < count:
            raise ValueError("the independent client must also detect the physical mismatch", external_swap)

    return dict(
        approved_commit=approved, native_target=f"{system()} {machine()}",
        processor_sha256=sha256(binary.read_bytes()).hexdigest(),
        archives={version: value["digest"] for version, value in references.items()},
        approved_library_sha256=evidence["library"]["sha256"], examples=len(cases),
        independent_native_client=current, independent_client_with_swapped_slots=external_swap,
        old_observations_used=upgraded["preservation"]["baseline_evidence"]["used"],
        local_examples_passing_on_swap=len(harmless_to_local_checks["verified_requirements"]),
        physical_slot_comparison=comparison, wrong_release_rejected=diagnostic["code"],
        partial_evidence=dict(comparison=partial_comparison, rejected=partial_diagnostic["code"]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="zlib Git repository with the approved release tags")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-zlib-evidence-") as temporary:
        result = collect(args.binary.resolve(), args.repository.resolve(), Path(temporary).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
