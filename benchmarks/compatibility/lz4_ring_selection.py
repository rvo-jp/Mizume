"""Choose a ring-buffer size implementation by consulting an unmodified LZ4 library."""

import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.compatibility.lz4_public_abi import RELEASES, build_upstream, request
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


SYMBOL = "LZ4_decoderRingBufferSize"
MAXIMUM = 0x7e000000
OFFSET = 65536 + 14
SAVED = (16, 127, 65536, 1_000_000)
POLICIES = tuple(range(4))


def result_function(edits, policy):
    argument, = edits.parameters(("maximum_block_size",))
    result = edits.node("let", name="result", ty="i32",
                        value=edits.binary("add", edits.read(argument), edits.integer(OFFSET)))

    def set_when(condition, expression):
        update = edits.node("set", binding=result, value=expression)
        yes = edits.node("block", statements=[update])
        no = edits.node("block", statements=[])
        return edits.node("if", condition=condition, then_block=yes, else_block=no)

    below_range = edits.binary("less_than", edits.read(argument), edits.integer(16))
    small = set_when(below_range, edits.integer(OFFSET + 16))
    limit = MAXIMUM - int(bool(policy & 1))
    invalid = edits.binary("less_than", edits.integer(limit), edits.read(argument))
    if not policy & 2:
        negative = edits.binary("less_than", edits.read(argument), edits.integer(0))
        invalid = edits.binary("or", invalid, negative)
    reject = set_when(invalid, edits.integer(0))
    return edits.node("function", name=f"ring_size_{policy}", params=[argument], returns="i32",
                      body=edits.node("block", statements=[result, small, reject]),
                      result=edits.read(result))


def prepare(binary, graph, reference):
    edit = GraphEdits()
    functions = [result_function(edit, policy) for policy in POLICIES]
    library = edit.node("module", name="implementations", functions=functions, exports=functions)
    argument, = edit.parameters(("maximum_block_size",))
    target = edit.function("ring_size", [argument], edit.node("hole", ty="i32"))
    edit.node("module", name="api", functions=[target], exports=[target])
    entry = edit.node("c_export", symbol=SYMBOL, function=target, arity=1)
    for value in SAVED:
        for boundary in (target, entry):
            edit.node("requirement", statement="Keep an ordinary previous result", retained=True,
                      targets=[boundary], inputs=[value], expected_result=reference(value))
    edit.commit(binary, graph)
    return dict(op="complete_call", function=target, library=library), functions, entry


def scalar(library, symbol=SYMBOL):
    function = getattr(library, symbol)
    function.argtypes = (ctypes.c_int32,)
    function.restype = ctypes.c_int32
    return function


def expected_cases(reference):
    cases = set(range(-20, 50))
    cases.update(range(MAXIMUM - 16, MAXIMUM + 17))
    cases.update((-2**31, -2**31 + 1, -65536, 2**31 - 2, 2**31 - 1))
    randomizer = random.Random(302121)
    while len(cases) < 1_024:
        cases.add(randomizer.randrange(-2**31, 2**31))
    return {value: reference(value) for value in sorted(cases)}


def score(entry, expected):
    for value, result in expected.items():
        if entry(value) != result:
            raise ValueError(f"the selected implementation changed the old result at {value}")
    return len(expected)


def calibrate_source(root, arm, reference, expected):
    suffix = "rs" if arm == "rust" else "cpp"
    source = root / f"source-control.{suffix}"
    image = root / library_name(arm)
    parts = []
    for policy in POLICIES:
        limit = MAXIMUM - int(bool(policy & 1))
        condition = f"value > {limit}"
        if not policy & 2:
            condition = f"value < 0 || {condition}"
        if arm == "rust":
            parts.append(f'''
#[unsafe(no_mangle)]
pub extern "C" fn policy_{policy}(value: i32) -> i32 {{
    if {condition} {{ 0 }} else {{ value.max(16) + {OFFSET} }}
}}
''')
        else:
            parts.append(f'''
extern "C" int policy_{policy}(int value) {{
    if ({condition}) return 0;
    return (value < 16 ? 16 : value) + {OFFSET};
}}
''')
    source.write_text("".join(parts))
    command = (["rustc", "--edition", "2024", "--crate-type", "cdylib", "-O"] if arm == "rust"
               else ["clang++", "-std=c++17", "-O2", *SHARED_COMPILER_OPTIONS])
    start = perf_counter()
    run([*command, source, "-o", image], cwd=root, check=True, capture_output=True, timeout=30)
    compiled = perf_counter() - start
    library = ctypes.CDLL(str(image))
    # The candidate sources expose these two decisions as scalar comparisons.
    inputs = (-1, MAXIMUM)
    observed = {value: reference(value) for value in inputs}
    passing = [policy for policy in POLICIES
               if all(scalar(library, f"policy_{policy}")(value) == result
                      for value, result in observed.items())]
    if passing != [0]:
        raise ValueError(f"{arm} did not recover the approved candidate: {passing}")
    return dict(compile_seconds=compiled, approved_points=observed, selected=passing[0],
                independent=score(scalar(library, "policy_0"), expected))


def evaluate(binary, directory, source):
    release = RELEASES[0]
    old_library, files, api = build_upstream(source, release, directory)
    header = directory / "approved.h"
    header.write_bytes((files / "lz4.h").read_bytes())
    digest = sha256(old_library.read_bytes()).hexdigest()
    reference = scalar(api)
    expected = expected_cases(reference)
    graph = directory / "ring-buffer.spg.json"
    edit, implementations, entry = prepare(binary, graph, reference)
    original = graph.read_bytes()
    plain, _ = request(binary, graph, "apply", dict(revision=1, edits=[edit]), success=False)
    issue, = plain["diagnostics"]
    if issue["code"] != "ambiguous_synthesis" or issue["call_synthesis"]["passing"] != implementations:
        raise ValueError("the ordinary saved cases should leave all candidates open", plain)
    if graph.read_bytes() != original:
        raise ValueError("the unresolved choice changed the committed graph")

    output = library_name("released")
    oracle = dict(file=old_library.name, header=header.name, sha256=digest, export=entry)
    delivery = dict(revision=1, edits=[dict(edit, native_oracle=oracle)], artifact="dylib", output=output)
    start = perf_counter()
    deployed, size = request(binary, graph, "deliver", delivery)
    duration = perf_counter() - start
    completion = deployed["completed_call"]
    use = completion["native_oracle"]
    if completion["callee"] != implementations[0] or use["library_sha256"] != digest:
        raise ValueError("the matched candidate or archived library differs", deployed)
    if [case["remaining"] for case in use["observations"]] != [2, 1]:
        raise ValueError("both independent decisions should require an observation", use)
    state = json.loads(graph.read_bytes())
    observations = []
    for item in use["observations"]:
        node = state["nodes"][str(item["requirement"])]
        if node["targets"] != [entry] or not node["retained"] or node["expected_result"] != reference(*node["inputs"]):
            raise ValueError("an observation was not retained under the public entry", node)
        observations.append(dict(inputs=node["inputs"], expected=node["expected_result"], **item))
    independent = score(scalar(ctypes.CDLL(str(directory / output))), expected)
    controls = {arm: calibrate_source(directory, arm, reference, expected) for arm in ("rust", "cpp")}
    return dict(tag=release[0], upstream_commit=release[1], library_sha256=digest,
                header_sha256=sha256(header.read_bytes()).hexdigest(), delivery_bytes=size,
                delivery_seconds=duration, candidates=len(implementations), initial_examples=len(SAVED),
                observations=observations, independent=independent, controls=controls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lz4", type=Path, help="the upstream v1.9.4 checkout")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("provide at least one repetition")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-lz4-ring-selection-") as directory:
        root = Path(directory).resolve()
        trials = []
        for attempt in range(args.repeats):
            work = root / str(attempt)
            work.mkdir()
            trials.append(evaluate(binary, work, args.lz4.resolve()))
    print(json.dumps(dict(processor_sha256=sha256(binary.read_bytes()).hexdigest(), trials=trials,
                          median_delivery_seconds=median(trial["delivery_seconds"] for trial in trials)),
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
