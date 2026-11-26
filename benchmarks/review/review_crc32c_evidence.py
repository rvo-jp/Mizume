"""Compare approved CRC32C C observations with and without the old pinned archive."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.compatibility import crc32c_mizume as mz
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git


def collect(binary, checkout, root):
    assets = root / "archives"
    assets.mkdir()
    first = mz.renamed_archive(checkout, root / "original")
    flags = [f"-D{symbol}=mizume_upstream_{symbol}" for symbol in (mz.EXTEND, mz.VALUE)]
    crc.build_upstream(checkout, root / "no-inline", shared=False, cxx_flags=[*flags, "-fno-inline"])
    second = (root / "no-inline/libcrc32c.a").read_bytes()
    initial, candidate = (sha256(contents).hexdigest() for contents in (first, second))
    if initial == candidate:
        raise ValueError("the two builds need distinct pinned bytes for the same upstream code")
    for digest, contents in ((initial, first), (candidate, second)):
        (assets / f"{digest}.a").write_bytes(contents)

    graph = root / "crc32c.spg.json"
    manifest = root / "verified-library.json"
    edit = GraphEdits()
    mz.adopt(edit, initial, from_header=False)
    edit.commit(binary, graph)
    git(root, "init", "--quiet")

    def call(tool, **arguments):
        return mz.request_ok(binary, graph, tool, arguments)

    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        start = monotonic()
        export = call("verify", summary=True, strict=True, export_library_evidence=True)
        capture = monotonic() - start
        evidence = export["baseline_evidence"]
        count = len(evidence["library"]["passed"])
        if count != export["native_checks"]:
            raise ValueError("all CRC32C C results must be recorded", evidence)
        manifest.write_text(json.dumps(evidence, separators=(",", ":")) + "\n")
        git(root, "add", graph.name, manifest.name)
        git(root, "commit", "--quiet", "-m", "Approve the tested CRC32C library")
        anchor = git(root, "rev-parse", "HEAD").stdout.strip()
        state = json.loads(graph.read_bytes())
        replacements = [
            dict(op="replace", id=int(id), node=dict(node, archive=candidate))
            for id, node in state["nodes"].items() if node["kind"] == "c_import"
        ]
        new = call("apply", revision=state["revision"], edits=replacements)
        query = dict(base_commit=anchor, section="prior_summary", compare_baseline=True,
                     example_scope="affected")
        recorded = dict(query, baseline_evidence=manifest.name)

        def review(request):
            start = monotonic()
            measured = call("review", **request)
            return measured["baseline_comparison"], round(monotonic() - start, 6)

        timings = {"replayed": [], "recorded": []}
        for trial in range(4):
            arms = [("replayed", query), ("recorded", recorded)]
            for arm, request in arms if trial % 2 == 0 else reversed(arms):
                result, seconds = review(request)
                if result["passes_in_both"] != count:
                    raise ValueError(arm, result)
                timings[arm].append(seconds)

        old_archive = assets / f"{initial}.a"
        old_archive.rename(root / "unavailable.a")
        unavailable, _ = review(query)
        retained, _ = review(recorded)
        if unavailable["baseline_unchecked"] != count or retained["passes_in_both"] != count:
            raise ValueError("only the recorded observations can compare the unavailable baseline",
                             unavailable, retained)

        current = json.loads(graph.read_bytes())
        value_id, function = next((int(id), node) for id, node in current["nodes"].items()
                                  if node["kind"] == "function" and node["name"] == mz.VALUE)
        edit = GraphEdits(new["revision"], current["next_id"])
        wrong = edit.binary("bit_xor", function["result"], edit.integer(1))
        call("apply", revision=new["revision"], edits=[
            *edit.requests[1:], dict(op="replace", id=value_id, node=dict(function, result=wrong)),
        ])
        detected, _ = review(recorded)
        if detected["regression"] * 2 != count or detected["passes_in_both"] * 2 != count:
            raise ValueError("every changed CRC32C observation must be re-executed", detected)
    return dict(
        platform=f"{platform.system()} {platform.machine()}",
        upstream=crc.UPSTREAM, approved_commit=anchor, initial_archive_sha256=initial,
        candidate_archive_sha256=candidate, verified_library_sha256=evidence["library"]["sha256"],
        processor_sha256=sha256(binary.read_bytes()).hexdigest(), examples=count,
        record_bytes=manifest.stat().st_size, capture_seconds=round(capture, 6),
        review_seconds=timings, review_medians={mode: median(values) for mode, values in timings.items()},
        unavailable_baseline=unavailable, recorded_comparison=retained, regression_comparison=detected,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc32c-library-evidence-") as temporary:
        result = collect(args.binary.resolve(), args.checkout.resolve(), Path(temporary).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
