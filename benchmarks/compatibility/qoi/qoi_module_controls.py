"""Check all stable QOI consumer results using established native verifiers."""

from argparse import ArgumentParser
import ctypes
from itertools import product
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, prepare_upstream_index

RGBA = list(product((0,7),repeat=4))

CPP = """
typedef unsigned U;
typedef char require_u32[sizeof(U) == 4 ? 1 : -1];
struct Pixel { U alpha, green, red, blue; };
U legacy_index(U r, U g, U b, U a) {
    return (r*3u + g*5u + b*7u + a*11u) & 63u;
}
U typed_index(Pixel pixel) {
    return legacy_index(pixel.red,pixel.green,pixel.blue,pixel.alpha);
}
"""

RUST = """
struct Pixel { alpha: u32, green: u32, red: u32, blue: u32 }
fn legacy_index(r: u32, g: u32, b: u32, a: u32) -> u32 {
    r.wrapping_mul(3).wrapping_add(g.wrapping_mul(5)).wrapping_add(b.wrapping_mul(7))
        .wrapping_add(a.wrapping_mul(11)) & 63
}
fn typed_index(pixel: Pixel) -> u32 {
    legacy_index(pixel.red,pixel.green,pixel.blue,pixel.alpha)
}
"""


def c_program(names, wrong, claims):
    versions = [CPP]
    for i,name in enumerate(names):
        versions.append(f"U old_{name}(U r,U g,U b,U a) {{ return legacy_index(r,g,b,a) + {i}u; }}")
        fields = "{r,g,a,b}" if name == wrong else "{a,g,r,b}"
        versions.append(f'extern "C" U {name}(U r,U g,U b,U a) {{ Pixel pixel = {fields}; return typed_index(pixel) + {i}u; }}')
    versions += ["#ifdef MIZUME_PROOF","extern U nondet_unsigned();","void compare_scope() {",
                 "U r=nondet_unsigned(), g=nondet_unsigned(), b=nondet_unsigned(), a=nondet_unsigned();",
                 "switch (nondet_unsigned()) {"]
    # A failing property must not remove any inputs from the other properties.
    versions += [f'case {i}: __CPROVER_assert(old_{name}(r,g,b,a)=={name}(r,g,b,a), "{name}"); break;'
                 for i,name in enumerate(claims)]
    versions += ["}","}","#endif"]
    return "\n".join(versions)


def rust_program(names, wrong, claims):
    versions = [RUST]
    for i,name in enumerate(names):
        parameters = "(r:u32,g:u32,b:u32,a:u32)"
        versions.append(f"fn old_{name}{parameters} -> u32 {{ legacy_index(r,g,b,a).wrapping_add({i}) }}")
        fields = "alpha:r,green:g,red:a,blue:b" if name == wrong else "alpha:a,green:g,red:r,blue:b"
        versions.append(f'#[unsafe(no_mangle)]\npub extern "C" fn {name}{parameters} -> u32 '
                        f'{{ typed_index(Pixel{{{fields}}}).wrapping_add({i}) }}')
    versions += ["#[cfg(kani)]","#[kani::proof]","fn compare_scope() {",
                 "let (r,g,b,a)=(kani::any(),kani::any(),kani::any(),kani::any());",
                 "let index: u32 = kani::any();", "match index {"]
    versions += [f'{i} => assert!(old_{name}(r,g,b,a)=={name}(r,g,b,a), "{name}"),'
                 for i,name in enumerate(claims)]
    versions += ["_ => (),","}","}"]
    return "\n".join(versions)


def cbmc_verdict(result, names, fault):
    rows = json.loads(result.stdout)
    properties = [entry for row in rows for entry in row.get("result",[])]
    known = {prop.get("description"):prop["status"] for prop in properties}
    expected = {name:("FAILURE" if fault == name else "SUCCESS") for name in names}
    if known != expected or result.returncode != (10 if fault else 0):
        raise ValueError((result.returncode,result.stdout[-1200:],result.stderr[:500]))


def kani_verdict(result, names, fault):
    status = "FAILED" if fault else "SUCCESSFUL"
    checked = {name:verdict for verdict,name in
               re.findall(r'Status: (SUCCESS|FAILURE)\s+- Description: ""?(client_\d+)""?',result.stdout)}
    expected = {name:("FAILURE" if fault == name else "SUCCESS") for name in names}
    if f"VERIFICATION:- {status}" not in result.stdout or result.returncode != int(bool(fault)) or checked != expected:
        raise ValueError((result.returncode,result.stdout[-1800:],result.stderr[:500]))


def observe(arm, binary, work, names, fault, oracle, shard):
    work.mkdir()
    if arm == "cpp":
        source = work/"candidate.cpp"
        program = c_program
        formal = [binary,"--cpp11","-DMIZUME_PROOF","--function","compare_scope","--slice-formula","--sat-solver","cadical","--json-ui",source]
        native = ["clang++","-std=c++11","-O2","-dynamiclib",source]
        environment = os.environ.copy()
        verdict = cbmc_verdict
    else:
        source = work/"candidate.rs"
        program = rust_program
        formal = [binary,source]
        native = ["rustc","--crate-type","cdylib","-O",source]
        environment = dict(os.environ,PATH=os.pathsep.join([str(binary.parent),os.environ.get("PATH",os.defpath)]))
        verdict = kani_verdict
    seconds = 0.0
    for start in range(0, len(names), shard):
        claims = names[start:start+shard]
        source.write_text(program(names, fault, claims))
        started = monotonic()
        result = run(formal, cwd=work, env=environment, capture_output=True, text=True, timeout=90, check=False)
        seconds += monotonic() - started
        verdict(result, claims, fault if fault in claims else None)
    source.write_text(program(names, fault, []))
    started = monotonic()
    library = work/"candidate.dylib"
    run([*native,"-o",library],cwd=work,check=True,capture_output=True)
    compiled = ctypes.CDLL(str(library))
    mismatches = {}
    for i,name in enumerate(names):
        entry = native_function(compiled,name)
        errors = sum(entry(*pixel) != oracle(*pixel)+i for pixel in RGBA)
        if errors:
            mismatches[name] = errors
    expected = {fault:len(RGBA)//2} if fault else {}
    if mismatches != expected:
        raise ValueError((arm,mismatches))
    return dict(functions=len(names),wrong=fault,proof_seconds=round(seconds,6),native_seconds=round(monotonic()-started,6),
                independent_observations=len(names)*len(RGBA),mismatches=mismatches)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--cbmc",type=Path,required=True)
    parser.add_argument("--kani",type=Path,required=True)
    parser.add_argument("--callers",type=int,default=200)
    parser.add_argument("--shard",type=int,default=10)
    args = parser.parse_args()
    if args.callers < 1 or args.shard < 1:
        parser.error("callers and shard must be positive")
    with TemporaryDirectory(prefix="mizume-reference-module-proofs-") as tmp:
        root = Path(tmp).resolve()
        upstream, header = prepare_upstream_index(args.qoi.resolve(),root)
        approved_names = [f"client_{i}" for i in range(args.callers)]
        fault = approved_names[args.callers*7//10]
        rows = []
        for arm,binary in (("cpp",args.cbmc),("rust",args.kani)):
            for wrong in (None,fault):
                state = "fault" if wrong else "ok"
                work = root/f"{arm}-{state}"
                rows.append(dict(arm=arm,**observe(arm,binary.resolve(),work,approved_names,wrong,upstream,args.shard)))
        print(json.dumps(dict(qoi=QOI_COMMIT,header_sha256=header,claims_per_harness=args.shard,rows=rows),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
