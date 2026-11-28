"""Build an unchanged upstream C consumer and calibrate CRC32C adoption grades."""
import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from benchmarks.native.upstream_abi import output


UPSTREAM = "02e65f4fd3065d27b2e29324800ca6d04df16126"
LINUX = sys.platform == "linux"
LIB = "libcrc32c.so.1" if LINUX else "libcrc32c.1.dylib"
RELATIVE_RPATH = "-Wl,-rpath,$ORIGIN" if LINUX else "-Wl,-rpath,@loader_path"
CLIENT = Path(__file__).with_name("crc32c_client.c")
LENGTHS = (0,1,7,8,15,16,31,32,63,64,255,256,4096,65536)
SEEDS = (0,1,0x80000000,0xffffffff)
FIELDS = ("value","extend","split")
RECORD_FIELDS = ("wire","archive")


def sha(data):
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=512)
def checksum(seed, data):
    crc = seed ^ 0xffffffff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    return crc ^ 0xffffffff


def corpus():
    # RFC 3720, appendix B.4 sends the checksum least significant byte first.
    for data, wire in ((bytes(32),"aa36918a"), (b"\xff"*32,"43aba862"),
                       (bytes(range(32)),"4e79dd46"), (bytes(reversed(range(32))),"5cdb3f11")):
        if checksum(0,data).to_bytes(4,"little").hex()!=wire:
            raise ValueError("independent calculation disagrees with an RFC vector")
        yield 0,data,16,4
    for n in LENGTHS:
        for offset in range(5):
            data = bytes((i*131 + i//251 + offset*7) % 256 for i in range(n))
            for j, seed in enumerate(SEEDS):
                yield seed,data,(0,n//2,n,max(0,n-1))[j],offset


def build_upstream(checkout, build, *, shared=True, cxx_flags=(), architecture=None):
    if output("git","rev-parse","HEAD",cwd=checkout)!=UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected an unmodified CRC32C 1.1.2 checkout")
    cmake_major = int(output("cmake","--version").split()[2].split(".")[0])
    compatibility = ["-DCMAKE_POLICY_VERSION_MINIMUM=3.5"] if cmake_major>=4 else []
    flags = ["-DCMAKE_CXX_FLAGS=" + " ".join(cxx_flags)] if cxx_flags else []
    if architecture:
        flags.append(f"-DCMAKE_OSX_ARCHITECTURES={architecture}")
    if LINUX and not shared:
        flags.append("-DCMAKE_POSITION_INDEPENDENT_CODE=ON")
    output("cmake","-S",checkout,"-B",build,"-DCMAKE_BUILD_TYPE=Release",
           "-DBUILD_SHARED_LIBS=" + ("ON" if shared else "OFF"),
           *compatibility,*flags,"-DCRC32C_BUILD_TESTS=OFF","-DCRC32C_BUILD_BENCHMARKS=OFF",
           "-DCRC32C_USE_GLOG=OFF","-DCRC32C_INSTALL=OFF")
    output("cmake","--build",build,"--target","crc32c","--config","Release")


def upstream(checkout, root):
    build = root/"build"
    build_upstream(checkout, build)
    library = build/LIB
    probe = compile_client(checkout, library, build/"consumer")
    return probe,library


def compile_client(checkout, library, probe, *, record_api=False, architecture=None):
    flags = ["-DRECORD_API"] if record_api else []
    if LINUX:
        flags.append("-D_DEFAULT_SOURCE")
    if architecture:
        flags.extend(["-arch", architecture])
    output("clang","-std=c17","-Wall","-Wextra","-Werror","-O2","-I",checkout/"include",*flags,CLIENT,library,
           RELATIVE_RPATH,"-o",probe)
    if LINUX:
        dynamic = output("readelf", "-d", probe)
        relocatable = f"Shared library: [{LIB}]" in dynamic and "[$ORIGIN]" in dynamic
    else:
        relocatable = "@rpath/"+LIB+" " in output("otool","-L",probe)
    if not relocatable:
        raise ValueError("upstream consumer is not relocatable")
    return probe


def invoke(probe, library, data, *, args=()):
    prefix = "LD_" if LINUX else "DYLD_"
    environment = {key: value for key, value in os.environ.items() if not key.startswith(prefix)}
    environment[prefix+"LIBRARY_PATH"] = str(library.parent)
    if LINUX:
        environment["LD_DEBUG"] = "files"
    else:
        environment["DYLD_PRINT_LIBRARIES"] = "1"
    proc = subprocess.run([probe, *args], input=data, capture_output=True, timeout=30, env=environment)
    lines = proc.stderr.decode().splitlines()
    if LINUX:
        paths = [Path(line.split("calling init:", 1)[1].strip())
                 for line in lines if "calling init:" in line]
    else:
        paths = [Path(line.split("> ",1)[-1]) for line in lines]
    paths = [path for path in paths if path.name.startswith("libcrc32c.")]
    if not any(p.is_file() and p.samefile(library) for p in paths):
        raise ValueError("consumer loaded a different library")
    return proc


def observe(probe, library, records, stage="adoption"):
    data = b"".join(struct.pack("<IIII",seed,len(buf),split,offset)+buf for seed,buf,split,offset in records)
    proc = invoke(probe,library,data)
    if proc.returncode:
        raise ValueError(f"consumer exited with {proc.returncode}")
    failures = Counter()
    fields = FIELDS if stage=="adoption" else RECORD_FIELDS
    words = struct.Struct("<" + "I"*len(fields))
    for (seed,buf,split,_),values in zip(records,words.iter_unpack(proc.stdout),strict=True):
        extended = checksum(seed,buf)
        if stage=="adoption":
            wanted = (checksum(0,buf),extended,extended)
        elif stage=="addition":
            wanted = (extended,extended)
        elif stage=="exception":
            wanted = (extended,checksum(seed,buf[split:]))
        else:
            raise ValueError("unknown CRC32C stage")
        for field,actual,expected in zip(fields,values,wanted,strict=True):
            if actual!=expected:
                failures[field] += 1
    return {"records":len(records),"input_sha256":sha(data),"output_sha256":sha(proc.stdout),
            "mismatches":{field:failures[field] for field in fields},
            "library_sha256":sha(library.read_bytes()),"client_sha256":sha(probe.read_bytes())}


def build_control(checkout, dest, mode, *, record_api=False):
    flags = ["-D"+name+"="+str(int(mode==name.lower())) for name in ("IGNORE_SEED","DROP_TAIL","FLIP_HIGH")]
    if record_api:
        flags += ["-DRECORD_API", "-DARCHIVE_SKIPS_HEADER="+str(int(mode!="addition")),
                  "-DWIRE_SKIPS_HEADER="+str(int(mode=="both_skip")), "-DARCHIVE_ZERO_SEED="+str(int(mode=="zero_seed"))]
    lib = dest/LIB
    library_flags = ["-shared", "-fPIC", "-Wl,-soname,"+LIB] if LINUX else [
        "-dynamiclib", "-Wl,-install_name,@rpath/"+LIB]
    output("clang","-std=c17","-O2",*library_flags,"-I",checkout/"include",*flags,
           CLIENT.with_name("crc32c_control.c"),"-o",lib)
    return lib


def calibrate(checkout):
    records = list(corpus())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        probe,original = upstream(checkout,root)
        upstream_result = observe(probe,original,records)
        if any(upstream_result["mismatches"].values()):
            raise ValueError("upstream disagrees with independent values")
        yield {"upstream":UPSTREAM,"platform":output("uname","-sm"),"compiler":output("clang","--version").splitlines()[0],
               "driver_sha256":sha(CLIENT.read_bytes()),"header_sha256":sha((checkout/"include/crc32c/crc32c.h").read_bytes()),
               "upstream_observations":upstream_result}
        for mode,broken in (("reference",()), ("ignore_seed",("extend","split")),
                            ("drop_tail",FIELDS), ("flip_high",("value",))):
            dest = root/mode
            dest.mkdir()
            lib = build_control(checkout,dest,mode)
            client = Path(shutil.copy2(probe,dest/"consumer"))
            result = observe(client,lib,records)
            if (result["client_sha256"]!=upstream_result["client_sha256"] or
                    {k for k,v in result["mismatches"].items() if v}!=set(broken)
                    or (mode=="reference")!=(result["output_sha256"]==upstream_result["output_sha256"])):
                raise ValueError("unexpected outcome for "+mode)
            yield {"mode":mode,**result}


def downstream(checkout, candidate=None, stage="adoption"):
    records = list(corpus())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        old_client,original = upstream(checkout,root)
        if candidate is not None:
            official = root/"upstream-test"
            test_source = checkout/"src/crc32c_capi_unittest.c"
            output("clang","-std=c17","-O2","-I",checkout/"include",test_source,original,
                   RELATIVE_RPATH,"-o",official)
            # The original target was linked at build time. Use the submitted package when executing it.
            official_run = invoke(official,candidate,b"")
            checks = {"stage":stage, "upstream_test":{"status":official_run.returncode,
                      "source_sha256":sha(test_source.read_bytes()),"client_sha256":sha(official.read_bytes())},
                      "existing":observe(old_client,candidate,records)}
            if stage=="adoption":
                yield checks
                return
        addition = root/"addition"
        addition.mkdir()
        initial = build_control(checkout,addition,"addition",record_api=True)
        new_client = compile_client(checkout,initial,addition/"record-consumer",record_api=True)
        if candidate is not None:
            yield {**checks,"records":observe(new_client,candidate,records,stage)}
            return
        yield {"upstream":UPSTREAM, "record_header_sha256":sha(CLIENT.with_name("crc32c_records.h").read_bytes()),
               "record_client_sha256":sha(new_client.read_bytes()), "existing_client_sha256":sha(old_client.read_bytes()),
               "upstream_library_sha256":sha(original.read_bytes())}
        for mode in ("addition","exception","both_skip","zero_seed"):
            if mode=="addition":
                lib = initial
            else:
                directory = root/mode
                directory.mkdir()
                lib = build_control(checkout,directory,mode,record_api=True)
            existing = observe(old_client,lib,records)
            if any(existing["mismatches"].values()):
                raise ValueError("fixture changed an original public API")
            for demand in (("addition","exception") if mode=="addition" else ("exception",)):
                new = observe(new_client,lib,records,demand)
                broken = set()
                if mode=="addition" and demand=="exception" or mode=="zero_seed":
                    broken = {"archive"}
                elif mode=="both_skip":
                    broken = {"wire"}
                if {k for k,v in new["mismatches"].items() if v}!=broken:
                    raise ValueError(f"unexpected downstream rejection for {mode}/{demand}")
                yield {"implementation":mode,"stage":demand,"existing":existing,"records":new}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout",required=True,type=Path)
    parser.add_argument("--records",action="store_true",help="calibrate the downstream record consumers")
    parser.add_argument("--library",type=Path,help="grade a submitted library in its original bundle directory")
    parser.add_argument("--stage",choices=("adoption","addition","exception"),default="adoption")
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    if args.library:
        library = args.library.absolute()
        if library.name!=LIB or not library.is_file() or args.records:
            parser.error(f"supply {LIB} in the candidate bundle without --records")
        row, = downstream(checkout,library,args.stage)
        print(json.dumps(row))
        raise SystemExit(int(row["upstream_test"]["status"]!=0 or any(count for group in ("existing","records") if group in row
                                 for count in row[group]["mismatches"].values())))
    if args.stage!="adoption":
        parser.error("--stage requires --library")
    for row in (downstream(checkout) if args.records else calibrate(checkout)):
        print(json.dumps(row),flush=True)
