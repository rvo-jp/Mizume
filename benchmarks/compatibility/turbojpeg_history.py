"""Apply an approved ordered-call check to a TurboJPEG handle reuse change."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile, copytree
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility import turbojpeg_history_controls as controls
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


def prepare_mizume(binary, root, include, fresh, fixtures, parameters):
    root.mkdir()
    graph = root / "image.spg.json"
    header = "upstream.h"
    copyfile(include / "turbojpeg.h", root / header)
    git(root, "init", "--quiet")
    dependency, export = setup_graph(binary, graph, header, fresh, fixtures, parameters,
                                     acquire="trial_decoder", release="trial_destroy")
    reference = checkpoint(graph, "Approve independent image dimensions")
    return graph, reference, dependency, export


def run_mizume(binary, prepared, cached, fresh, *, record=None):
    graph, reference, dependency, export = prepared
    policy = graph.with_name("release.json")
    approved = dict(format=1, artifact="dylib", preserve_from=reference)
    if record is not None:
        approved["baseline_evidence"] = record
    policy.write_text(json.dumps(approved))
    before = graph.read_bytes()
    state = json.loads(before)
    node = state["nodes"][str(dependency)]
    seconds = {}

    def deliver(phase, digest, preview=False):
        edits = [] if node["sha256"] == digest else [dict(op="replace", id=dependency, node=dict(node, sha256=digest))]
        request = dict(revision=state["revision"], edits=edits, output=library_name(phase), dry_run=preview)
        start = monotonic()
        reply, response = call(binary, graph, "deliver", request)
        seconds[phase] = monotonic() - start
        if record is not None and not reply["isError"]:
            assert response["preservation"]["baseline_evidence"]["used"] == 8, response
        published = not reply["isError"] and not preview
        assert graph.with_name(request["output"]).exists() == published
        if published:
            saved = json.loads(graph.read_bytes())
            assert saved["revision"] == state["revision"] + int(bool(edits))
            assert saved["nodes"][str(dependency)]["sha256"] == digest
        else:
            assert graph.read_bytes() == before
        return reply, response

    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        observations = {}
        for phase, digest in (("cached_isolated", cached), ("fresh_isolated", fresh)):
            reply, isolated = deliver(phase, digest, preview=True)
            assert not reply["isError"] and isolated["artifact"]["status"] == "verified", isolated
            assert len(isolated["verified_requirements"]) == 8
            observations[phase] = dict(status="verified", single=len(isolated["verified_requirements"]), pairs=0)
        policy.write_text(json.dumps(dict(approved, history_independent=[export])))
        reply, refused = deliver("cached_guarded", cached)
        assert reply["isError"], refused
        [diagnostic] = refused["diagnostics"]
        assert diagnostic["code"] == "native_history_failed", diagnostic
        reply, accepted = deliver("fresh_guarded", fresh)
        assert not reply["isError"] and accepted["artifact"]["status"] == "published", accepted
        history = accepted["history_independent"]
        assert history == [dict(export=export, inputs=8, pairs=64)], history
    statements = [state["nodes"][str(case)]["statement"] for case in diagnostic["history_pair"]]
    result = diagnostic["function_result"]
    assert "tables" in statements[1] and "tables" not in statements[0], statements
    assert result["expected"] == -1 and result["actual"] in (7, 13, 11, 19), result
    refusal = dict(ordered_examples=statements, expected=result["expected"], actual=result["actual"])
    observations.update(
        cached_guarded=dict(status="rejected_history", refusal=refusal),
        fresh_guarded=dict(status="published", single=len(accepted["verified_requirements"]), pairs=history[0]["pairs"]),
    )
    return observations, seconds


def run(binary, repository, root, repetitions):
    version = "3.1.0"
    archive, include = build(repository, version, RELEASES[version], root / version, static=True)
    fixtures = generate_fixtures(root, archive, include)
    parameters = c_constants(include, root, HEADER_IDS)
    assets = root / "archives"
    assets.mkdir()
    fresh, cached = (package(assets, archive, include, reuse) for reuse in (False, True))
    baseline_version = "3.0.0" if repetitions else version
    if repetitions:
        baseline, baseline_include = build(repository, baseline_version, RELEASES[baseline_version],
                                           root / baseline_version, static=True)
        assert c_constants(baseline_include, root, HEADER_IDS) == parameters
        baseline_fresh = package(assets, baseline, baseline_include, False)
    else:
        baseline_fresh, baseline_include = fresh, include
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        start = monotonic()
        prepared = prepare_mizume(binary, root / "mizume", baseline_include, baseline_fresh, fixtures, parameters)
        mizume_setup = monotonic() - start
        compare = None
        if repetitions:
            suite = root / "source-suite"
            start = monotonic()
            approval = controls.install_suite(suite, fixtures, parameters)
            source_setup = monotonic() - start
            graph, reference, _, export = prepared
            policy = graph.with_name("release.json")
            policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=reference,
                                              history_independent=[export])))
            record_started = monotonic()
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                reply, trusted = call(binary, graph, "deliver", dict(revision=1, edits=[], export_library_evidence=True,
                                                                     output=library_name("baseline")))
            assert not reply["isError"] and trusted["artifact"]["status"] == "published", trusted
            assert trusted["history_independent"] == [dict(export=export, inputs=8, pairs=64)], trusted
            record = "baseline-observations.json"
            graph.with_name(record).write_text(json.dumps(trusted["baseline_evidence"]))
            git(graph.parent, "add", "--", record)
            git(graph.parent, "commit", "--quiet", "-m", "Approve observations from the baseline library")
            reference = git(graph.parent, "rev-parse", "HEAD").stdout.strip()
            graph, _, dependency, export = prepared
            prepared = graph, reference, dependency, export
            record_setup = monotonic() - record_started
            for language in controls.LANGUAGES:
                verified = controls.deliver(language, suite, approval, baseline_include,
                                            assets / f"{baseline_fresh}.a", root / library_name("baseline"),
                                            history=True, preview=True)
                assert verified == dict(status="verified", single=8, pairs=64), verified
            runners = ("mizume", "mizume_recorded", *controls.LANGUAGES)
            trials = []
            observed = None
            for rep in range(repetitions):
                order = runners[rep % len(runners):] + runners[:rep % len(runners)]
                timings = {}
                for language in order:
                    if language.startswith("mizume"):
                        graph, *identity = prepared
                        copy = root / f"{language}-{rep}"
                        copytree(graph.parent, copy)
                        evidence, timings[language] = run_mizume(
                            binary, (copy / graph.name, *identity), cached, fresh,
                            record=record if language == "mizume_recorded" else None,
                        )
                    else:
                        evidence, timings[language] = controls.run_control(
                            language, suite, approval, include, assets / f"{fresh}.a", assets / f"{cached}.a",
                            root / f"{language}-{rep}",
                        )
                    if observed is not None and evidence != observed:
                        raise ValueError("three-way release comparison disagreed", language, evidence, observed)
                    observed = evidence
                trials.append(dict(order=order, phase_seconds=timings))
            compare = dict(trials=trials, observations=observed,
                           baseline_release=baseline_version, baseline_commit=RELEASES[baseline_version],
                           setup_seconds=dict(mizume=mizume_setup, shared_source_suite=source_setup,
                                              mizume_baseline_publication_and_record=record_setup),
                           toolchains={tool: command([tool, "--version"], root).decode().splitlines()[0]
                                       for tool in ("clang++", "rustc")},
                           platform=command(["uname", "-sm"], root).decode().strip())
        else:
            observed, _ = run_mizume(binary, prepared, cached, fresh)
    report = dict(upstream_release=version, upstream_commit=RELEASES[version],
                  mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                  single_call_examples_passed=observed["cached_isolated"]["single"],
                  ordered_pairs_passed=observed["fresh_guarded"]["pairs"],
                  approved_example_inputs=observed["fresh_guarded"]["single"],
                  rejected_cache=dict(diagnostic="native_history_failed", **observed["cached_guarded"]["refusal"]),
                  confirmed_graph_unchanged=True, cached_artifact_not_published=True)
    if compare is not None:
        report["comparison"] = compare
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--compare-repetitions", type=int, default=0)
    args = parser.parse_args()
    if args.compare_repetitions < 0:
        parser.error("comparison repetitions cannot be negative")
    with TemporaryDirectory(prefix="mizume-turbojpeg-history-") as work:
        report = run(args.binary.resolve(), args.repository.resolve(), Path(work).resolve(), args.compare_repetitions)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
