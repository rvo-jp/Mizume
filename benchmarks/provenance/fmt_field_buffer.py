"""Verify and time old fmt output reuse against its actual corrected width computation."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile

from fmt_range_history import RELEASE
from maintenance_issue_checks import task
from native_source import extract, patch

METHODS = ("direct", "counted", "buffered", "shifted")
WIDTHS = (0, 4, 19, 64, 512)


def run(root, work, timing):
    row = task(root, "fmt", 3272)
    project = work / "fmt"
    extract(root, row["base_commit"], project, "fmt")
    driver = Path(__file__).with_suffix(".cc")
    def compile_product(source, state):
        subprocess.run(["clang++", "-std=c++17", "-O2", "-DFMT_HEADER_ONLY", "-I", source / "include",
                        driver, "-o", work/state], check=True)

    for state in ("base", "upstream"):
        if state == "upstream":
            patch(project, row["patch"])
        compile_product(project, state)
    later = work / "fmt-release"
    extract(root, RELEASE, later, "fmt")
    compile_product(later, "release")
    def execute(method, argument, state=None):
        binary = work / (state or ("upstream" if method == 0 else "base"))
        return subprocess.check_output([binary, str(method), str(argument)])
    def lines(method, align, state=None):
        result = execute(method, align, state).splitlines()
        if len(result) != 3*5*4*14 or not all(line.startswith(b"|") for line in result):
            raise ValueError("missing native field output")
        return result

    report = dict(base_commit=row["base_commit"], follow_release=RELEASE, alignments={})
    for align in ("default", "right", "preserve"):
        original, fixed = lines(0, align, "base"), lines(0, align)
        expected = []
        stride = 4*14
        for start in range(0, len(original), len(WIDTHS)*stride):
            for w in WIDTHS:
                expected += [b"|"+v[1:].rjust(w) for v in original[start:start+stride]]
        failed_values = {}
        for idx, (want, got) in enumerate(zip(expected, fixed, strict=True)):
            if want != got:
                value = idx % 14
                failed_values[value] = failed_values.get(value, 0) + 1
        scores = {name: lines(i,align) for i,name in enumerate(METHODS)}
        carried = {name: lines(i,align,"release") for i,name in enumerate(METHODS)}
        report["alignments"][align] = dict(cases=len(fixed), base_vs_upstream=sum(a!=b for a,b in zip(original,fixed)),
            upstream_sha256=sha256(b"\n".join(fixed)).hexdigest(), upstream_vs_right_by_value=failed_values,
            matches_upstream={name: sum(a==b for a,b in zip(scores[name],fixed,strict=True)) for name in METHODS},
            matches_right_alignment={name: sum(a==b for a,b in zip(scores[name],expected,strict=True)) for name in METHODS},
            follow_release_matches={name: sum(a==b for a,b in zip(values,carried["direct"],strict=True)) for name,values in carried.items()},
            upstream_to_follow_changed=sum(a!=b for a,b in zip(fixed,carried["direct"],strict=True)))
    if timing:
        timings = {}
        # A four-way cyclic rotation with its reverse gives each method every
        # position twice. Each sample executes one process, timed in native code.
        for width in (4, 19, 64):
            samples = {name: [] for name in METHODS}
            checksums = set()
            for i in range(4):
                execute(i, width)
            for j in range(8):
                order = [(j+i)%4 for i in range(4)]
                if j >= 4:
                    order.reverse()
                for i in order:
                    ns, checksum = map(int, execute(i, width).split())
                    samples[METHODS[i]].append(ns)
                    checksums.add(checksum)
            if len(checksums) != 1:
                raise ValueError("timed outputs differ")
            ratios = {name: round(median(a/b for a,b in zip(times, samples["direct"])), 3)
                      for name,times in samples.items()}
            timings[str(width)] = dict(samples_ns=samples, paired_median_ratio=ratios)
        report["timing_800000_fields"] = timings
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--timing", action="store_true")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.root, Path(tmp), args.timing), indent=2, sort_keys=True))
