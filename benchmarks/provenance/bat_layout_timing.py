"""Time three verified bat release builds on identical wrapped and unwrapped output."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
from time import perf_counter_ns


def run(binaries, work):
    methods = ("upstream", "derived", "retained")
    result = {}
    for name, line, style in (("short", b"short line\n", "numbers,grid"),
                              ("wrapped", b"abcdefghijklmnopqrstuvwxyz"*3+b"\n", "numbers,grid"),
                              ("plain", b"abcdefghijklmnopqrstuvwxyz"*3+b"\n", "plain")):
        source = work / "input.txt"
        source.write_bytes(line*30000)
        args = ["--no-config", "--language=txt", "--color=never", "--paging=never", "--decorations=always",
                "--style="+style, "--terminal-width=32", "--wrap=character", source]
        env = dict(PATH=os.defpath, HOME=str(work), TERM="xterm-256color", LC_ALL="C")
        def emit(method, output):
            subprocess.run([binaries/method,*args], env=env, cwd=work, stdout=output, stdin=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, check=True, timeout=30)
        hashes = set()
        samples = {m: [] for m in methods}
        for method in methods:
            dest = work / "rendered"
            with dest.open("wb") as stream:
                emit(method, stream)
            hashes.add(sha256(dest.read_bytes()).hexdigest())
        if len(hashes) != 1:
            raise ValueError("timed methods rendered different bytes")
        # Each method has each position twice. Include CLI and file I/O.
        for j in range(6):
            order = list(methods[j%3:] + methods[:j%3])
            if j >= 3:
                order.reverse()
            for method in order:
                start = perf_counter_ns()
                emit(method, subprocess.DEVNULL)
                samples[method].append(perf_counter_ns()-start)
        result[name] = dict(lines=30000, output_sha256=hashes.pop(), samples_ns=samples,
                            paired_median_ratio={k: round(median(a/b for a,b in zip(v,samples["upstream"])),3)
                                                 for k,v in samples.items()})
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("binaries", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.binaries.resolve(), Path(tmp)), indent=2, sort_keys=True))
