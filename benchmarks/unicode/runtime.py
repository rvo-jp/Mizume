"""Run the preregistered Unicode 16 native workloads and retain every measurement."""
import argparse
import itertools
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import tempfile

from abi_equivalence import build_bridge
from releases import RELEASES, library
from specification import Specification


def run(binary, assets, repo, temp, layout):
    version, ucd, commit, _ = RELEASES[-1]
    upstream = library(repo, temp, version, commit)
    old_include = temp / "utf8proc.h"
    old_include.write_bytes(subprocess.check_output(
        ["git", "-C", repo, "show", f"{RELEASES[0][2]}:utf8proc.h"]))
    candidate = temp / "candidate"
    candidate.mkdir()
    build_bridge(binary, candidate, Specification(assets, ucd, unassigned_other=True), temp, layout)
    exe = temp / "workload"
    subprocess.run(["clang", "-O2", "-std=c17", "-I", temp, Path(__file__).with_name("workload.c"),
                    upstream / "libutf8proc.dylib", "-o", exe], check=True)
    paths = {"upstream": upstream, "coctra": candidate}
    workloads = ["ascii", "indic", "emoji", "scalar"]
    rng = random.Random(1201)
    records = []
    values = {}
    for repetition in range(8):
        order = list(itertools.product(workloads, paths))
        rng.shuffle(order)
        for work, arm in order:
            result = subprocess.check_output([exe, work], text=True,
                                             env={**os.environ, "DYLD_LIBRARY_PATH": str(paths[arm])})
            loaded, data, ns, rss, breaks, trace = result.split()
            if data != ucd or loaded != (version if arm == "upstream" else "coctra-rules"):
                raise ValueError("wrong loaded native candidate")
            if values.setdefault(work, (breaks, trace)) != (breaks, trace):
                raise ValueError(f"{work}: differing boundaries")
            records.append(dict(repetition=repetition, workload=work, arm=arm, ns=int(ns),
                                rss_bytes=int(rss), breaks=int(breaks), trace=trace))
    summary = {}
    for work in workloads:
        subset = [r for r in records if r["workload"] == work and r["repetition"] > 0]
        summary[work] = {}
        for key, limit in (("ns", 1.10), ("rss_bytes", 1.25)):
            medians = {arm: median(r[key] for r in subset if r["arm"] == arm) for arm in paths}
            ratio = medians["coctra"] / medians["upstream"]
            summary[work][key] = dict(medians=medians, ratio=ratio, passed=ratio <= limit)
    return dict(summary=summary, records=records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("ucd", type=Path)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--layout", choices=("branches", "tables"), default="branches")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(run(args.binary.resolve(), args.ucd, args.upstream.resolve(), Path(temp), args.layout),
                         indent=2))
