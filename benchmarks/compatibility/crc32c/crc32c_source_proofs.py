"""Check whole-buffer CRC32C replacements with an approved common traversal."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.crc32c import crc32c_adoption as crc
from benchmarks.compatibility.crc32c.crc32c_table_proof import bitwise_remainder
from benchmarks.native.upstream_abi import output


FAULTS = (None, 113, 211)
PROPERTIES = {f"lookup_{index}": "SUCCESS" if fault is None else "FAILURE"
              for index, fault in enumerate(FAULTS)}

CPP = """
typedef unsigned Word;
static_assert(sizeof(Word) == 4, "expected a 32-bit word");

static const Word table[3][256] = {TABLES};

static Word bitwise(Word seed, unsigned char byte) {
    Word state = ~seed ^ byte;
    for (int bit = 0; bit < 8; ++bit) {
        state = (state >> 1) ^ ((state & 1u) ? 0x82f63b78u : 0u);
    }
    return ~state;
}

static Word lookup(Word seed, unsigned char byte, unsigned candidate) {
    Word state = ~seed ^ byte;
    return ~(table[candidate][state & 255u] ^ (state >> 8));
}

#ifdef PROVE_STEPS
extern Word nondet_word();
extern unsigned char nondet_byte();

void compare_steps() {
    Word seed = nondet_word();
    unsigned char byte = nondet_byte();
    switch (nondet_word()) {
    case 0: __CPROVER_assert(bitwise(seed, byte) == lookup(seed, byte, 0), "lookup_0"); break;
    case 1: __CPROVER_assert(bitwise(seed, byte) == lookup(seed, byte, 1), "lookup_1"); break;
    case 2: __CPROVER_assert(bitwise(seed, byte) == lookup(seed, byte, 2), "lookup_2"); break;
    }
}
#else
#include <crc32c/crc32c.h>

extern "C" uint32_t crc32c_extend(uint32_t seed, const uint8_t *bytes, size_t size) {
    for (size_t index = 0; index < size; ++index) seed = UPDATE;
    return seed;
}

extern "C" uint32_t crc32c_value(const uint8_t *bytes, size_t size) {
    return crc32c_extend(0, bytes, size);
}
#endif
"""

RUST = """
static TABLE: [[u32; 256]; 3] = [TABLES];

fn bitwise(seed: u32, byte: u8) -> u32 {
    let mut state = !seed ^ u32::from(byte);
    let mut bit = 0u8;
    while bit < 8 {
        state = (state >> 1) ^ (if state & 1 == 1 { 0x82f63b78 } else { 0 });
        bit += 1;
    }
    !state
}

fn lookup<const CANDIDATE: usize>(seed: u32, byte: u8) -> u32 {
    let state = !seed ^ u32::from(byte);
    !(TABLE[CANDIDATE][(state & 255) as usize] ^ (state >> 8))
}

#[cfg(kani)]
#[kani::proof]
#[kani::unwind(9)]
fn compare_steps() {
    let (seed, byte): (u32, u8) = kani::any();
    let choice: u8 = kani::any();
    match choice {
        0 => assert!(bitwise(seed, byte) == lookup::<0>(seed, byte), "lookup_0"),
        1 => assert!(bitwise(seed, byte) == lookup::<1>(seed, byte), "lookup_1"),
        2 => assert!(bitwise(seed, byte) == lookup::<2>(seed, byte), "lookup_2"),
        _ => {}
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_extend(seed: u32, bytes: *const u8, size: usize) -> u32 {
    let input = if size == 0 { &[] } else { unsafe { std::slice::from_raw_parts(bytes, size) } };
    input.iter().copied().fold(seed, UPDATE)
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_value(bytes: *const u8, size: usize) -> u32 {
    unsafe { crc32c_extend(0, bytes, size) }
}
"""


def source(template, choice):
    records = []
    cpp = template == CPP
    left, right = ("{", "}") if cpp else ("[", "]")
    for fault in FAULTS:
        values = ",".join(str(bitwise_remainder(i) ^ int(i == fault)) for i in range(256))
        records.append(left+values+right)
    if cpp:
        update = ("bitwise(seed, bytes[index])" if choice is None
                  else f"lookup(seed, bytes[index], {choice})")
    else:
        update = "bitwise" if choice is None else f"lookup::<{choice}>"
    return template.replace("TABLES",",\n".join(records)).replace("UPDATE",update)


def cbmc_result(result):
    rows = json.loads(result.stdout)
    props = [prop for row in rows for prop in row.get("result",[])]
    statuses = {prop.get("description"):prop["status"] for prop in props}
    observed = {name:statuses.get(name) for name in PROPERTIES}
    other = {name:status for name,status in statuses.items() if name not in PROPERTIES and status != "SUCCESS"}
    if result.returncode != 10 or observed != PROPERTIES or other:
        raise ValueError(("CBMC rejected the calibration", result.returncode, observed, other, result.stdout[-2500:], result.stderr[-1500:]))
    return observed


def kani_result(result):
    rows = re.findall(r'Status: (SUCCESS|FAILURE|UNDETERMINED|UNREACHABLE)\s+- Description: (.*)',result.stdout)
    found = {name.strip('"'):status for status,name in rows}
    observed = {name:found.get(name) for name in PROPERTIES}
    other = {name:status for name,status in found.items()
             if name not in PROPERTIES and status not in ("SUCCESS","UNREACHABLE")}
    if result.returncode != 1 or observed != PROPERTIES or other:
        raise ValueError(("Kani rejected the calibration", result.returncode, observed, other,
                          result.stdout[-3500:],result.stderr[-1500:]))
    return observed


def prove(binary, arm, program):
    cwd = program.parent
    package = binary.parent
    environment = dict(os.environ, PATH=os.pathsep.join([str(package),os.environ.get("PATH",os.defpath)]))
    if arm == "cpp":
        args = ["--cpp11","--function","compare_steps","-DPROVE_STEPS","--unwind","9","--unwinding-assertions",
                "--slice-formula","--sat-solver","cadical","--json-ui",program.name]
        verdict = cbmc_result
    else:
        args = ["--harness","compare_steps",program.name]
        verdict = kani_result
    start = monotonic()
    checked = run([binary,*args], cwd=cwd, env=environment, capture_output=True,text=True,timeout=90)
    elapsed = monotonic() - start
    return verdict(checked), round(elapsed,6)


def observe(arm, binary, checkout, work, consumer, cases):
    version = output(binary,"--version").splitlines()[0]
    template = CPP if arm == "cpp" else RUST
    ext = ".cpp" if arm == "cpp" else ".rs"
    program = work / ("crc32c" + ext)
    work.mkdir()
    program.write_text(source(template,0))
    results, seconds = prove(binary, arm, program)
    good, = [i for i in range(len(FAULTS)) if results[f"lookup_{i}"] == "SUCCESS"]
    native = {}
    install_name = "-Wl,-install_name,@rpath/"+crc.LIB
    for index in (None,*range(len(FAULTS))):
        label = "reference" if index is None else str(index)
        destination = work / label
        destination.mkdir()
        library = destination / crc.LIB
        program.write_text(source(template,index))
        if arm == "cpp":
            output("clang++","-std=c++17","-O2","-dynamiclib","-I",checkout/"include",install_name,program,"-o",library)
        else:
            output("rustc","--edition=2024","--crate-type","cdylib","-O","-C","link-arg="+install_name,program,"-o",library)
        measured = crc.observe(consumer,library,cases)
        if bool(any(measured["mismatches"].values())) != (index not in (None,good)):
            raise ValueError((arm,index,results,measured))
        fixtures = [(seed,bytes([octet]),0,0)
                    for seed,octet in ((0,0),(1,0xab),(0xffffffff,0xff),(0x80000000,0x51))]
        retained = crc.observe(consumer,library,fixtures)["mismatches"]["extend"]
        if retained:
            raise ValueError((arm,index,"the fixed saved examples must pass"))
        native[label] = dict(measured, retained_seeded_examples=len(fixtures))
    return dict(version=version, proofs=results, proof_seconds=seconds, native=native, selected=good,
                selected_source_sha256=sha256(source(template,good).encode()).hexdigest())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout",type=Path,required=True)
    parser.add_argument("--cbmc",type=Path,required=True)
    parser.add_argument("--kani",type=Path,required=True)
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    with TemporaryDirectory(prefix="mizume-crc32c-source-proofs-") as tmp:
        root = Path(tmp).resolve()
        consumer, _ = crc.upstream(checkout,root)
        cases = list(crc.corpus())
        rows = {arm:observe(arm,tool.resolve(),checkout,root/arm,consumer,cases)
                for arm,tool in (("cpp",args.cbmc),("rust",args.kani))}
    print(json.dumps(dict(upstream=crc.UPSTREAM, faults=FAULTS, rows=rows),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
