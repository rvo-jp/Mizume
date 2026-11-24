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
import tempfile

from upstream_abi import output


UPSTREAM = "02e65f4fd3065d27b2e29324800ca6d04df16126"
LIB = "libcrc32c.1.dylib"
CLIENT = Path(__file__).with_name("crc32c_client.c")
LENGTHS = (0,1,7,8,15,16,31,32,63,64,255,256,4096,65536)
SEEDS = (0,1,0x80000000,0xffffffff)
FIELDS = ("value","extend","split")
PACK = struct.Struct("<III")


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


def upstream(checkout, root):
    if output("git","rev-parse","HEAD",cwd=checkout)!=UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected an unmodified CRC32C 1.1.2 checkout")
    build = root/"build"
    cmake_major = int(output("cmake","--version").split()[2].split(".")[0])
    compatibility = ["-DCMAKE_POLICY_VERSION_MINIMUM=3.5"] if cmake_major>=4 else []
    output("cmake","-S",checkout,"-B",build,"-DCMAKE_BUILD_TYPE=Release","-DBUILD_SHARED_LIBS=ON",
           *compatibility,"-DCRC32C_BUILD_TESTS=OFF","-DCRC32C_BUILD_BENCHMARKS=OFF",
           "-DCRC32C_USE_GLOG=OFF","-DCRC32C_INSTALL=OFF")
    output("cmake","--build",build,"--target","crc32c","--config","Release")
    library = build/LIB
    probe = build/"consumer"
    output("clang","-std=c17","-Wall","-Wextra","-Werror","-O2","-I",checkout/"include",CLIENT,library,
           "-Wl,-rpath,@loader_path","-o",probe)
    if "@rpath/"+LIB+" " not in output("otool","-L",probe):
        raise ValueError("upstream consumer is not relocatable")
    return probe,library


def observe(probe, library, records):
    data = b"".join(struct.pack("<IIII",seed,len(buf),split,offset)+buf for seed,buf,split,offset in records)
    proc = subprocess.run([probe],input=data,capture_output=True,timeout=30,
                          env={**os.environ,"DYLD_PRINT_LIBRARIES":"1"})
    if proc.returncode:
        raise ValueError(f"consumer exited with {proc.returncode}")
    loaded = [Path(line.split("> ",1)[-1]) for line in proc.stderr.decode().splitlines()]
    paths = [p for p in loaded if p.name.startswith("libcrc32c.") and p.suffix==".dylib"]
    if len(paths)!=1 or not paths[0].samefile(library):
        raise ValueError("consumer loaded a different library")
    failures = Counter()
    for (seed,buf,_,_),values in zip(records,PACK.iter_unpack(proc.stdout),strict=True):
        extended = checksum(seed,buf)
        for field,actual,expected in zip(FIELDS,values,(checksum(0,buf),extended,extended),strict=True):
            if actual!=expected:
                failures[field] += 1
    return {"records":len(records),"input_sha256":sha(data),"output_sha256":sha(proc.stdout),
            "mismatches":{field:failures[field] for field in FIELDS},
            "library_sha256":sha(library.read_bytes()),"client_sha256":sha(probe.read_bytes())}


def calibrate(checkout):
    records = list(corpus())
    fixture = r'''
#include <crc32c/crc32c.h>
uint32_t crc32c_extend(uint32_t seed, const uint8_t *p, size_t n) {
    uint32_t crc = ~(IGNORE_SEED ? 0u : seed);
    if (DROP_TAIL && n) --n;
    while (n--) {
        crc ^= *p++;
        for (unsigned b = 0; b < 8; ++b) crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0x82f63b78u);
    }
    return ~crc;
}
uint32_t crc32c_value(const uint8_t *p, size_t n) {
    return crc32c_extend(0, p, n) ^ (FLIP_HIGH ? 0x80000000u : 0u);
}
'''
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
            source = dest/"control.c"
            source.write_text(fixture)
            lib = dest/LIB
            defines = ["-D"+name+"="+str(int(mode==name.lower())) for name in ("IGNORE_SEED","DROP_TAIL","FLIP_HIGH")]
            output("clang","-std=c17","-O2","-dynamiclib","-I",checkout/"include",*defines,source,
                   "-Wl,-install_name,@rpath/"+LIB,"-o",lib)
            client = Path(shutil.copy2(probe,dest/"consumer"))
            result = observe(client,lib,records)
            if (result["client_sha256"]!=upstream_result["client_sha256"] or
                    {k for k,v in result["mismatches"].items() if v}!=set(broken)
                    or (mode=="reference")!=(result["output_sha256"]==upstream_result["output_sha256"])):
                raise ValueError("unexpected outcome for "+mode)
            yield {"mode":mode,**result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout",required=True,type=Path)
    args = parser.parse_args()
    for row in calibrate(args.checkout.resolve()):
        print(json.dumps(row),flush=True)
