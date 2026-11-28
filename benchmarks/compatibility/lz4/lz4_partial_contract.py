"""Compare the LZ4 partial-decompression size contract across five public releases."""
from argparse import ArgumentParser
from collections import Counter
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import re
import subprocess
from tempfile import TemporaryDirectory

VERSIONS = ("v1.9.1", "v1.9.2", "v1.9.3", "v1.9.4", "v1.10.0")
ENCODERS = (VERSIONS[0], VERSIONS[-1])
LENGTHS = (0, 1, 2, 4, 8, 12, 16, 24, 32, 64, 128, 255, 1024, 4096)
PADDING = (0, 1, 2, 5, 16, 64)
GUARD = b"\xa5" * 16
CPP_CONTROL = '''
#include "lz4.h"
extern "C" int partial_compat(const char* input, char* output, int bytes, int requested, int capacity) {
    if (requested == 0) return 0;
    return LZ4_decompress_safe_partial(input, output, bytes, requested, capacity);
}
'''
RUST_CONTROL = '''
use std::ffi::{c_char, c_int};
unsafe extern "C" {
    fn LZ4_decompress_safe_partial(input: *const c_char, output: *mut c_char,
                                   bytes: c_int, requested: c_int, capacity: c_int) -> c_int;
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn partial_compat(input: *const c_char, output: *mut c_char,
                                         bytes: c_int, requested: c_int, capacity: c_int) -> c_int {
    if requested == 0 { return 0; }
    unsafe { LZ4_decompress_safe_partial(input, output, bytes, requested, capacity) }
}
'''
TRACE_DRIVER = '''
#include <stdio.h>
#include "lz4.h"
int main(int argc, char **argv) {
    (void) argv;
    char compressed[32] = {0};
    char output[1] = {0};
    if (argc < 1 || argc > 2) return 2;
    int n = LZ4_compress_default("zz", compressed, 2, sizeof compressed);
    if (n < 1 || n >= (int) (sizeof compressed)) return 3;
    int partial = LZ4_decompress_safe_partial(compressed, output, n + argc - 1, 1, sizeof output);
    printf("%d\\n", partial);
    return partial == 1 && output[0] != 'z';
}
'''


def compile_releases(sources, output):
    libraries = {}
    digests = {}
    for version in VERSIONS:
        base = sources/version
        files = [base / name for name in ("lz4.c", "lz4.h")]
        digests[version] = {file.name: sha256(file.read_bytes()).hexdigest() for file in files}
        library = output/f"{version}.dylib"
        subprocess.run(["clang", "-O2", "-dynamiclib", files[0], "-o", library],
                       capture_output=True, check=True, timeout=30)
        api = ctypes.CDLL(str(library))
        api.LZ4_versionNumber.argtypes = ()
        api.LZ4_versionNumber.restype = ctypes.c_int
        major,minor,patch = map(int,version.removeprefix("v").split("."))
        if api.LZ4_versionNumber()!=major*10000+minor*100+patch:
            raise ValueError(f"the library does not match the requested {version}")
        api.LZ4_compressBound.argtypes = (ctypes.c_int,)
        api.LZ4_compressBound.restype = ctypes.c_int
        api.LZ4_compress_default.argtypes = (ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int)
        api.LZ4_compress_default.restype = ctypes.c_int
        api.LZ4_decompress_safe.argtypes = (ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int)
        api.LZ4_decompress_safe.restype = ctypes.c_int
        api.LZ4_decompress_safe_partial.argtypes = (
            ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_int,
        )
        api.LZ4_decompress_safe_partial.restype = ctypes.c_int
        libraries[version] = api
    return libraries,digests


def plaintexts():
    rng = Random(3501)
    for length in LENGTHS:
        yield "repeat", b"z"*length
        if length>1:
            yield "cycle", bytes(i%11 for i in range(length))
            yield "random", rng.randbytes(length)


def build_controls(sources, output):
    legacy = output/f"{VERSIONS[0]}.dylib"
    (output/"liblz4_legacy.dylib").symlink_to(legacy)
    cpp, rust = output/"compat.cpp", output/"compat.rs"
    cpp.write_text(CPP_CONTROL)
    rust.write_text(RUST_CONTROL)
    images = {arm:output/f"compat-{arm}.dylib" for arm in ("cpp","rust")}
    subprocess.run(["clang++","-O2","-std=c++17","-dynamiclib","-I",sources/VERSIONS[0],
                    cpp,legacy,"-o",images["cpp"]],check=True,capture_output=True,timeout=30)
    subprocess.run(["rustc","--edition=2024","-O","--crate-type=cdylib",rust,"-L",f"native={output}",
                    "-l","dylib=lz4_legacy","-o",images["rust"]],check=True,capture_output=True,timeout=30)
    results = {}
    for arm,image in images.items():
        library = ctypes.CDLL(str(image))
        function = library.partial_compat
        function.argtypes = (ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_int)
        function.restype = ctypes.c_int
        results[arm] = function
    return results


def encode(api, data):
    output = ctypes.create_string_buffer(api.LZ4_compressBound(len(data)))
    written = api.LZ4_compress_default(data,output,len(data),len(output))
    if not 0<written<=len(output):
        raise ValueError("failed to construct a valid block")
    return output.raw[:written]


def run_prefix(function, source, target):
    destination = ctypes.create_string_buffer(target+len(GUARD))
    ctypes.memset(destination,0xa5,len(destination))
    observed = function(source,destination,len(source),target,target)
    intact = destination.raw[target:]==GUARD
    prefix = destination.raw[:observed] if 0<=observed<=target else None
    return observed,prefix,intact


def check_complete_blocks(libraries, block, original):
    for version,api in libraries.items():
        destination = ctypes.create_string_buffer(len(original)+len(GUARD))
        ctypes.memset(destination,0xa5,len(destination))
        n = api.LZ4_decompress_safe(block,destination,len(block),len(original))
        if n!=len(original) or destination.raw[:n]!=original or destination.raw[n:]!=GUARD:
            raise ValueError(f"the {version} decoder failed to reproduce a complete input block")


def trace_reported_regression(sources, output):
    source = sources/"v1.9.2/lz4.c"
    candidates = [number for number,line in enumerate(source.read_text().splitlines(),1)
                  if all(needle in line for needle in ("ip+length != iend","LASTLITERALS","_output_error"))]
    line, = candidates
    driver = output/"trace.c"
    driver.write_text(TRACE_DRIVER)
    executable = output/"trace"
    subprocess.run(["clang","-O2","-fprofile-instr-generate","-fcoverage-mapping","-I",source.parent,
                    driver,source,"-o",executable],check=True,capture_output=True,timeout=30)
    rows = {}
    for kind,tail in (("exact",[]),("bounded",["tail"])):
        raw = output/f"{kind}.profraw"
        indexed = output/f"{kind}.profdata"
        status = int(subprocess.check_output([executable,*tail],text=True,timeout=10,
                                            env=dict(os.environ,LLVM_PROFILE_FILE=str(raw))))
        subprocess.run(["xcrun","llvm-profdata","merge","-sparse",raw,"-o",indexed],
                       check=True,capture_output=True,timeout=15)
        show = subprocess.check_output(["xcrun","llvm-cov","show",executable,f"-instr-profile={indexed}",
                                        "-show-branches=count",source],text=True,timeout=15)
        matched = re.findall(rf"Branch \({line}:\d+\):\s*\[True: (\d+), False: (\d+)\]",show)
        if len(matched)!=2:
            raise ValueError(f"expected two conditional operands at {line}")
        rows[kind] = dict(result=status,branch_counts=[list(map(int, pair)) for pair in matched])
    if rows["exact"]["result"]!=1 or rows["bounded"]["result"]>=0:
        raise ValueError(rows)
    if rows["exact"]["branch_counts"][-1]!=[0,1] or rows["bounded"]["branch_counts"][-1]!=[1,0]:
        raise ValueError(rows)
    return dict(release="v1.9.2",file="lib/lz4.c",line=line,counts=["true","false"],cases=rows)


def experiments(libraries, controls):
    counts = {version:Counter() for version in VERSIONS}
    families = Counter()
    transitions = Counter()
    witness_by_transition = {}
    fallbacks = Counter()
    control_passes = {arm:Counter() for arm in controls}
    old_failed_targets = Counter()
    full_decodes = 0
    extra = {version:encode(libraries[version],b"different payload"*7) for version in ENCODERS}
    for shape,data in plaintexts():
        sizes = sorted({0,min(1,len(data)),len(data)//2,max(0,len(data)-4),max(0,len(data)-1),len(data)})
        for encoder in ENCODERS:
            block = encode(libraries[encoder],data)
            check_complete_blocks(libraries,block,data)
            full_decodes += len(libraries)
            for limit in PADDING:
                variances = ("exact",) if limit==0 else ("zero_tail","second_block")
                for variance in variances:
                    if variance=="second_block":
                        suffix = extra[encoder]
                        padding = (suffix*((limit+len(suffix)-1)//len(suffix)))[:limit]
                    else:
                        padding = bytes(limit)
                    for target in sizes:
                        family = "exact" if not limit else "bounded_full" if target==len(data) else "bounded_prefix"
                        families[family] += 1
                        source = block+padding
                        results = {version:run_prefix(api.LZ4_decompress_safe_partial,source,target)
                                   for version,api in libraries.items()}
                        correct = {version: n==target and prefix==data[:target] and intact
                                   for version,(n,prefix,intact) in results.items()}
                        for version,passed in correct.items():
                            if passed:
                                counts[version][family] += 1
                            if not results[version][2]:
                                raise ValueError(("native output outside the test capacity",version,shape,len(data),limit,target))
                        picked = VERSIONS[1] if results[VERSIONS[1]][0]==target else VERSIONS[0]
                        fallbacks[family] += correct[picked]
                        if not correct[VERSIONS[0]]:
                            old_failed_targets["zero" if target==0 else "positive"] += 1
                        for arm,function in controls.items():
                            n, prefix, intact = run_prefix(function,source,target)
                            control_passes[arm][family] += n==target and prefix==data[:target] and intact
                        for earlier,later in zip(VERSIONS,VERSIONS[1:]):
                            if correct[earlier]==correct[later]:
                                continue
                            direction = "gain" if correct[later] else "loss"
                            key = f"{earlier}::{later}::{direction}::{family}"
                            transitions[key] += 1
                            witness_by_transition.setdefault(key,dict(
                                encoder=encoder,shape=shape,plaintext_bytes=len(data),compressed_bytes=len(block),
                                target=target,surplus=limit,tail=variance,
                                results={version:dict(result=record[0],passes=correct[version])
                                         for version,record in results.items()},
                            ))
    if any(counts[VERSIONS[-1]][family]!=total for family,total in families.items()):
        raise ValueError(("the latest control disagrees with the documented prefix contract",families,counts))
    if any(control!=families for control in control_passes.values()):
        raise ValueError(("the proposed native controls fail the corpus",control_passes))
    return dict(cases=dict(families),complete_block_checks=full_decodes,
                passed={version: dict(counts[version]) for version in VERSIONS},
                transitions=dict(transitions),witnesses=witness_by_transition,
                v191_failed_targets=dict(old_failed_targets),
                normalized_zero_controls={arm:dict(counts) for arm,counts in control_passes.items()},
                v192_then_v191_when_return_is_short_or_error=dict(fallbacks))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sources",type=Path,help="Version directories containing upstream lz4.c and lz4.h")
    args = parser.parse_args()
    with TemporaryDirectory() as output:
        sources = args.sources.resolve()
        libraries,digests = compile_releases(sources,Path(output))
        controls = build_controls(sources,Path(output))
        record = dict(source_sha256=digests,**experiments(libraries,controls),
                      source_trace=trace_reported_regression(sources,Path(output)))
    print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
