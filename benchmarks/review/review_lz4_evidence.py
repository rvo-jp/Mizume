"""Compare released LZ4 output checks after the old archive is removed."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import lz4_c_workflow as lz4
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call as raw_call


VERSIONS = ("v1.9.4", "v1.10.0")


def archive(sources, root, assets, version):
    source = sources / version / "lz4.c"
    object_file = root / f"{version}.o"
    temporary = root / f"{version}.a"
    lz4.run("clang", "-std=c17", "-O2", "-fPIC", "-c", source, "-o", object_file)
    lz4.run("ar", "rcs", temporary, object_file)
    digest = sha256(temporary.read_bytes()).hexdigest()
    temporary.rename(assets / f"{digest}.a")
    return dict(archive_sha256=digest, c_sha256=sha256(source.read_bytes()).hexdigest(),
                header_sha256=sha256(source.with_name("lz4.h").read_bytes()).hexdigest())


def record_and_compare(binary, sources, encoder, root, *, baseline_binary):
    assets = root / "archives"
    assets.mkdir()
    archives = {version: archive(sources, root, assets, version) for version in VERSIONS}
    blocks = lz4.inputs(encoder)
    graph, imported, binding, _ = lz4.prepare_graph(binary, root, blocks, direct=True)
    manifest = root / "verified-library.json"
    git(root, "init", "--quiet")

    def call(tool, *, processor=binary, **arguments):
        result, _ = lz4.graph_query(processor, graph, tool, arguments)
        return result

    def release(stage, revision, version, *, processor=binary, **options):
        name = library_name(stage)
        edits = [dict(op="replace", id=binding, node=dict(imported, archive=archives[version]["archive_sha256"]))]
        receipt = call("deliver", processor=processor, revision=revision, edits=edits, artifact="dylib",
                       output=name, **options)
        if receipt["artifact"]["status"] != "published":
            raise ValueError(receipt)
        return receipt, root / name

    base_revision = json.loads(graph.read_bytes())["revision"]
    processor_digest = sha256(binary.read_bytes()).hexdigest()
    baseline_processor_digest = sha256(baseline_binary.read_bytes()).hexdigest()
    toolchain_change = baseline_processor_digest != processor_digest
    expected = len(blocks) * len(lz4.SIZES)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        published, old_file = release("approved", base_revision, VERSIONS[0],
                                      processor=baseline_binary, export_library_evidence=True)
        evidence = published["baseline_evidence"]
        if evidence["library"]["sha256"] != sha256(old_file.read_bytes()).hexdigest():
            raise ValueError("published bytes differ from the recorded library")
        if len(evidence["library"]["passed"]) != expected:
            raise ValueError("every passed output assertion must be represented by its example", evidence)
        manifest.write_text(json.dumps(evidence, separators=(",", ":")) + "\n")
        git(root, "add", graph.name, manifest.name)
        git(root, "commit", "--quiet", "-m", "Approve the published LZ4 prefix behavior")
        anchor = git(root, "rev-parse", "HEAD").stdout.strip()
        current, new_file = release("candidate", published["revision"], VERSIONS[1])
        native_clients = {version: lz4.observe(artifact, blocks, False)
                          for version, artifact in zip(VERSIONS, (old_file, new_file), strict=True)}
        if any(row != {lz4.API: dict(passed=expected, failed=0)} for row in native_clients.values()):
            raise ValueError("the independent C consumer reported a changed prefix", native_clients)
        (assets / f"{archives[VERSIONS[0]]['archive_sha256']}.a").rename(root / "unavailable.a")
        query = dict(base_commit=anchor, section="prior_summary", compare_baseline=True,
                     example_scope="affected")
        recorded = dict(query, baseline_evidence=manifest.name)
        if toolchain_change:
            reply, rejected = raw_call(binary, graph, "review", recorded)
            if not reply["isError"] or rejected["diagnostics"][0]["code"] != "invalid_baseline_evidence":
                raise ValueError("default review must reject the other processor's evidence", rejected)
            recorded["allow_toolchain_change"] = True
        live = call("review", **query)["baseline_comparison"]
        approved = call("review", **recorded)["baseline_comparison"]
        if live["baseline_unchecked"] != expected or approved["passes_in_both"] != expected:
            raise ValueError("the recorded approval must compare every case after removing the old archive",
                             live, approved)

        release_path = library_name("gated")
        release_request = dict(revision=current["revision"], edits=[], artifact="dylib",
                               output=release_path, preserve_from=anchor, receipt="summary")
        saved = graph.read_bytes()
        reply, refused = raw_call(binary, graph, "deliver", release_request)
        [problem] = refused["diagnostics"]
        if (not reply["isError"] or problem["code"] != "release_preservation_needs_review"
                or (root / release_path).exists() or graph.read_bytes() != saved):
            raise ValueError("the ordinary gate must stop on missing approved observations", refused)
        release_request.update(baseline_evidence=manifest.name)
        if toolchain_change:
            reply, rejected = raw_call(binary, graph, "deliver", release_request)
            if (not reply["isError"] or rejected["diagnostics"][0]["code"] != "invalid_baseline_evidence"
                    or (root / release_path).exists() or graph.read_bytes() != saved):
                raise ValueError("default publication must reject the other processor's evidence", rejected)
            release_request["allow_toolchain_change"] = True
        released = call("deliver", **release_request)
        receipt = released["preservation"]
        use = dict(file=manifest.name, used=expected, library_sha256=evidence["library"]["sha256"])
        if toolchain_change:
            use["toolchain_changed"] = True
        if (released["artifact"]["status"] != "published" or receipt["checks"]["status"] != "passed"
                or receipt["baseline_evidence"] != use or graph.read_bytes() != saved
                or lz4.observe(root / release_path, blocks, False) != native_clients[VERSIONS[1]]):
            raise ValueError("the gate must preserve the approved outputs in the exact release", released)

        state = json.loads(graph.read_bytes())
        function = next(node for node in state["nodes"].values()
                        if node["kind"] == "function" and node["name"] == lz4.API)
        first_bytes = {plaintext[0] for _, plaintext in blocks}
        wrong_byte = next(byte for byte in range(256) if byte not in first_bytes)
        edit = GraphEdits(current["revision"], state["next_id"])
        corrupt = edit.node("view_write_byte", view=edit.read(function["params"][-1]),
                            index=edit.node("size", value=0), value=edit.integer(wrong_byte))
        written = edit.node("let", name="fault_written", ty="bool", value=corrupt)
        body = state["nodes"][str(function["body"])]
        fault = call("apply", revision=current["revision"], edits=[
            *edit.requests[1:], dict(op="replace", id=function["body"],
                                    node=dict(body, statements=[*body["statements"], written])),
        ])
        regression = call("review", **recorded)["baseline_comparison"]
        if regression["regression"] != expected:
            raise ValueError("the changed output bytes must be treated as regressions", regression)
        case = call("review", **dict(recorded, section="prior_examples"))["items"][0]
        before = case["baseline"]["observation"]
        after = case["observation"]
        if (not case["baseline_recorded"] or before["actual"] != after["actual"]
                or before["outputs"] != [{"argument": 2, "bytes": after["actual"]}]
                or after["outputs"][0]["first_difference"]["actual"] != wrong_byte):
            raise ValueError("the output comparison must distinguish the written bytes", case)

        bad_release = library_name("corrupted")
        saved = graph.read_bytes()
        reply, bad = raw_call(binary, graph, "deliver", dict(
            release_request, revision=fault["revision"], output=bad_release))
        if (not reply["isError"] or bad["diagnostics"][0]["code"] != "function_example_failed"
                or (root / bad_release).exists() or graph.read_bytes() != saved):
            raise ValueError("recorded observations must not excuse a failing candidate", bad)

    return dict(
        approved_commit=anchor, archives=archives, examples=expected, record_bytes=manifest.stat().st_size,
        processor_sha256=processor_digest, baseline_processor_sha256=baseline_processor_digest,
        published_library_sha256=evidence["library"]["sha256"],
        independent_native_clients=native_clients, live_comparison=live, recorded_comparison=approved,
        release_gate=dict(without_evidence=problem["code"], recorded=receipt["baseline_evidence"],
                          status=receipt["checks"]["status"], corrupted_candidate=bad["diagnostics"][0]["code"]),
        regression_comparison=regression, example_output=dict(before=before["outputs"], after=after["outputs"],
                                                              return_value=after["actual"]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, help="directory with v1.9.4 and v1.10.0 source subdirectories")
    parser.add_argument("encoder", type=Path, help="an installed LZ4 1.10.0 shared library")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--baseline-binary", type=Path, help="publisher used to produce the approved record")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-lz4-library-evidence-") as temporary:
        result = record_and_compare(args.binary.resolve(), args.sources.resolve(), args.encoder.resolve(),
                                    Path(temporary).resolve(),
                                    baseline_binary=(args.baseline_binary or args.binary).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
