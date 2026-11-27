"""Test synthesis of a table-driven byte update from the original function alone."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption
from benchmarks.compatibility.crc32c_table_proof import bitwise_step, lookup_step, low_byte, ok, signed
from benchmarks.file_folds.file_fold_schedule import BLOCK
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.native.native_process import measured


SIZE = 8 * 1024 * 1024


def seed(binary, project, *, entry_step="checksum", buffer_bytes=BLOCK, initial=0):
    edit = GraphEdits()
    checksum = bitwise_step(edit)
    state, byte = edit.parameters(("state", "byte"))
    sum_byte = edit.function("sum_byte", [state, byte], edit.binary("add", edit.read(state), edit.read(byte)))
    steps = {"checksum": checksum, "sum_byte": sum_byte}
    if entry_step == "nonlinear":
        steps[entry_step] = lookup_step(edit, "nonlinear_table", corrupt_at=113)[0]
    boundary = {}
    for name, step in steps.items():
        params = edit.parameters(("state", "byte"))
        call = edit.node("call", function=step, args=[edit.read(param) for param in params])
        function = edit.function(name + "_update", params, call)
        boundary[name] = (function, call)
        edit.node("c_export", symbol="observe_" + name, function=function,
                  signature=dict(params=["u32", "u32"], returns="u32"))
    path, output = [edit.node("parameter", name=name, ty="path") for name in ("path", "output")]
    state, byte = edit.parameters(("state", "byte"))
    update = edit.node("call", function=boundary[entry_step][0], args=[edit.read(state), edit.read(byte)])
    fold = edit.node("fold_file", path=edit.read(path), initial=edit.integer(initial), state=state, byte=byte,
                     update=update, max_buffer_bytes=buffer_bytes)
    buffer = edit.node("byte_buffer", name="text")
    append = edit.node("append_i32", buffer=buffer, value=fold)
    store = edit.node("save_bytes", buffer=buffer, path=edit.read(output))
    entry = edit.node("function", name="report", params=[path, output], returns="i32",
                      body=edit.node("block", statements=[buffer, append, store]), result=edit.integer(0))
    public_steps = [function for function, _ in boundary.values()]
    edit.node("module", name="experiment", functions=[entry, *steps.values(), *public_steps],
              exports=[entry, *public_steps])
    edit.requests.append(dict(op="set_entry", entry=entry))
    requirement = ("Empty file retains the CRC32C initial state" if entry_step != "sum_byte"
                   else "An empty file retains the initial sum")
    edit.node("requirement", retained=True, statement=requirement,
              targets=[entry], inputs=["input", "out"], exit_code=0,
              files=dict(setup=dict(input=""), expect=dict(out=str(initial))))
    edit.commit(binary, project)
    branch = project.parent
    git(branch, "init", "--quiet")
    git(branch, "add", project.name)
    git(branch, "commit", "--quiet", "-m", "Approve original byte updates")
    baseline = git(branch, "rev-parse", "HEAD").stdout.strip()
    return baseline, boundary


def derive(binary, graph, name, target, original_call, observe, commit):
    before = graph.read_bytes()
    snapshot = json.loads(before)
    revision = snapshot["revision"]
    edit = GraphEdits(revision, snapshot["next_id"])
    state, byte = edit.parameters(("state", "byte"))
    index = low_byte(edit, edit.binary("bit_xor", edit.read(state), edit.read(byte)))
    lookup = edit.node("i32_table", index=index, default=0,
                       values=[signed(observe(index, 0)) for index in range(256)])
    upper = edit.binary("logical_shift_right", edit.read(state), edit.integer(8))
    result = edit.binary("bit_xor", upper, lookup)
    candidate = edit.function(name + "_generated", [state, byte], result)
    old = snapshot["nodes"][str(original_call)]
    edit.requests.append(dict(op="replace", id=original_call, node=dict(old, function=candidate)))
    started = monotonic()
    edit.commit(binary, graph)
    proof = ok(binary, graph, "review", dict(base_commit=commit, section="equivalence", target=target))["equivalence"]
    duration = monotonic() - started
    if proof["status"] != "equivalent":
        graph.write_bytes(before)
    return dict(proof=proof, construction_and_proof_seconds=duration, emitted_table_bytes=4 * 257,
                anchor_observations=256)


def observe_file(image, path, output, expected):
    status, usage = measured([image, path, output])
    assert status == 0 and (int(output.read_text()) & 0xffffffff) == expected, (image, status)
    return usage


def run_study(binary, root, repetitions):
    project = root / "fold.spg.json"
    commit, targets = seed(binary, project)
    source = project.read_bytes()
    original_name = library_name("original")
    ok(binary, project, "build", dict(artifact="dylib", output=original_name))
    original = ctypes.CDLL(str(root / original_name))
    ok(binary, project, "deliver", dict(revision=1, output="arithmetic", edits=[]))
    outcomes = {}
    for name in ("sum_byte", "checksum"):
        fn = getattr(original, "observe_" + name)
        fn.argtypes, fn.restype = (ctypes.c_uint32, ctypes.c_uint32), ctypes.c_uint32
        outcomes[name] = derive(binary, project, name, *targets[name], fn, commit)
        proof = outcomes[name]["proof"]
        if name == "sum_byte":
            assert proof["status"] == "different", proof
            state, byte = proof["inputs"]
            assert proof["baseline_result"] == signed((state + byte) & 0xffffffff), proof
            assert project.read_bytes() == source
        else:
            assert proof["status"] == "equivalent", proof
    ok(binary, project, "deliver", dict(revision=2, output="derived", edits=[]))
    return dict(source_sha256=sha256(source).hexdigest(), candidates=outcomes,
                **measure_images(root, repetitions))


def run_release(binary, root, repetitions, *, include_parallel=False, checkout=None):
    project = root / "fold.spg.json"
    buffer_bytes = 1024 * 1024 if include_parallel else BLOCK
    commit, _ = seed(binary, project, buffer_bytes=buffer_bytes)
    source = project.read_bytes()
    policy = root / "release.json"
    publication = {}
    profiles = {"arithmetic": (0, 1), "derived": (1028, 1)}
    if include_parallel:
        profiles.update({"parallel": (0, 4), "parallel_derived": (1028, 4)})
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        for name, (budget, lanes) in profiles.items():
            approval = dict(format=1, artifact="executable", preserve_from=commit, fold_lookup_budget_bytes=budget)
            if include_parallel:
                approval["fold_parallel_lanes"] = lanes
            policy.write_text(json.dumps(approval), encoding="utf-8")
            request = dict(revision=1, output=name, edits=[])
            start = monotonic()
            dry_run = ok(binary, project, "deliver", dict(request, dry_run=True))
            preflight_seconds = monotonic() - start
            start = monotonic()
            released = ok(binary, project, "deliver",
                          dict(request, expected_preflight_sha256=dry_run["preflight_sha256"]))
            release_seconds = monotonic() - start
            assert released["artifact"]["sha256"] == dry_run["artifact"]["sha256"]
            assert released["fold_lookup"] == dry_run["fold_lookup"]
            assert released["fold_lookup"]["table_bytes"] == budget
            assert released["fold_lookup"]["specialized_calls"] == (1 if budget else 0)
            assert project.read_bytes() == source
            publication[name] = dict(lookup=released["fold_lookup"], preflight_seconds=preflight_seconds,
                                     release_seconds=release_seconds, preflight_sha256=dry_run["preflight_sha256"],
                                     release_policy_sha256=released["release_policy_sha256"])
            if include_parallel:
                assert released["fold_parallel"] == dry_run["fold_parallel"]
                assert released["fold_parallel"]["linear_folds"] == int(lanes > 1)
                publication[name]["parallel"] = released["fold_parallel"]
    images = list(profiles)
    result = dict(source_sha256=sha256(source).hexdigest(), publication=publication)
    if checkout is not None:
        result["controls"] = build_controls(checkout, root, buffer_bytes)
        images.extend(("cpp_crc32c", "rust_crc32c"))
    return dict(result, **measure_images(root, repetitions, images, buffer_bytes))


def compare_preflights(binary, reference, root, repetitions):
    project = root / "fold.spg.json"
    commit, _ = seed(binary, project)
    source = project.read_bytes()
    policy = root / "release.json"
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=commit,
                                      fold_lookup_budget_bytes=1028)), encoding="utf-8")
    tools = {"branch_table": reference, "affine_table": binary}
    results = {name:[] for name in tools}
    request = dict(revision=1, output="checksum", edits=[], dry_run=True)
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        for repeat in range(repetitions):
            order = tuple(tools)
            for name in (order if repeat % 2 == 0 else order[::-1]):
                started = monotonic()
                observed = ok(tools[name], project, "deliver", request)
                seconds = monotonic() - started
                results[name].append(dict(seconds=seconds, **observed["fold_lookup"],
                                          artifact_sha256=observed["artifact"]["sha256"]))
    assert project.read_bytes() == source
    assert all(row["specialized_calls"] == 1 for row in results["affine_table"]), results
    artifacts = {row["artifact_sha256"] for rows in results.values() for row in rows
                 if row["specialized_calls"] == 1}
    assert len(artifacts) == 1, artifacts
    passing = {name:[row["seconds"] for row in rows if row["specialized_calls"]]
               for name, rows in results.items()}
    return dict(platform=system(), machine=machine(), source_sha256=sha256(source).hexdigest(),
                compiler_sha256={name:sha256(path.read_bytes()).hexdigest() for name, path in tools.items()},
                preflight_median_passing_seconds={name:median(seconds) if seconds else None
                                                  for name, seconds in passing.items()},
                observations=results)


def build_controls(checkout, root, buffer_bytes):
    build = root / "upstream"
    crc32c_adoption.build_upstream(checkout, build, shared=False)
    archive = build / "libcrc32c.a"
    runtime = root / "runtime.o"
    run(["clang", "-std=c17", "-O2", "-DMIZUME_BYTE_LIMIT=8388608", "-c",
         ROOT / "src/file_runtime.c", "-o", runtime], check=True, timeout=15)
    control = Path(__file__).with_name("crc32c_platform_control")
    common = [runtime, archive]
    run(["clang++", "-std=c++20", "-O2", f"-DINPUT_BUFFER_BYTES={buffer_bytes}",
         "-I", checkout / "include", control.with_suffix(".cpp"), *common, "-o", root / "cpp_crc32c"],
        check=True, timeout=15)
    library = "stdc++" if crc32c_adoption.LINUX else "c++"
    run(["rustc", "--edition", "2024", "-C", "opt-level=3", control.with_suffix(".rs"),
         *(f"-Clink-arg={path}" for path in common), "-l", library, "-o", root / "rust_crc32c"],
        check=True, timeout=20, env={**os.environ, "INPUT_BUFFER_BYTES":str(buffer_bytes)})
    return dict(upstream=crc32c_adoption.UPSTREAM, archive_sha256=sha256(archive.read_bytes()).hexdigest(),
                same_runtime=True, buffer_bytes=buffer_bytes)


def measure_images(root, repetitions, images=("arithmetic", "derived"), buffer_bytes=BLOCK):
    output = root / "out"
    cases = {
        "empty": b"",
        "standard": b"123456789",
        "all_bytes": bytes(range(256)),
        "across_chunks": bytes(range(256)) * (buffer_bytes // 256) + b"x",
        "large": bytes(range(256)) * (SIZE // 256),
    }
    expected = {}
    for name, data in cases.items():
        fixture = root / name
        fixture.write_bytes(data)
        expected[name] = crc32c_adoption.checksum(0, data)
        for image in images:
            observe_file(root / image, fixture, output, expected[name])
    assert expected["standard"] == 0xe3069283
    oversized = root / "oversized"
    with oversized.open("wb") as file:
        file.truncate(SIZE + 1)
    failures = {"absent": 74, "oversized": 65}
    for source, status in failures.items():
        for image in images:
            output.write_text("keep", encoding="utf-8")
            returned, _ = measured([root / image, root / source, output])
            assert returned == status and output.read_text() == "keep", (image, source, status, returned)
    timings = {name: [] for name in images}
    for index in range(repetitions):
        rotation = index % len(images)
        names = tuple(timings)
        order = names[rotation:] + names[:rotation]
        for name in order:
            timings[name].append(observe_file(root / name, root / "large", output, expected["large"]))
    return dict(platform=system(), machine=machine(), independently_checked_crc32c=expected,
                file_failures=failures, large_bytes=SIZE,
                images={name: dict(sha256=sha256((root / name).read_bytes()).hexdigest(),
                                   bytes=(root / name).stat().st_size,
                                   median_wall_ns=median(row["wall_ns"] for row in timings[name]),
                                   observations=timings[name]) for name in timings})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--kernel", action="store_true", help="derive and prove at publication without SPG edits")
    modes.add_argument("--kernel-parallel", action="store_true", help="also compare derived parallel joins")
    modes.add_argument("--compare-proof-to", type=Path, help="compare preflight with the prior table decision tree")
    parser.add_argument("--checkout", type=Path, help="also build C++ and Rust controls using an upstream 1.1.2 checkout")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    if args.checkout and not (args.kernel or args.kernel_parallel):
        parser.error("--checkout requires a kernel release comparison")
    with TemporaryDirectory(prefix="mizume-derived-fold-") as directory:
        root, binary = Path(directory).resolve(), args.binary.resolve()
        if args.compare_proof_to:
            result = compare_preflights(binary, args.compare_proof_to.resolve(), root, args.repetitions)
        elif args.kernel or args.kernel_parallel:
            result = run_release(binary, root, args.repetitions, include_parallel=args.kernel_parallel,
                                 checkout=args.checkout.resolve() if args.checkout else None)
        else:
            result = run_study(binary, root, args.repetitions)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
