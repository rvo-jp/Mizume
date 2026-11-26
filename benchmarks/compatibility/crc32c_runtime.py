"""Compare CRC32C native throughput for lookup and upstream implementations."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption as crc, crc32c_mizume as mizume
from benchmarks.compatibility.crc32c_table_proof import bitwise_remainder, trial
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS
from benchmarks.native.upstream_abi import output


SIZES = {0:1000000, 32:500000, 4096:32768, 1024*1024:128}

PROBE = r"""
#include <crc32c/crc32c.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <time.h>

static uint64_t time_ns(void) {
    struct timespec value;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &value)) exit(2);
    return (uint64_t)value.tv_sec * UINT64_C(1000000000) + (uint64_t)value.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    const size_t size = strtoull(argv[1], NULL, 10);
    const size_t repeats = strtoull(argv[2], NULL, 10);
    if (size > 1048576 || repeats == 0) return 2;
    unsigned char *data = malloc(size ? size : 1);
    if (!data) return 2;
    for (size_t i = 0; i < size; ++i) data[i] = (i * 131 + i/251) & 255;
    uint32_t crc = UINT32_C(0x98765432);
    uint64_t start = time_ns();
    for (size_t i = 0; i < repeats; ++i) crc = crc32c_extend(crc, data, size);
    uint64_t elapsed = time_ns() - start;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) return 2;
    printf("%" PRIu64 " %" PRIu32 " %ld\n", elapsed, crc, usage.ru_maxrss);
    free(data);
    return 0;
}
"""

CPP = """
#include <crc32c/crc32c.h>
static const uint32_t table[256] = {VALUES};

extern "C" uint32_t crc32c_extend(uint32_t seed, const uint8_t *data, size_t count) {
UPDATE_LOOP
}

extern "C" uint32_t crc32c_value(const uint8_t *data, size_t count) {
    return crc32c_extend(0, data, count);
}
"""

RUST = """
static TABLE: [u32; 256] = [VALUES];

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_extend(seed: u32, data: *const u8, count: usize) -> u32 {
    let input = if count == 0 { &[] } else { unsafe { std::slice::from_raw_parts(data, count) } };
UPDATE_LOOP
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_value(data: *const u8, count: usize) -> u32 {
    unsafe { crc32c_extend(0, data, count) }
}
"""


CPP_LOOP = """    uint32_t state = ~seed;
    for (size_t i = 0; i < count; ++i) {
        state = table[(state ^ data[i]) & 255u] ^ (state >> 8);
    }
    return ~state;"""

RUST_LOOP = """    let mut state = !seed;
    for &byte in input {
        state = TABLE[((state ^ u32::from(byte)) & 255) as usize] ^ (state >> 8);
    }
    !state"""

CPP_COMPLEMENTED = """    for (size_t i = 0; i < count; ++i) {
        const uint32_t mixed = ~seed ^ data[i];
        seed = ~(table[mixed & 255u] ^ (mixed >> 8));
    }
    return seed;"""

RUST_COMPLEMENTED = """    let mut crc = seed;
    for &byte in input {
        let mixed = !crc ^ u32::from(byte);
        crc = !(TABLE[(mixed & 255) as usize] ^ (mixed >> 8));
    }
    crc"""


def source_libraries(checkout, root, match_state):
    result = {}
    values = ",".join(str(bitwise_remainder(i)) for i in range(256))
    install = ("-Wl,-soname," if crc.LINUX else "-Wl,-install_name,@rpath/") + crc.LIB
    cpp = ["clang++", "-std=c++17", "-O2", *SHARED_COMPILER_OPTIONS,
           "-I", checkout / "include", install]
    rust = ["rustc", "--edition=2024", "--crate-type", "cdylib", "-C", "opt-level=2", "-C", "link-arg=" + install]
    programs = [
        ("cpp_table", ".cpp", CPP.replace("UPDATE_LOOP", CPP_LOOP), cpp),
        ("rust_table", ".rs", RUST.replace("UPDATE_LOOP", RUST_LOOP), rust),
    ]
    if match_state:
        cpp_high = CPP_COMPLEMENTED.replace("(mixed >> 8)", "(~seed >> 8)")
        rust_high = RUST_COMPLEMENTED.replace("(mixed >> 8)", "(!crc >> 8)")
        programs += [
            ("cpp_complemented", ".cpp", CPP.replace("UPDATE_LOOP", CPP_COMPLEMENTED), cpp),
            ("rust_complemented", ".rs", RUST.replace("UPDATE_LOOP", RUST_COMPLEMENTED), rust),
            ("cpp_explicit_high", ".cpp", CPP.replace("UPDATE_LOOP", cpp_high), cpp),
            ("rust_explicit_high", ".rs", RUST.replace("UPDATE_LOOP", rust_high), rust),
        ]
    for name, suffix, source, compiler in programs:
        directory = root / name
        directory.mkdir()
        program = directory / ("table" + suffix)
        program.write_text(source.replace("VALUES",values))
        library = directory / crc.LIB
        output(*compiler,program,"-o",library)
        result[name] = library
    return result


def forwarded_library(checkout, root, binary):
    graph = root / "forwarded.spg.json"
    archive = mizume.renamed_archive(checkout, root / "provider")
    digest = crc.sha(archive)
    assets = root / "archives"
    assets.mkdir()
    (assets / f"{digest}.a").write_bytes(archive)
    edits = GraphEdits()
    mizume.adopt(edits, digest, from_header=False)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
        library, _ = mizume.publish(binary, graph, "forwarded", 0, edits.requests[1:])
    return library


def time_one(probe, library, size, count):
    run = crc.invoke(probe, library, b"", args=[str(size),str(count)])
    if run.returncode:
        raise ValueError((library, size, run.returncode))
    elapsed, result, rss = map(int,run.stdout.split())
    if elapsed < 1 or rss < 1:
        raise ValueError("invalid measurement")
    return dict(nanoseconds=elapsed, crc=result, max_rss_bytes=rss * (1024 if crc.LINUX else 1))


def measure(probe, libraries, repetitions):
    random = Random(0)
    data = []
    for size, count in SIZES.items():
        expected = time_one(probe,libraries["upstream"],size,count)["crc"]
        names = list(libraries)
        samples = []
        for iteration in range(repetitions+1):
            random.shuffle(names)
            observed = {}
            for name in names:
                observation = time_one(probe,libraries[name],size,count)
                if observation["crc"] != expected:
                    raise ValueError((name,size,"the timed loop computed a different CRC",observation))
                observed[name] = observation
            if iteration:
                samples.append(dict(order=names.copy(), observed=observed))
        medians = {
            name:{field:median(row["observed"][name][field] for row in samples)
                  for field in ("nanoseconds","max_rss_bytes")}
            for name in libraries
        }
        data.append(dict(bytes=size,count=count,crc=expected,medians=medians,samples=samples))
    return data


def exercise(checkout, root, binary, repetitions, match_state=False):
    build = root / "original"
    crc.build_upstream(checkout,build)
    reference = build / crc.LIB
    pure = root / "pure"
    pure.mkdir()
    proof = trial(binary,checkout,reference,pure/"crc32c.spg.json",True)
    libraries = {"upstream":reference, "mz_forwarded":forwarded_library(checkout,root,binary),
                 "mz_pure_table":pure/crc.LIB, **source_libraries(checkout,root,match_state)}
    cases = list(crc.corpus())
    client = crc.compile_client(checkout,reference,root/"client")
    checks = {name:crc.observe(client,library,cases) for name,library in libraries.items()}
    if any(any(row["mismatches"].values()) for row in checks.values()):
        raise ValueError(("a candidate disagreed with the independent CRC corpus",checks))
    code = root / "time.c"
    code.write_text(PROBE)
    probe = root / "runtime"
    feature = "-D_DEFAULT_SOURCE" if crc.LINUX else "-D_DARWIN_C_SOURCE"
    output("clang","-std=c17",feature,"-O2","-I",checkout/"include",code,reference,
           crc.RELATIVE_RPATH,"-o",probe)
    return dict(upstream=crc.UPSTREAM, platform=output("uname","-sm"),
                clang=output("clang","--version").splitlines()[0], rustc=output("rustc","--version"),
                proof=proof, correctness=checks, timings=measure(probe,libraries,repetitions))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout",type=Path,required=True)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--repetitions",type=int,default=9)
    parser.add_argument("--match-state", action="store_true",
                        help="also control for state representation and extraction of the high bits")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("choose a positive number of repetitions")
    with TemporaryDirectory(prefix="mizume-crc32c-runtime-") as temporary:
        data = exercise(args.checkout.resolve(),Path(temporary).resolve(),args.binary.resolve(),args.repetitions,args.match_state)
    print(json.dumps(data,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
