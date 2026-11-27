"""Compare codec work and handle policy on the same validated native ABI."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from platform import machine, system
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import turbojpeg_release as release
from benchmarks.compatibility.turbojpeg_mode_state import POLICIES, RELEASES, build
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_format import LINUX, library_name
from benchmarks.recovery.literal_repair_replay import call


GEOMETRY = ("-DJPEG_MAX_SIDE=96", "-DJPEG_SLOT_BYTES=65536")
RUNTIME = Path(__file__).with_suffix(".c")
ARMS = ("mizume", "rust", "cpp")
ROUNDS = 18
RUNS = 3
WORKLOADS = ("tiny_steady", "tiny_switch", "large_steady", "large_switch")


def native_programs(binary, root, archive, probe, version):
    root.mkdir()
    project = root / "project"
    project.mkdir()
    seed = project / "seed.spg.json"
    policy = root / "policy.json"
    policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=dict(
        executable=str(probe), sha256=release.digest(probe), metrics=True))))
    published, rejected = {}, {}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archive.parent),
                                 "MIZUME_RELEASE_POLICY": str(policy)}):
        _, split = release.program(binary, seed, archive.stem)
        base = seed.read_bytes()
        graph = project / "encoder.spg.json"
        for language in ARMS:
            for index, choice in enumerate(POLICIES):
                name = f"{language}/{choice}"
                artifact = project / library_name(f"{language}-{choice}")
                invalid = version == "3.0.0" and choice == "reuse"
                if language == "mizume":
                    graph.write_bytes(base)
                    reply, receipt = call(binary, graph, "deliver", dict(
                        revision=1, output=artifact.name,
                        edits=[dict(op="replace", id=split, node=dict(kind="i32", value=index))],
                    ))
                    if invalid:
                        issue, = receipt["diagnostics"]
                        if (not reply["isError"] or issue["code"] != "release_probe_failed"
                                or issue["release_probe_execution"]["code"] != 19
                                or artifact.exists() or graph.read_bytes() != base):
                            raise ValueError(name, receipt)
                        metrics = issue["release_probe_metrics"]
                    else:
                        if (reply["isError"] or receipt["artifact"]["status"] != "published"
                                or receipt["native_probe"]["artifact_sha256"] != release.digest(artifact)):
                            raise ValueError(name, receipt)
                        metrics = receipt["native_probe"]["metrics"]
                else:
                    release.compile_control(language, index, archive, artifact)
                    output = project / "observed.json"
                    observed = subprocess.run([probe, artifact, output], capture_output=True, timeout=30)
                    if observed.returncode != (19 if invalid else 0):
                        raise ValueError(name, observed.returncode, observed.stderr)
                    metrics = json.loads(output.read_text())
                want = dict(boundary_checks=3, encoder_acquisitions=(12, 21, 27)[index],
                            passed=30 if invalid else 42, wrong_mode=12 if invalid else 0)
                if metrics != want:
                    raise ValueError(name, metrics)
                if invalid:
                    rejected[name] = metrics
                else:
                    published[name] = artifact
    return published, rejected


def measure(executable, artifacts):
    """Match every sample with the startup verification and its paired round."""
    checks = {workload: {} for workload in WORKLOADS}
    samples = {workload: {} for workload in WORKLOADS}
    names = tuple(artifacts)
    for line in command([executable, *artifacts.values()], executable.parent).decode().splitlines():
        kind, workload, index, *fields = line.split()
        name = names[int(index)]
        if kind == "check":
            acquisitions, fingerprint, iterations = fields
            checks[workload][name] = dict(acquisitions=int(acquisitions), fingerprint=fingerprint,
                                          iterations=int(iterations))
        elif kind == "sample":
            round_number, elapsed = map(int, fields)
            series = samples[workload].setdefault(name, [])
            if round_number != len(series) or elapsed <= 0:
                raise ValueError("unexpected sample order or elapsed time", line)
            series.append(elapsed)
        else:
            raise ValueError("unexpected probe output", line)
    for workload in WORKLOADS:
        if (set(checks[workload]) != set(names) or set(samples[workload]) != set(names)
                or len({row["fingerprint"] for row in checks[workload].values()}) != 1
                or any(len(series) != ROUNDS for series in samples[workload].values())):
            raise ValueError("incomplete or inconsistent native observations", workload)
        expected_switch = {"reuse": 1, "recreate_on_disable": 2, "recreate_on_change": 4}
        for name, observation in checks[workload].items():
            expected = expected_switch[name.split("/")[1]] if workload.endswith("_switch") else 1
            if observation["acquisitions"] != expected:
                raise ValueError("the timed program used a different handle policy", name, observation)
    return checks, samples


def experiment(binary, repository, root):
    assets = root / "archives"
    assets.mkdir()
    builds = {version: build(repository, version, RELEASES[version], root / version, static=True)
              for version in release.VERSIONS}
    decoder, include = builds["3.1.0"]
    probe, timing = root / "release-probe", root / "runtime-probe"
    for source, output in ((release.PROBE, probe), (RUNTIME, timing)):
        command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include,
                 *GEOMETRY, source, decoder, *(["-ldl"] if LINUX else []), "-o", output], root)
    releases = {}
    for version, (vendor, headers) in builds.items():
        archive = release.bind_archive(vendor, headers, assets, geometry=GEOMETRY)
        artifacts, rejected = native_programs(binary, root / f"variants-{version}", archive, probe, version)
        runs = []
        compared = None
        for run in range(RUNS):
            options = artifacts if run % 2 == 0 else dict(reversed(list(artifacts.items())))
            checks, samples = measure(timing, options)
            if compared is not None and compared != checks:
                raise ValueError("reordering candidates changed the native results")
            compared = checks
            runs.append(samples)
        results = {}
        for workload, choices in compared.items():
            results[workload] = {}
            for name, metadata in choices.items():
                per_run = [median(run[workload][name]) / metadata["iterations"] for run in runs]
                results[workload][name] = dict(**metadata, median_ns=round(median(per_run), 2),
                                               run_medians_ns=[round(ns, 2) for ns in per_run])
        releases[version] = dict(archive_sha256=archive.stem, comparisons=results, rejected=rejected,
                                 eligible_artifacts={name: release.digest(path) for name, path in artifacts.items()})
    return dict(target=f"{system()} {machine()}", processor_sha256=release.digest(binary),
                compiler=command(["clang", "--version"], root).decode().splitlines()[0],
                rounds=ROUNDS, processes=RUNS, releases=releases)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-turbojpeg-runtime-") as temporary:
        report = experiment(args.binary.resolve(), args.repository.resolve(), Path(temporary).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
