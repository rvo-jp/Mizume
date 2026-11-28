"""Measure native check deadlines while real Zstandard translation units are built."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import random
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch

from benchmarks.support import GraphEdits, ROOT
from benchmarks.native.native_deadline_trials import POLICIES, observe
from benchmarks.compatibility.qoi.qoi_record_proof import checked
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.compatibility.zstd_resources import RELEASES, build

WORKLOAD = r"""
#include "zstd.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>

int32_t check_roundtrip(int32_t iterations) {
    const size_t bytes = 8u * 1024 * 1024;
    const size_t capacity = ZSTD_compressBound(bytes);
    unsigned char *input = malloc(bytes), *packed = malloc(capacity), *output = malloc(bytes);
    if (!input || !packed || !output) return 70;
    uint32_t state = 0x9e3779b9;
    for (size_t i = 0; i < bytes; ++i) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        input[i] = (unsigned char)state;
    }
    int result = 41;
    for (int i = 0; i < iterations; ++i) {
        const size_t size = ZSTD_compress(packed,capacity,input,bytes,3);
        if (ZSTD_isError(size) || ZSTD_decompress(output,bytes,packed,size) != bytes
            || memcmp(input,output,bytes) != 0) {
            result = 71;
            break;
        }
    }
    free(input);
    free(packed);
    free(output);
    return result;
}

#ifdef DEADLINE_TRIAL
int main(int argc, char **argv) {
    if (argc != 3) return 64;
    if (strcmp(argv[2],"cpu") == 0) {
        struct rlimit limit;
        if (getrlimit(RLIMIT_CPU,&limit) != 0 || limit.rlim_max < 2) return 70;
        limit.rlim_cur = 2;
        if (setrlimit(RLIMIT_CPU,&limit) != 0) return 70;
    }
    return check_roundtrip(atoi(argv[1]));
}
#endif
"""

SOURCES = (
    "compress/zstd_compress.c",
    "compress/zstd_lazy.c",
    "compress/zstd_double_fast.c",
    "decompress/zstd_decompress.c",
    "decompress/zstd_decompress_block.c",
    "common/entropy_common.c",
    "common/fse_decompress.c",
    "common/xxhash.c",
)


@contextmanager
def pressure(jobs, source, directory):
    if not jobs:
        yield []
        return
    stop = Event()
    ready = Barrier(jobs+1)
    counts = [0]*jobs

    def compile_units(index):
        ready.wait()
        while not stop.is_set():
            item = SOURCES[(index + counts[index]) % len(SOURCES)]
            command(["clang","-O2","-c",source/"lib"/item,"-o",directory/f"load-{index}.o"],directory)
            counts[index] += 1

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        builders = [pool.submit(compile_units,index) for index in range(jobs)]
        ready.wait()
        try:
            yield counts
        finally:
            stop.set()
            for worker in builders:
                worker.result()


def prepare(root, repository, binary, counts):
    assets = root/"archives"
    assets.mkdir()
    version = "v1.5.7"
    source, _, archive, _ = build(repository,version,RELEASES[version],root/"zstd",assets)
    c_file = root/"roundtrip.c"
    c_file.write_text(WORKLOAD)
    executable = root/"roundtrip"
    clang = ["clang","-std=c17","-O2","-I",source/"lib"]
    command([*clang,"-DDEADLINE_TRIAL",c_file,archive,"-o",executable],root)
    worker = root/"roundtrip.o"
    command([*clang,"-c",c_file,"-o",worker],root)
    combined = root/"roundtrip.a"
    command(["libtool","-static","-D","-o",combined,worker,archive],root)
    digest = sha256(combined.read_bytes()).hexdigest()
    combined.rename(assets/f"{digest}.a")

    graph = root/"zstd-probe.spg.json"
    e = GraphEdits()
    native = e.node("c_import",symbol="check_roundtrip",
                    signature=dict(params=["i32"],returns="i32"),archive=digest)
    iteration, = e.parameters(["iterations"])
    expression = e.node("unsafe_c_call",**{"import":native,"args":[e.read(iteration)]})
    checker = e.function("zstd_probe",[iteration],expression)
    e.node("module",name="ci",functions=[checker],exports=[checker])
    for count in counts:
        e.node("requirement",statement="Complete round-trip and compare all bytes",
               targets=[checker],inputs=[count],expected_result=41,retained=True)
    e.commit(binary,graph)
    return source,executable,graph,assets


def measure(binary, graph, executable, source, jobs, counts, repetitions, deadlines):
    rows = []
    scenarios = [(iteration,job_count) for iteration in range(repetitions) for job_count in (0,jobs)]
    random.Random(0).shuffle(scenarios)
    for repetition,job_count in scenarios:
        started = monotonic()
        with pressure(job_count,source,executable.parent) as completed:
            for count in counts:
                policies = list(POLICIES.items())
                random.Random(repetition+count).shuffle(policies)
                for name,(maximum,cpu_rule) in policies:
                    observed = observe(executable,str(count),maximum,cpu_rule)
                    rows.append(dict(repetition=repetition+1,workers=job_count,
                                     iterations=count,policy=name,**observed))
            budgets = deadlines.copy()
            random.Random(repetition).shuffle(budgets)
            for maximum in budgets:
                before = monotonic()
                with patch.dict(os.environ):
                    os.environ.pop("MIZUME_NATIVE_TIMEOUT_MS", None)
                    if maximum is not None:
                        os.environ["MIZUME_NATIVE_TIMEOUT_MS"] = str(maximum)
                    report = checked(binary,graph,"verify",{})
                checks = [dict(iterations=count,passed=result["passed"],execution=result["execution"])
                          for count,result in zip(counts,report["function_checks"],strict=True)]
                if any(row["execution"]["status"] not in ("exited","timed_out") for row in checks):
                    raise ValueError(checks)
                if any(row["execution"]["status"] == "exited" and not row["passed"] for row in checks):
                    raise ValueError(checks)
                rows.append(dict(repetition=repetition+1,workers=job_count,policy="mizume",checks=checks,
                                 native_timeout_ms=maximum or 2000,
                                 wall_seconds=round(monotonic()-before,6)))
        rows[-1]["concurrent_compilations"] = sum(completed)
        rows[-1]["block_seconds"] = round(monotonic()-started,6)
    return rows


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("zstd",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--jobs",type=int,default=os.cpu_count())
    parser.add_argument("--repetitions",type=int,default=3)
    parser.add_argument("--iterations",nargs="+",type=int,default=[125,800])
    parser.add_argument("--mizume-timeout-ms",nargs="+",type=int,default=[])
    args = parser.parse_args()
    counts = sorted(set(args.iterations))
    if min(counts) < 1 or args.jobs < 1 or args.repetitions < 1:
        parser.error("iteration counts, jobs, and repetitions must be positive")
    if any(not 0 < limit <= 0xffffffff for limit in args.mizume_timeout_ms):
        parser.error("Mizume timeout values must be positive 32-bit millisecond counts")
    deadlines = [None,*sorted(set(args.mizume_timeout_ms))]
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-native-ci-pressure-") as work:
        root = Path(work).resolve()
        source,executable,graph,assets = prepare(root,args.zstd.resolve(),binary,counts)
        with patch.dict(os.environ,{"MIZUME_NATIVE_ARCHIVES":str(assets)}):
            observations = measure(binary,graph,executable,source,args.jobs,counts,args.repetitions,deadlines)
        data = dict(platform=sys.platform,machine=platform.machine(),logical_cpus=os.cpu_count(),
                    zstandard=RELEASES["v1.5.7"],mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                    compiler=command(["clang","--version"],root).decode().splitlines()[0],rows=observations)
        print(json.dumps(data,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
