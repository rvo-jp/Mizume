"""Apply an approved ordered-call check to a TurboJPEG handle reuse change."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.turbojpeg_header_state import HEADER_IDS, generate_fixtures, setup_graph
from benchmarks.compatibility.turbojpeg_mode_state import RELEASES, build, c_constants
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


def package(root, upstream, include, reuse_handle):
    tag = "cached" if reuse_handle else "fresh"
    source = Path(__file__).with_name("turbojpeg_header_cache.c")
    part = root / f"{tag}.o"
    candidate = root / f"{tag}.a"
    command(["clang", "-std=c17", "-O2", "-fPIC", "-Wall", "-Wextra", "-Werror", "-I", include,
             f"-DREUSE_HANDLE={int(reuse_handle)}", "-c", source, "-o", part], root)
    copyfile(upstream, candidate)
    command(["ar", "-rs", candidate, part], root)
    digest = sha256(candidate.read_bytes()).hexdigest()
    candidate.rename(root / f"{digest}.a")
    return digest


def run(binary, repository, root):
    version = "3.1.0"
    archive, include = build(repository, version, RELEASES[version], root / version, static=True)
    fixtures = generate_fixtures(root, archive, include)
    parameters = c_constants(include, root, HEADER_IDS)
    assets = root / "archives"
    assets.mkdir()
    fresh, cached = (package(assets, archive, include, reuse) for reuse in (False, True))
    graph = root / "image.spg.json"
    policy = root / "release.json"
    header = "upstream.h"
    copyfile(include / "turbojpeg.h", root / header)
    git(root, "init", "--quiet")
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        dependency, export = setup_graph(binary, graph, header, fresh, fixtures, parameters,
                                         acquire="trial_decoder", release="trial_destroy")
        reference = checkpoint(graph, "Approve independent image dimensions")
        approved = dict(format=1, artifact="dylib", preserve_from=reference)
        policy.write_text(json.dumps(approved))
        before = graph.read_bytes()
        state = json.loads(before)
        node = state["nodes"][str(dependency)]
        edits = [dict(op="replace", id=dependency, node=dict(node, sha256=cached))]
        changed = dict(revision=state["revision"], edits=edits, output=library_name("cached"))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            reply, isolated = call(binary, graph, "deliver", dict(changed, dry_run=True))
            assert not reply["isError"] and isolated["artifact"]["status"] == "verified", isolated
            assert len(isolated["verified_requirements"]) == 8
            assert graph.read_bytes() == before and not (root / changed["output"]).exists()
            policy.write_text(json.dumps(dict(approved, history_independent=[export])))
            reply, refused = call(binary, graph, "deliver", changed)
            assert reply["isError"], refused
            [diagnostic] = refused["diagnostics"]
            assert diagnostic["code"] == "native_history_failed", diagnostic
            assert graph.read_bytes() == before and not (root / changed["output"]).exists()
            reply, accepted = call(binary, graph, "deliver", dict(changed, edits=[], output=library_name("fresh")))
            assert not reply["isError"] and accepted["artifact"]["status"] == "published", accepted
            history = accepted["history_independent"]
            assert history == [dict(export=export, inputs=8, pairs=64)], history
    statements = [state["nodes"][str(case)]["statement"] for case in diagnostic["history_pair"]]
    result = diagnostic["function_result"]
    assert "tables" in statements[1] and "tables" not in statements[0], statements
    assert result["expected"] == -1 and result["actual"] in (7, 13, 11, 19), result
    return dict(upstream_release=version, upstream_commit=RELEASES[version],
                mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                single_call_examples_passed=len(isolated["verified_requirements"]),
                ordered_pairs_passed=history[0]["pairs"], approved_example_inputs=history[0]["inputs"],
                rejected_cache=dict(diagnostic=diagnostic["code"], ordered_examples=statements,
                                    expected=result["expected"], actual=result["actual"]),
                confirmed_graph_unchanged=True, cached_artifact_not_published=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-turbojpeg-history-") as work:
        report = run(args.binary.resolve(), args.repository.resolve(), Path(work).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
