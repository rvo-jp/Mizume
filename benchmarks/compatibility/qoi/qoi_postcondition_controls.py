"""Check the same QOI output condition with CBMC and Kani."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, timed_control

CPP = """
typedef unsigned U;
typedef char require_u32[sizeof(U) == 4 ? 1 : -1];
struct Pixel { U red, green, blue, alpha; };
U nondet_unsigned();

U adjust(U value, U field) { return (value + (field & 3u) - 2u) & 255u; }

void check_result() {
    Pixel input = {nondet_unsigned(), nondet_unsigned(), nondet_unsigned(), nondet_unsigned()};
    U instruction = nondet_unsigned();
    Pixel output = {
        adjust(input.red, instruction >> 4), adjust(input.green, instruction >> 2),
        adjust(input.blue, instruction), input.alpha & 255u
    };
    SWAP
    __CPROVER_assert(output.red <= 255u && output.green <= 255u && output.blue <= 255u
                  && output.alpha <= 255u && output.alpha == (input.alpha & 255u), "qoi output");
}
"""

RUST = """
struct Pixel { red: u32, green: u32, blue: u32, alpha: u32 }

fn adjust(value: u32, field: u32) -> u32 {
    value.wrapping_add(field & 3).wrapping_sub(2) & 255
}

#[kani::proof]
fn check_result() {
    let input = Pixel { red: kani::any(), green: kani::any(), blue: kani::any(), alpha: kani::any() };
    let instruction: u32 = kani::any();
    let output = Pixel {
        red: adjust(input.red, instruction >> 4), green: adjust(input.green, instruction >> 2),
        blue: adjust(input.blue, instruction), alpha: input.alpha & 255
    };
    SWAP
    assert!(output.red <= 255 && output.green <= 255 && output.blue <= 255
            && output.alpha <= 255 && output.alpha == (input.alpha & 255), "qoi output");
}
"""


def verify(name, executable, work, faulty):
    if name == "cpp":
        source = work/"condition.cpp"
        swap = "U prior = output.red; output.red = output.alpha; output.alpha = prior;"
        source.write_text(CPP.replace("SWAP",swap if faulty else ""))
        result, elapsed = timed_control([executable,"--cpp11","--function","check_result","--json-ui",source],work)
        rows = [claim for row in json.loads(result.stdout) for claim in row.get("result",[])]
        matches = [claim["status"] for claim in rows if claim["description"] == "qoi output"]
        expected = "FAILURE" if faulty else "SUCCESS"
        if matches != [expected] or result.returncode != (10 if faulty else 0):
            raise ValueError((result.returncode,result.stdout[-2000:],result.stderr))
    else:
        source = work/"condition.rs"
        swap = "let output = Pixel { red: output.alpha, alpha: output.red, ..output };"
        source.write_text(RUST.replace("SWAP",swap if faulty else ""))
        env = dict(os.environ,PATH=os.pathsep.join([str(executable.parent),os.environ.get("PATH",os.defpath)]))
        result, elapsed = timed_control([executable,source],work,env)
        expected = "FAILED" if faulty else "SUCCESSFUL"
        if (f"VERIFICATION:- {expected}" not in result.stdout
                or result.returncode != int(faulty)
                or faulty and 'Failed Checks: "qoi output"' not in result.stdout):
            raise ValueError((result.returncode,result.stdout[-2000:],result.stderr))
    return dict(arm=name,fault=faulty,status="violated" if faulty else "satisfied",seconds=elapsed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cbmc",type=Path,required=True)
    parser.add_argument("--kani",type=Path,required=True)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="mizume-qoi-postcondition-controls-") as temporary:
        root = Path(temporary).resolve()
        rows = [verify(arm,binary.resolve(),root,fault) for arm,binary in
                (("cpp",args.cbmc),("rust",args.kani)) for fault in (False,True)]
        print(json.dumps(dict(qoi=QOI_COMMIT,rows=rows),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
