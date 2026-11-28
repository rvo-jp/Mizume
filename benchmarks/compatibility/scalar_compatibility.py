"""Compare all-input scalar compatibility checks on the QOI color index calculation."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import re
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.support import GraphEdits, ROOT, call, submit
from benchmarks.recovery.history_recovery_trials import git

QOI_COMMIT = "ffb2d2cb74a1de60819b21b939f7209aa53e91c1"
FIXTURES = [(0, 0, 0, 255), (255, 128, 71, 255), (4, 6, 7, 1), (224, 1, 255, 128)]
VARIANTS = ("equivalent", "regression", "unsupported")

QOI_CLIENT = r'''
#include <stdint.h>
#define QOI_NO_STDIO
#define QOI_IMPLEMENTATION
#include "qoi.h"

uint32_t upstream_index(uint32_t r, uint32_t g, uint32_t b, uint32_t a) {
    qoi_rgba_t color = {0};
    color.rgba.r = r;
    color.rgba.g = g;
    color.rgba.b = b;
    color.rgba.a = a;
    return QOI_COLOR_HASH(color) & 63u;
}
'''

CPP = r'''
typedef char require_u32[sizeof(unsigned) == 4 ? 1 : -1];

static unsigned index_bits(unsigned hash) {
    return hash - (hash >> 6) * 64u;
}

unsigned before(unsigned r, unsigned g, unsigned b, unsigned a) {
    return index_bits((r * 3u + g * 5u) + (b * 7u + a * 11u));
}

unsigned after(unsigned r, unsigned g, unsigned b, unsigned a) {
    if (ZERO_AS_OPAQUE && a == 0u) a = 255u;
    if (DEAD_LOOP) while (false) { }
    return index_bits((b * 7u + a * 11u) + (r * 3u + g * 5u));
}

#ifdef MIZUME_PROOF
extern unsigned nondet_unsigned();
void compare_index() {
    unsigned r = nondet_unsigned(), g = nondet_unsigned();
    unsigned b = nondet_unsigned(), a = nondet_unsigned();
    __CPROVER_assert(before(r,g,b,a) == after(r,g,b,a), "preserve color index");
}
#else
extern "C" unsigned prior_index(unsigned r, unsigned g, unsigned b, unsigned a) {
    return before(r,g,b,a);
}
extern "C" unsigned proposed_index(unsigned r, unsigned g, unsigned b, unsigned a) {
    return after(r,g,b,a);
}
#endif
'''

RUST = r'''
fn index_bits(hash: u32) -> u32 {
    hash - (hash >> 6) * 64
}

fn before(r: u32, g: u32, b: u32, a: u32) -> u32 {
    let red_green = r.wrapping_mul(3).wrapping_add(g.wrapping_mul(5));
    let blue_alpha = b.wrapping_mul(7).wrapping_add(a.wrapping_mul(11));
    index_bits(red_green.wrapping_add(blue_alpha))
}

fn after(r: u32, g: u32, b: u32, a: u32) -> u32 {
    let a = if ZERO_AS_OPAQUE && a == 0 { 255 } else { a };
    if DEAD_LOOP { while false { } }
    let blue_alpha = b.wrapping_mul(7).wrapping_add(a.wrapping_mul(11));
    let red_green = r.wrapping_mul(3).wrapping_add(g.wrapping_mul(5));
    index_bits(blue_alpha.wrapping_add(red_green))
}

#[cfg(kani)]
#[kani::proof]
fn compare_index() {
    let (r,g,b,a) = (kani::any(), kani::any(), kani::any(), kani::any());
    assert!(before(r,g,b,a) == after(r,g,b,a), "preserve color index");
}

#[no_mangle]
pub extern "C" fn prior_index(r: u32, g: u32, b: u32, a: u32) -> u32 {
    before(r,g,b,a)
}

#[no_mangle]
pub extern "C" fn proposed_index(r: u32, g: u32, b: u32, a: u32) -> u32 {
    after(r,g,b,a)
}
'''


def original_graph(binary, graph, oracle, fixtures=FIXTURES):
    e = GraphEdits()
    red, green, blue, alpha = e.parameters(("red", "green", "blue", "alpha"))
    effective = e.node("let", name="effective_alpha", ty="i32", value=e.read(alpha))

    def term(binding, weight):
        return e.binary("multiply", e.read(binding), e.integer(weight))

    left = e.binary("add", term(red, 3), term(green, 5))
    right = e.binary("add", term(blue, 7), term(effective, 11))
    combined = e.binary("add", left, right)
    body = e.node("block", statements=[effective])
    helper = e.node("function", name="sum", params=[red, green, blue, alpha],
                    returns="i32", body=body, result=combined)
    params = e.parameters(("red", "green", "blue", "alpha"))
    call_sum = e.node("call", function=helper, args=[e.read(binding) for binding in params])
    hashed = e.node("let", name="hash", ty="i32", value=call_sum)
    high = e.binary("logical_shift_right", e.read(hashed), e.integer(6))
    low = e.binary("subtract", e.read(hashed), e.binary("multiply", high, e.integer(64)))
    function = e.node("function", name="color_index", params=params, returns="i32",
                      body=e.node("block", statements=[hashed]), result=low)
    e.node("module", name="qoi", functions=[helper,function], exports=[function])
    for rgba in fixtures:
        e.node("requirement", statement="Keep the upstream color table index", targets=[function],
               retained=True, inputs=list(rgba), expected_result=oracle(*rgba))
    e.commit(binary, graph)
    home = graph.parent
    git(home, "init", "--quiet")
    git(home, "add", graph.name)
    git(home, "commit", "--quiet", "-m", "Approve the original QOI color index")
    commit = git(home,"rev-parse","HEAD").decode().strip()
    return function, commit, (e.next_id, combined, left, right, body, alpha, effective)


def changed_graph(binary, graph, shape, variant):
    next_id, combined, left, right, body, alpha, effective = shape
    e = GraphEdits(revision=1, next_id=next_id)
    e.requests.append(dict(op="replace", id=combined, node=dict(kind="binary", op="add", left=right, right=left)))
    if variant == "regression":
        condition = e.binary("equal", e.read(alpha), e.integer(0))
        assignment = e.node("set", binding=effective, value=e.integer(255))
        then = e.node("block", statements=[assignment])
        otherwise = e.node("block", statements=[])
        added = e.node("if", condition=condition, then_block=then, else_block=otherwise)
        e.requests.append(dict(op="replace", id=body, node=dict(kind="block", statements=[effective,added])))
    elif variant == "unsupported":
        loop = e.node("while", condition=e.node("bool", value=False), body=e.node("block", statements=[]))
        e.requests.append(dict(op="replace", id=body, node=dict(kind="block", statements=[effective,loop])))
    submit(binary, graph, [*e.requests, dict(op="commit")])


def measure_mizume(binary, parent, oracle, variant):
    parent.mkdir()
    graph = parent / "qoi.spg.json"
    function, commit, shape = original_graph(binary, graph, oracle)
    changed_graph(binary, graph, shape, variant)
    reply, verified = call(binary, graph, "verify", {})
    checks = verified.get("function_checks", [])
    if reply["isError"] or len(checks) != len(FIXTURES) or not all(row["passed"] for row in checks):
        raise ValueError(("all saved examples must pass", verified))
    arguments = dict(section="equivalence", base_commit=commit, target=function, revision=2)
    started = monotonic()
    reply, report = call(binary, graph, "review", arguments)
    seconds = monotonic() - started
    if reply["isError"] or report["base_commit"] != commit:
        raise ValueError(report)
    result = report["equivalence"]
    expected = {"equivalent":"equivalent", "regression":"different", "unsupported":"unsupported"}[variant]
    if result["status"] != expected:
        raise ValueError((variant,result))
    if variant == "regression":
        rgba = [item & 0xff for item in result["inputs"]]
        if rgba[-1] != 0 or result["baseline_result"] != oracle(*rgba):
            raise ValueError("the native witness disagrees with the upstream color index")
        if result["candidate_result"] != oracle(*rgba[:3],255):
            raise ValueError("the candidate witness disagrees with the independently evaluated regression")
        result["upstream_input"] = rgba
    if variant == "unsupported" and result["reason"] != "unsupported_statement":
        raise ValueError(result)
    return dict(**result, seconds=round(seconds,6), saved_examples=len(FIXTURES),
                review_arguments_bytes=len(json.dumps(arguments,separators=(",",":")).encode()))


def timed_control(command, work, environment=None):
    started = monotonic()
    result = run(command, cwd=work, env=environment, capture_output=True, text=True, timeout=30, check=False)
    return result, round(monotonic()-started,6)


def cbmc_observation(result, regression):
    response = json.loads(result.stdout)
    properties = [condition for part in response for condition in part.get("result", [])]
    expected = "FAILURE" if regression else "SUCCESS"
    if len(properties) != 1 or properties[0]["description"] != "preserve color index":
        raise ValueError(("unexpected CBMC properties", result.stdout, result.stderr))
    condition = properties[0]
    if condition["status"] != expected or result.returncode != (10 if regression else 0):
        raise ValueError(("unexpected CBMC verdict", result.stdout, result.stderr))
    if not regression:
        return None
    values = {}
    for step in condition["trace"]:
        name = step.get("lhs")
        if (name in ("r", "g", "b", "a") and step.get("assignmentType") == "variable"
                and step["sourceLocation"]["function"] == "compare_index"):
            number = step["value"]
            if number["width"] != 32:
                raise ValueError("CBMC witness used an unexpected integer width")
            values[name] = int(number["binary"], 2)
    return [values[name] for name in ("r", "g", "b", "a")]


def kani_observation(result, regression):
    status = "FAILED" if regression else "SUCCESSFUL"
    if f"VERIFICATION:- {status}" not in result.stdout or result.returncode != int(regression):
        raise ValueError(("unexpected Kani verdict", result.stdout, result.stderr))
    if not regression:
        return None
    if 'Failed Checks: "preserve color index"' not in result.stdout:
        raise ValueError(("unexpected Kani property", result.stdout))
    matches = re.findall(r"^\s*vec!\[(\d+(?:, \d+){3})\],$", result.stdout, flags=re.MULTILINE)
    if len(matches) != 4:
        raise ValueError(("unexpected Kani witness", result.stdout))
    return [int.from_bytes(bytes(int(byte) for byte in raw.split(", ")), "little") for raw in matches]


def native_function(library, name):
    function = getattr(library, name)
    function.argtypes = [ctypes.c_uint32] * 4
    function.restype = ctypes.c_uint32
    return function


def prepare_upstream_index(qoi, work):
    header = git(qoi, "show", f"{QOI_COMMIT}:qoi.h")
    (work / "qoi.h").write_bytes(header)
    client = work / "reference.c"
    client.write_text(QOI_CLIENT)
    library = work / library_name("reference")
    run(["clang", "-std=c17", "-O2", *SHARED_COMPILER_OPTIONS, client, "-o", library],
        check=True, capture_output=True)
    upstream = native_function(ctypes.CDLL(str(library)), "upstream_index")
    return upstream, sha256(header).hexdigest()


def measure_control(arm, proof_tool, work, oracle, variant):
    work.mkdir()
    regression = variant == "regression"
    language = "cpp" if arm == "cpp" else "rs"
    source = work / f"check.{language}"
    template = CPP if arm == "cpp" else RUST
    source.write_text(template.replace("ZERO_AS_OPAQUE", str(regression).lower())
                      .replace("DEAD_LOOP", str(variant == "unsupported").lower()))
    if arm == "cpp":
        proof = [proof_tool, "--cpp11", "-DMIZUME_PROOF", "--function", "compare_index", "--json-ui", "--trace", source]
        compile_native = ["clang++", "-std=c++11", "-O2", "-dynamiclib", source]
        observe = cbmc_observation
        environment = None
    else:
        proof = [proof_tool, "-Z", "concrete-playback", "--concrete-playback", "print", source]
        compile_native = ["rustc", "--crate-type", "cdylib", "-O", source]
        observe = kani_observation
        search_path = os.pathsep.join([str(proof_tool.parent), os.environ.get("PATH", os.defpath)])
        environment = dict(os.environ, PATH=search_path)
    result, seconds = timed_control(proof, work, environment)
    inputs = observe(result, regression)

    native_started = monotonic()
    library = work / "check.dylib"
    run([*compile_native, "-o", library], cwd=work, check=True, capture_output=True)
    compiled = ctypes.CDLL(str(library))
    before = native_function(compiled, "prior_index")
    after = native_function(compiled, "proposed_index")
    if not all(before(*rgba) == after(*rgba) == oracle(*rgba) for rgba in FIXTURES):
        raise ValueError(f"{arm} did not pass the saved examples under the native compiler")
    checks = dict(status="equivalent", saved_examples=len(FIXTURES), seconds=seconds)
    if inputs is not None:
        rgba = [value & 0xff for value in inputs]
        old, new = before(*inputs), after(*inputs)
        if rgba[-1] != 0 or old != oracle(*rgba) or new != oracle(*rgba[:3],255) or old == new:
            raise ValueError(f"{arm} counterexample did not reproduce natively")
        checks.update(status="different", inputs=inputs, upstream_input=rgba, baseline_result=old, candidate_result=new)
    checks["native_seconds"] = round(monotonic()-native_started,6)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT / "target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    parser.add_argument("--kani",type=Path,required=True)
    parser.add_argument("--cbmc",type=Path,required=True)
    parser.add_argument("--repetitions",type=int,default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-scalar-compatibility-") as tmp:
        work = Path(tmp).resolve()
        upstream, header_digest = prepare_upstream_index(args.qoi.resolve(), work)
        rng = Random(0)
        results = []
        source_controls = {"cpp":args.cbmc.resolve(),"rust":args.kani.resolve()}
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            for repetition in range(1,args.repetitions+1):
                cases = [(arm,variant) for arm in ("mizume","cpp","rust") for variant in VARIANTS]
                rng.shuffle(cases)
                for arm, variant in cases:
                    project = work / f"{repetition}-{arm}-{variant}"
                    if arm == "mizume":
                        observed = measure_mizume(binary,project,upstream,variant)
                    else:
                        observed = measure_control(arm,source_controls[arm],project,upstream,variant)
                    results.append(dict(repetition=repetition,arm=arm,variant=variant,**observed))
        tools = {"z3":args.z3.resolve(),**source_controls}
        data = dict(mizume_sha256=sha256(binary.read_bytes()).hexdigest(),qoi=QOI_COMMIT,
                    upstream_header_sha256=header_digest,
                    verification_tools={arm:run([tool,"--version"],check=True,capture_output=True,text=True).stdout.strip()
                                        for arm,tool in tools.items()},fixtures=FIXTURES,ordering_seed=0,
                    results=results)
        print(json.dumps(data,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
