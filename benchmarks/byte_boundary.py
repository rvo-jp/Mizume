"""Measure borrowed and copied byte arguments using a pinned upstream XXH32 shared library."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import random
import statistics
import tempfile

from native_process import measured
from upstream_abi import CASES, output

SIZES = {0: 262144, 32: 262144, 4096: 8192, 1048576: 32}
MODES = ("borrow", "copy")
DRIVER = Path(__file__).with_suffix(".c")


def schedule():
    cases = [(length, mode) for length in SIZES for mode in MODES]
    rng = random.Random(0)
    for lap in range(10):
        order = list(cases)
        if lap:
            rng.shuffle(order)
        for length, mode in order:
            yield lap, length, mode


def measure(checkout, log):
    commit = CASES["xxHash"][0]
    if (output("git", "rev-parse", "HEAD", cwd=checkout) != commit
            or output("git", "status", "--porcelain", cwd=checkout)):
        raise ValueError(f"xxHash must be clean at {commit}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lib = root / "libhash.dylib"
        exe = root / "driver"
        output("clang", "-std=c99", "-O2", "-dynamiclib", checkout / "xxhash.c",
               "-Wl,-install_name,@rpath/libhash.dylib", "-o", lib)
        output("clang", "-std=c17", "-O2", "-Wall", "-Werror", "-I", checkout, DRIVER, lib,
               "-Wl,-rpath,@loader_path", "-o", exe)
        references = {n: int(output(exe, "reference", str(n), str(count)).split()[0])
                      for n, count in SIZES.items()}
        with log.open("x") as stream, tempfile.TemporaryFile(mode="w+") as capture:
            config = {"commit": commit, "driver_sha256": hashlib.sha256(DRIVER.read_bytes()).hexdigest(),
                      "clang": output("clang", "--version").splitlines()[0],
                      "system": platform.system(), "release": platform.release(), "architecture": platform.machine(),
                      "seed": 0, "expected": references}
            print(json.dumps({"config": config}), file=stream, flush=True)
            for lap, length, mode in schedule():
                capture.seek(0)
                capture.truncate()
                code, metrics = measured([exe, mode, str(length), str(SIZES[length])], stdout=capture)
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
    samples = {(length, mode): [] for length in SIZES for mode in MODES}
    for row, (lap, length, mode) in zip(rows, schedule(), strict=True):
        if ((row["lap"], row["bytes"], row["mode"], row["calls"], row["hash"])
                != (lap, length, mode, SIZES[length], expected[length])
                or not 0 < row["loop_ns"] <= row["wall_ns"] or row["max_rss_bytes"] <= 0):
            raise ValueError("invalid trial")
        if lap:
            samples[length, mode].append(row)
    result = []
    for length, count in SIZES.items():
        medians = {m: {k: statistics.median(row[k] for row in samples[length, m])
                       for k in ("loop_ns", "max_rss_bytes")} for m in MODES}
        result.append({"bytes": length, "calls": count, "medians": medians,
                       "copy_over_borrow_time": medians["copy"]["loop_ns"] / medians["borrow"]["loop_ns"]})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--xxhash", type=Path, help="pinned upstream checkout")
    options.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.xxhash:
        measure(args.xxhash.resolve(), args.log)
    print(json.dumps(summary(args.log), indent=2))


if __name__ == "__main__":
    main()
