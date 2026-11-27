"""Compare recovered scheduling with C++ and Rust release gates that reuse a proof harness."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from platform import machine, system
import re
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.crc32c_table_proof import ok
from benchmarks.file_folds.derive_finite_join import EXCEPTION_BYTE, EXCEPTION_COUNT, fixtures, seed
from benchmarks.file_folds.derive_variable_join import approve
from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured


HERE = Path(__file__).resolve().parent


def prove(tool, source, arm):
    if arm == "cpp":
        arguments = ["--cpp11", "--function", "compare_steps", "-DPROVE_JOIN",
                     "--unwind", "3", "--unwinding-assertions",
                     "--slice-formula", "--sat-solver", "cadical", "--json-ui"]
    else:
        arguments = ["--harness", "compare_steps"]
    env = dict(os.environ, PATH=os.pathsep.join([str(tool.parent), os.environ.get("PATH", os.defpath)]))
    start = monotonic()
    result = run([tool, *arguments, source.name], cwd=source.parent, env=env, capture_output=True,
                 text=True, timeout=60)
    seconds = monotonic() - start
    if arm == "cpp":
        checks = [item for row in json.loads(result.stdout) for item in row.get("result", [])]
        verdict = {item["description"]:item["status"] for item in checks}
        failed = result.returncode == 10
    else:
        rows = re.findall(r'Status: (SUCCESS|FAILURE|UNDETERMINED|UNREACHABLE)\s+- Description: (.*)', result.stdout)
        verdict = {name.strip('"'):value for value, name in rows}
        failed = result.returncode == 1
    if (result.returncode != 0 and not failed) or verdict.get("finite_join") not in ("SUCCESS", "FAILURE"):
        raise ValueError((arm, result.returncode, verdict, result.stdout[-1600:], result.stderr[-1200:]))
    assert failed == (verdict["finite_join"] == "FAILURE"), (arm, verdict)
    assert all(value in ("SUCCESS", "UNREACHABLE")
               for name, value in verdict.items() if name != "finite_join"), (arm, verdict)
    return not failed, seconds


def compile_runtime(root):
    runtime = root / "runtime.o"
    run(["clang", "-std=c17", "-O2", "-pthread", "-DMIZUME_BYTE_LIMIT=8388608", "-DMIZUME_FILE_PARALLEL",
         "-c", ROOT / "src/file_runtime.c", "-o", runtime], check=True, timeout=15)
    return runtime


def compile_variant(arm, source, runtime, accepted, *, initial, words):
    folder = source.parent
    driver = folder / "driver.o"
    run(["clang", "-std=c17", "-O2", f"-DINITIAL_COUNT={initial}", f"-DSTATE_WORDS={words}",
         f"-DPROVED_JOIN={int(accepted)}", "-c", HERE / "finite_state_driver.c", "-o", driver],
        check=True, timeout=15)
    image = folder / "csv_rows"
    common = [driver, runtime, "-pthread", "-o", image]
    if arm == "cpp":
        run(["clang++", "-std=c++17", "-O2", source, *common], check=True, timeout=15)
    else:
        library = folder / "step.a"
        run(["rustc", "--edition", "2024", "--crate-type", "staticlib", "-Copt-level=3",
             "-Cpanic=abort", source, "-o", library], check=True, timeout=30)
        run(["clang", driver, runtime, library, "-pthread", "-o", image], check=True, timeout=20)
    return image


def source_variants(root, cbmc, kani):
    runtime = compile_runtime(root)
    results = {}
    for arm, tool, suffix in (("cpp", cbmc, "cpp"), ("rust", kani, "rs")):
        template = (HERE / f"finite_state_control.{suffix}").read_text()
        assert template.count("= false;") == 1
        for stage, changed in (("initial", False), ("revised", True)):
            name = f"{arm}_{stage}"
            folder = root / name
            folder.mkdir()
            source = folder / f"state.{suffix}"
            source.write_text(template.replace("= false;", "= true;") if changed else template)
            digest = sha256(source.read_bytes()).hexdigest()
            accepted, proof_seconds = prove(tool, source, arm)
            assert accepted == (not changed), (arm, stage, accepted)
            start = monotonic()
            image = compile_variant(arm, source, runtime, accepted, initial=EXCEPTION_COUNT, words=2)
            assert sha256(source.read_bytes()).hexdigest() == digest
            results[name] = dict(arm=arm, stage=stage, image=image, parallel=accepted,
                                 source_sha256=digest, proof_seconds=proof_seconds, compile_seconds=monotonic()-start)
    return results


def graph_variants(binary, root):
    graph = root / "rows.spg.json"
    scope = seed(binary, graph, initial=EXCEPTION_COUNT, configurable=True)
    git(root, "init", "--quiet")
    baseline = approve(graph)
    before = json.loads(graph.read_bytes())
    policy = root / "release.json"
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline,
                                      fold_parallel_lanes=4)))
    results = {}
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY":str(policy)}):
        for stage, changed in (("initial", False), ("revised", True)):
            name = f"mizume_{stage}"
            edits = [dict(op="replace", id=scope["control"], node=dict(kind="bool", value=True))] if changed else []
            start = monotonic()
            receipt = ok(binary, graph, "deliver", dict(revision=before["revision"], output=name, edits=edits))
            elapsed = monotonic()-start
            observed = receipt["fold_parallel"]
            assert observed.get("finite_folds", 0) == int(not changed), receipt
            if changed:
                assert observed["skipped"] == {"counter_dependent_transition":1}, receipt
            assert receipt["artifact"]["status"] == "published"
            results[name] = dict(arm="mizume", stage=stage, image=root / name, parallel=not changed,
                                 source_sha256=sha256(graph.read_bytes()).hexdigest(),
                                 delivery_seconds=elapsed, profile=observed)
    after = json.loads(graph.read_bytes())
    assert after["revision"] == before["revision"] + 1
    assert after["nodes"] == before["nodes"] | {str(scope["control"]):dict(kind="bool", value=True)}
    return results


def compare(binary, cbmc, kani, root, repetitions):
    images = source_variants(root, cbmc, kani) | graph_variants(binary, root)
    incoming, outgoing = root / "input", root / "output"
    data = fixtures()
    data["witness"] = bytes([EXCEPTION_BYTE]) + b"\n" * (512 * 1024)
    rows = {}

    def observe(variant, expected):
        status, usage = measured([variant["image"], incoming, outgoing])
        observed = tuple(map(int, outgoing.read_text().splitlines()))
        assert status == 0 and observed == expected, (variant["arm"], variant["stage"], observed, expected)
        return usage

    for name, payload in data.items():
        incoming.write_bytes(payload)
        prior = csv.field_size_limit(max(csv.field_size_limit(), len(payload)))
        try:
            rows[name] = sum(1 for _ in csv.reader(StringIO(payload.decode("ascii"), newline=""), strict=True))
        finally:
            csv.field_size_limit(prior)
        for variant in images.values():
            expected = (EXCEPTION_COUNT, 1) if name == "witness" and variant["stage"] == "revised" else (EXCEPTION_COUNT + rows[name], 0)
            observe(variant, expected)
    incoming.write_bytes(data["large"])
    for index in range(repetitions):
        ordered = tuple(images.values())
        position = index % len(ordered)
        for variant in ordered[position:] + ordered[:position]:
            variant.setdefault("native_observations", []).append(observe(variant, (EXCEPTION_COUNT + rows["large"], 0)))
    for variant in images.values():
        image = variant.pop("image")
        variant["artifact_sha256"] = sha256(image.read_bytes()).hexdigest()
        variant["native_median_ms"] = median(row["wall_ns"] for row in variant["native_observations"]) / 1e6
    versions = {name:run([tool, "--version"], check=True, capture_output=True, text=True).stdout.splitlines()[0]
                for name, tool in (("cbmc", cbmc), ("kani", kani))}
    return dict(platform=system(), machine=machine(), tools=versions, initial_count=EXCEPTION_COUNT,
                independent_rows=rows, variants=images)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--cbmc", required=True, type=Path)
    parser.add_argument("--kani", required=True, type=Path)
    parser.add_argument("--repetitions", type=int, default=12)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-source-join-") as directory:
        result = compare(args.binary.resolve(), args.cbmc.resolve(), args.kani.resolve(),
                         Path(directory).resolve(), args.repetitions)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
