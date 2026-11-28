"""Measure XXH32 copy costs or compare the upstream and direct SPG libraries on the same client."""

import argparse
import json
import os
from pathlib import Path
import platform
import random
import shutil
import statistics
import subprocess
import tempfile

from benchmarks.native.native_process import measured
from benchmarks.native.upstream_abi import CASES, output
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, check_upstream_signature, core, sha

SIZES = {0: 262144, 32: 262144, 4096: 8192, 1048576: 32}
MODES = ("borrow", "copy")
DRIVER = Path(__file__).with_suffix(".c")


def schedule(modes=MODES):
    cases = [(length, mode) for length in SIZES for mode in modes]
    rng = random.Random(0)
    for lap in range(10):
        order = list(cases)
        if lap:
            rng.shuffle(order)
        for length, mode in order:
            yield lap, length, mode


def loaded_library(client, library):
    probe = subprocess.run([client, "reference", "32", "1"], check=True, timeout=30,
                           capture_output=True, text=True, env={**os.environ, "DYLD_PRINT_LIBRARIES": "1"})
    paths = [line.split("> ", 1)[-1] for line in probe.stderr.splitlines() if line.endswith("/" + library.name)]
    if len(paths) != 1 or not Path(paths[0]).samefile(library):
        raise ValueError("client did not load the designated XXH32 implementation")
    return sha(library)


def measure(checkout, log, direct_binary=None, word_read=False):
    commit = CASES["xxHash"][0]
    if (output("git", "rev-parse", "HEAD", cwd=checkout) != commit
            or output("git", "status", "--porcelain", cwd=checkout)):
        raise ValueError(f"xxHash must be clean at {commit}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lib = root / (LIB if direct_binary else "libhash.dylib")
        exe = root / "driver"
        output("clang", "-std=c99", "-O2", "-dynamiclib", checkout / "xxhash.c",
               f"-Wl,-install_name,@rpath/{lib.name}", "-o", lib)
        output("clang", "-std=c17", "-O2", "-Wall", "-Werror", "-I", checkout, DRIVER, lib,
               "-Wl,-rpath,@loader_path", "-o", exe)
        commands = {mode: (exe, mode) for mode in MODES}
        details = {}
        if direct_binary:
            if "@rpath/" + LIB not in output("otool", "-L", exe):
                raise ValueError("client must link to the upstream library")
            commands = {"upstream": (exe, "reference")}
            details = {"mizume_sha256": sha(direct_binary), "client_sha256": sha(exe),
                       "upstream_library_sha256": loaded_library(exe, lib)}
            for mode in (("mizume", "word") if word_read else ("mizume",)):
                directory = root / mode
                directory.mkdir()
                build = core(directory, direct_binary, "migrated", direct=True, word_read=(mode == "word"))
                prototype = check_upstream_signature(directory, checkout)
                copied = Path(shutil.copy2(exe, directory / exe.name))
                if sha(copied) != sha(exe) or prototype != details.get("prototype", prototype):
                    raise ValueError("expected identical clients and compatible signatures")
                name = "direct" if mode == "mizume" else mode
                details.update({name + "_build": build, "prototype":prototype,
                                "loaded_" + name + "_sha256":loaded_library(copied, directory / LIB)})
                commands[mode] = (copied, "reference")
        references = {n: int(output(exe, "reference", str(n), str(count)).split()[0])
                      for n, count in SIZES.items()}
        with log.open("x") as stream, tempfile.TemporaryFile(mode="w+") as capture:
            config = {"commit": commit, "driver_sha256": sha(DRIVER), **details,
                      "clang": output("clang", "--version").splitlines()[0],
                      "system": platform.system(), "release": platform.release(), "architecture": platform.machine(),
                      "seed": 0, "expected": references}
            print(json.dumps({"config": config}), file=stream, flush=True)
            for lap, length, mode in schedule(commands):
                capture.seek(0)
                capture.truncate()
                code, metrics = measured([*commands[mode], str(length), str(SIZES[length])], stdout=capture)
                capture.seek(0)
                if code != 0:
                    raise ValueError(f"{mode}/{length} failed its boundary or execution check with {code}")
                value, elapsed = map(int, capture.read().split())
                if value != references[length]:
                    raise ValueError("final hash differs from the direct upstream result")
                record = {"lap": lap, "bytes": length, "mode": mode, "calls": SIZES[length],
                          "hash": value, "loop_ns": elapsed, **metrics}
                print(json.dumps(record), file=stream, flush=True)


def summary(log):
    config, *rows = map(json.loads, log.read_bytes().splitlines())
    config = config["config"]
    expected = {int(k): v for k, v in config["expected"].items()}
    if (config["seed"] != 0 or config["commit"] != CASES["xxHash"][0] or set(expected) != set(SIZES)
            or any(type(v) is not int or not 0 <= v < 2**32 for v in expected.values())):
        raise ValueError("invalid reference or schedule")
    modes = ("upstream", "mizume") if "direct_build" in config else MODES
    if "direct_build" in config:
        baseline = DRIVER.parent.parent / "docs/measurements/upstream-byte-boundary-9765039.jsonl"
        with baseline.open() as source:
            oracle = json.loads(next(source))["config"]
        if any(config[key] != oracle[key] for key in ("commit", "driver_sha256", "expected")):
            raise ValueError("upstream reference differs from the previously measured driver")
        hashes = [config[key] for key in ("mizume_sha256", "client_sha256", "upstream_library_sha256")]
        hashes.extend(config["direct_build"][key] for key in ("graph_sha256", "library_sha256"))
        if (any(len(h) != 64 or any(c not in "0123456789abcdef" for c in h) for h in hashes)
                or config["loaded_direct_sha256"] != config["direct_build"]["library_sha256"]
                or config["upstream_library_sha256"] == config["loaded_direct_sha256"]
                or config["prototype"] != "uint32_t (*)(const void *, size_t, uint32_t)"):
            raise ValueError("invalid comparison artifacts")
    if "word_build" in config:
        modes = ("upstream", "mizume", "word")
        old, new = config["direct_build"], config["word_build"]
        if (config["loaded_word_sha256"] != new["library_sha256"]
                or new["graph_sha256"] == old["graph_sha256"]):
            raise ValueError("expected distinct, verified byte and word implementations")
    samples = {(length, mode): [] for length in SIZES for mode in modes}
    for row, (lap, length, mode) in zip(rows, schedule(modes), strict=True):
        if ((row["lap"], row["bytes"], row["mode"], row["calls"], row["hash"])
                != (lap, length, mode, SIZES[length], expected[length])
                or not 0 < row["loop_ns"] <= row["wall_ns"] or row["max_rss_bytes"] <= 0):
            raise ValueError("invalid trial")
        if lap:
            samples[length, mode].append(row)
    result = []
    for length, count in SIZES.items():
        medians = {m: {k: statistics.median(row[k] for row in samples[length, m])
                       for k in ("loop_ns", "max_rss_bytes")} for m in modes}
        row = {"bytes": length, "calls": count, "medians": medians}
        if modes == MODES:
            row["copy_over_borrow_time"] = medians["copy"]["loop_ns"] / medians["borrow"]["loop_ns"]
        else:
            for field in ("loop_ns", "max_rss_bytes"):
                row["mizume_over_upstream_" + field] = medians["mizume"][field] / medians["upstream"][field]
            row["within_margin"] = (row["mizume_over_upstream_loop_ns"] <= 1.10
                                    and row["mizume_over_upstream_max_rss_bytes"] <= 1.25)
            if "word" in medians:
                for field in ("loop_ns", "max_rss_bytes"):
                    row["word_over_upstream_" + field] = medians["word"][field] / medians["upstream"][field]
                row["word_over_mizume_loop_ns"] = medians["word"]["loop_ns"] / medians["mizume"]["loop_ns"]
                row["word_within_margin"] = (row["word_over_upstream_loop_ns"] <= 1.10
                                             and row["word_over_upstream_max_rss_bytes"] <= 1.25)
        result.append(row)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--direct-binary", type=Path, help="compare this Mizume build with the upstream library")
    parser.add_argument("--word-read", action="store_true", help="also measure the explicit four-byte read on the same binary")
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--xxhash", type=Path, help="pinned upstream checkout")
    options.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.word_read and not args.direct_binary:
        parser.error("--word-read requires --direct-binary")
    if args.direct_binary and not args.xxhash:
        parser.error("--direct-binary requires --xxhash")
    if args.xxhash:
        measure(args.xxhash.resolve(), args.log, args.direct_binary.resolve() if args.direct_binary else None, args.word_read)
    print(json.dumps(summary(args.log), indent=2))


if __name__ == "__main__":
    main()
