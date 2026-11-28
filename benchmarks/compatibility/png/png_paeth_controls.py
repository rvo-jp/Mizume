"""Prove the same PNG candidate choices using CBMC and Kani."""

from argparse import ArgumentParser
from itertools import product
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.compatibility.png.png_paeth_selection import VALUES, c_export, decode_predictor, reference
from benchmarks.compatibility.scalar_compatibility import timed_control
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name

CPP = """
typedef unsigned U;
typedef char require_u32[sizeof(U) == 4 ? 1 : -1];
int absolute(int n) { return n < 0 ? -n : n; }

extern "C" int paeth(U x, U y, U z) {
    int a=x&255u, b=y&255u, c=z&255u;
    int da=absolute(b-c), db=absolute(a-c), dc=absolute(a+b-2*c);
    if (da<=db && da<=dc) return a;
    return TIE_RULE ? b : c;
}
#ifdef CHECK_PNG
U nondet_unsigned();
void check_candidate() {
    U x=nondet_unsigned(), y=nondet_unsigned(), z=nondet_unsigned();
    int a=x&255u, b=y&255u, c=z&255u, p=a+b-c;
    int da=absolute(p-a), db=absolute(p-b), dc=absolute(p-c);
    int result=paeth(x,y,z);
    __CPROVER_assert((da<=db && da<=dc && result==a)
                  || (db<da && db<=dc && result==b)
                  || (dc<da && dc<db && result==c), "png priority");
}
#endif
"""

RUST = """
#[unsafe(no_mangle)]
pub extern "C" fn paeth(x: u32, y: u32, z: u32) -> i32 {
    let (a,b,c)=((x&255) as i32,(y&255) as i32,(z&255) as i32);
    let (da,db,dc)=((b-c).abs(),(a-c).abs(),(a+b-2*c).abs());
    if da<=db && da<=dc { a } else if TIE_RULE { b } else { c }
}

#[cfg(kani)]
#[kani::proof]
fn check_candidate() {
    let (x,y,z): (u32,u32,u32)=(kani::any(),kani::any(),kani::any());
    let (a,b,c)=((x&255) as i32,(y&255) as i32,(z&255) as i32);
    let p=a+b-c;
    let (da,db,dc)=((p-a).abs(),(p-b).abs(),(p-c).abs());
    let result=paeth(x,y,z);
    assert!((da<=db && da<=dc && result==a)
         || (db<da && db<=dc && result==b)
         || (dc<da && dc<db && result==c), "png priority");
}
"""


def candidate(arm, executable, directory, faulty, expected):
    directory.mkdir()
    rule = "db < dc" if faulty else "db <= dc"
    if arm == "cpp":
        source = directory/"paeth.cpp"
        source.write_text(CPP.replace("TIE_RULE",rule))
        result,seconds = timed_control([executable,"--cpp11","-DCHECK_PNG","--function","check_candidate",
                                       "--slice-formula","--sat-solver","cadical","--json-ui",source],directory)
        claims = [entry for row in json.loads(result.stdout) for entry in row.get("result",[])]
        status = [entry["status"] for entry in claims if entry["description"]=="png priority"]
        if status != ["FAILURE" if faulty else "SUCCESS"] or result.returncode != (10 if faulty else 0):
            raise ValueError((arm,result.returncode,result.stdout[-2000:],result.stderr))
        compiler = ["clang++","-O2",*SHARED_COMPILER_OPTIONS,source]
    else:
        source = directory/"paeth.rs"
        source.write_text(RUST.replace("TIE_RULE",rule))
        environment = dict(os.environ,PATH=os.pathsep.join([str(executable.parent),os.environ.get("PATH",os.defpath)]))
        result,seconds = timed_control([executable,source],directory,environment)
        status = "FAILED" if faulty else "SUCCESSFUL"
        if (f"VERIFICATION:- {status}" not in result.stdout or result.returncode!=int(faulty)
                or faulty and 'Failed Checks: "png priority"' not in result.stdout):
            raise ValueError((arm,result.returncode,result.stdout[-2000:],result.stderr))
        compiler = ["rustc","--crate-type","cdylib","-O",source]
    image = directory/library_name("paeth")
    run([*compiler,"-o",image],cwd=directory,check=True,capture_output=True)
    native = c_export(image)
    mismatches = sum(native(*inputs)!=want for inputs,want in expected.items())
    if (mismatches==0)==faulty or native(0,3,1)!=(1 if faulty else 3):
        raise ValueError((arm,mismatches))
    return dict(arm=arm,fault=bool(faulty),proof="violated" if faulty else "satisfied",
                proof_seconds=seconds,native_observations=len(expected),native_mismatches=mismatches)


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--cbmc",type=Path,required=True)
    parser.add_argument("--kani",type=Path,required=True)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="mizume-png-paeth-controls-") as temporary:
        root=Path(temporary).resolve()
        decoder,version=reference(root)
        expected={inputs:decode_predictor(decoder,*inputs) for inputs in product(VALUES,repeat=3)}
        rows=[]
        for arm,binary in (("cpp",args.cbmc),("rust",args.kani)):
            outcomes=[candidate(arm,binary.resolve(),root/f"{arm}-{case}",case,expected) for case in (0,1)]
            if [x["fault"] for x in outcomes if x["proof"]=="satisfied"] != [False]:
                raise ValueError(outcomes)
            rows.extend(outcomes)
        print(json.dumps(dict(libpng=version,rows=rows),indent=2,sort_keys=True))


if __name__=="__main__":
    main()
