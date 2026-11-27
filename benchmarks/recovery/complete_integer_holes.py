"""Complete integer holes from an approved pure function and grade native outputs."""
from argparse import ArgumentParser
from ctypes import CDLL, c_int8, c_int32
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
from platform import machine, system
from random import Random
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.migration.api_migration import GraphEdits
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


UTF8PROC = "8ca6144c85c165987cb1c5d8395c7314e13d4cd7"


def invoke(binary, path, tool, args, error=None):
    envelope, body = call(binary, path, tool, args)
    if error is None:
        assert not envelope["isError"], body
    else:
        assert envelope["isError"] and body["diagnostics"][0]["code"] == error, body
    return body


def block(edit, *statements):
    return edit.node("block", statements=list(statements))


def assign_when(edit, condition, binding, value, *, invert=False):
    assignment = block(edit, edit.node("set", binding=binding, value=value))
    empty = block(edit)
    yes, no = (empty, assignment) if invert else (assignment, empty)
    return edit.node("if", condition=condition, then_block=yes, else_block=no)


def arithmetic(edit, arg, holes=None, *, incompatible=False):
    constants = (-13, 25, 4, 9, 3, 7)
    original = holes is None
    if original:
        lower, upper, below, above, slope, bias = (edit.integer(i) for i in constants)
        low = edit.binary("less_than", edit.read(arg), lower)
        high = edit.binary("less_than", upper, edit.read(arg))
        value = edit.binary("multiply", edit.read(arg), slope)
    else:
        holes.extend(edit.node("hole", ty="i32") for _ in constants)
        lower, upper, below, above, slope, bias = holes
        low = edit.binary("less_than", lower, edit.read(arg))
        high = edit.binary("less_than", edit.read(arg), upper)
        below = edit.binary("add", below, edit.integer(43))
        above = edit.binary("add", edit.binary("multiply", above, edit.integer(2)), edit.integer(1))
        shifted = edit.binary("add", edit.read(arg), edit.integer(2))
        value = edit.binary("multiply", slope, shifted)
        if incompatible:
            value = edit.binary("multiply", value, edit.integer(0))
    value = edit.binary("add", value, bias)
    result = edit.node("let", name="result", ty="i32", value=value)
    return block(edit, result, assign_when(edit, low, result, below, invert=not original),
                 assign_when(edit, high, result, above, invert=not original)), edit.read(result)


def intervals(edit, arg, holes):
    holes.extend(edit.node("hole", ty="i32") for _ in range(5))
    bounds = [edit.node("let", name=f"bound_{index}", ty="i32", value=hole)
              for index, hole in enumerate(holes)]
    result = edit.node("let", name="result", ty="i32", value=edit.integer(0))
    rules = []
    for value, low, high in ((1, None, bounds[0]), (2, bounds[1], bounds[2]),
                             (3, bounds[2], bounds[3]), (4, bounds[3], bounds[4])):
        is_below = edit.binary("less_than", edit.read(arg), edit.read(low) if low is not None else edit.integer(0))
        inside = assign_when(edit, is_below, result, edit.integer(value), invert=True)
        condition = edit.binary("less_than", edit.read(arg), edit.read(high))
        rules.append(edit.node("if", condition=condition, then_block=block(edit, inside), else_block=block(edit)))
    return block(edit, *bounds, result, *rules), edit.read(result)


def initialize(binary, root, profile, table, tracked):
    root.mkdir()
    graph = root / "program.spg.json"
    edit = GraphEdits()
    arg, = edit.parameters(("input",))
    first = edit.next_id
    if profile == "arithmetic":
        body, result = arithmetic(edit, arg)
        example = 7
    else:
        body = block(edit)
        result = edit.node("i32_table", index=edit.read(arg), values=table, default=0)
        example = table[0]
    function = edit.node("function", name="score", params=[arg], body=body, result=result, returns="i32")
    export = edit.node("c_export", symbol="score", arity=1, function=function)
    edit.node("module", name="classification", functions=[function], exports=[function])
    edit.node("requirement", targets=[export], retained=True, statement="Keep the public example at zero",
              inputs=[0], expected_result=example)
    edit.commit(binary, graph)
    if tracked:
        subprocess.run([binary, "track-ids", graph], check=True, capture_output=True, timeout=30)
    git(root, "init", "--quiet")
    git(root, "add", graph.name)
    git(root, "commit", "--quiet", "-m", "Approve the original results")
    commit = git(root, "rev-parse", "HEAD").stdout.strip()
    return graph, arg, function, range(first, function), commit


def prepare_template(binary, graph, profile, initial, *, incompatible=False):
    _, arg, function, old_body, commit = initial
    start = json.loads(graph.read_bytes())
    edit = GraphEdits(start["revision"], start["next_id"])
    holes = []
    if profile == "arithmetic":
        body, result = arithmetic(edit, arg, holes, incompatible=incompatible)
        minimum, maximum = -1024, 1024
    else:
        body, result = intervals(edit, arg, holes)
        minimum, maximum = 0, 256
    edit.requests.append(dict(op="replace", id=function, node=dict(
        start["nodes"][str(function)], body=body, result=result)))
    edit.requests.extend(dict(op="remove", id=identifier) for identifier in old_body)
    result = invoke(binary, graph, "apply", dict(revision=start["revision"], edits=edit.requests[1:]))
    return dict(revision=result["revision"], edits=[dict(op="complete_integer_holes", function=function,
                holes=holes, min=minimum, max=maximum, reference_commit=commit)])


def grade_library(output, oracle, regression_input):
    native = CDLL(str(output)).score
    native.argtypes, native.restype = [c_int32], c_int32
    points = [*range(-1024,1025), -(1<<31), (1<<31)-1]
    random = Random(3559)
    points.extend(random.randrange(-(1<<31),1<<31) for _ in range(10_000))
    assert all(native(value) == oracle(value) for value in points)
    assert native(regression_input) == oracle(regression_input)
    return len(points)


def trial(binary, root, profile, table, *, tracked, control=False):
    initial = initialize(binary, root, profile, table, tracked)
    graph = initial[0]
    request = prepare_template(binary, graph, profile, initial)
    saved = graph.read_bytes()
    spec, = request["edits"]
    if control:
        for overlay, code in (({"holes":[spec["holes"][0]]*2},"invalid_integer_holes"),
                              ({"holes":[spec["function"]]},"invalid_integer_holes"),
                              ({"holes":spec["holes"][:-1]},"integer_holes_unsupported"),
                              ({"min":1,"max":0},"invalid_integer_holes"),
                              ({"min":0,"max":0},"integer_holes_incompatible")):
            invoke(binary, graph, "apply", dict(request, edits=[dict(spec, **overlay)]), error=code)
            assert graph.read_bytes() == saved
    started = perf_counter()
    response = invoke(binary, graph, "apply", request)
    elapsed = (perf_counter() - started)*1000
    completed = response["completed_integer_holes"]
    values = [item["value"] for item in completed["assignments"]]
    assert [item["hole"] for item in completed["assignments"]] == spec["holes"]
    assert completed["function"] == spec["function"] and completed["reference_commit"] == spec["reference_commit"]
    assert completed["requirement"] in response["verified_result_equivalence"]
    document = json.loads(graph.read_bytes())
    assert document["revision"] == request["revision"] + 1
    assert all(document["nodes"][str(edit["hole"])] == {"kind":"i32","value":edit["value"]}
               for edit in completed["assignments"])
    if profile == "arithmetic":
        assert values == [-14,26,-39,4,3,1]
        def oracle(value):
            return 4 if value < -13 else 9 if value > 25 else value*3+7
        regression_input = -14
    else:
        assert values == [128,192,224,240,248]
        def oracle(value):
            return table[value] if 0 <= value < len(table) else 0
        regression_input = 127
    output = graph.with_name(library_name("score"))
    invoke(binary, graph, "build", {"artifact":"dylib","output":output.name})
    count = grade_library(output, oracle, regression_input)
    after = graph.read_bytes()
    if control:
        wrong = dict(revision=document["revision"], verify=True, edits=[dict(op="replace", id=spec["holes"][0],
                     node=dict(kind="i32",value=values[0]-1))])
        issue = invoke(binary, graph, "apply", wrong, error="result_equivalence_failed")
        assert issue["diagnostics"][0]["result_equivalence"]["inputs"] == [regression_input]
        assert graph.read_bytes() == after
    return dict(tracked=tracked, elapsed_ms=elapsed, counterexamples=completed["counterexamples"],
                assignments=values, native_cases=count, kept_future_contract=control)


def native_table(repository, root):
    commit = git(repository, "rev-parse", "HEAD").stdout.strip()
    if commit != UTF8PROC:
        raise ValueError(f"use a checkout of {UTF8PROC}")
    output = root / library_name("upstream")
    subprocess.run(["clang", "-std=c11", "-O2", *SHARED_COMPILER_OPTIONS, repository/"utf8proc.c", "-o", output],
                   check=True, capture_output=True, timeout=60)
    return list((c_int8*256).in_dll(CDLL(str(output)), "utf8proc_utf8class"))


def source_controls(root, table):
    def oracle(value):
        return table[value] if 0 <= value < len(table) else 0

    results = {}
    for language in ("rust", "cpp"):
        body = []
        lower = 0
        for value, entries in groupby(table):
            upper = lower + len(list(entries))
            if value:
                body.append((lower, upper, value))
            lower = upper
        output = root / library_name(language)
        if language == "rust":
            code = '#[unsafe(no_mangle)] pub extern "C" fn score(input: i32) -> i32 {\n'
            code += "".join(f"    if input >= {low} && input < {high} {{ return {value}; }}\n"
                            for low, high, value in body)
            code += "    0\n}\n"
            source = root / "score.rs"
            command = ["rustc","--edition=2024","--crate-type","cdylib","-O",source,"-o",output]
        else:
            code = '#include <cstdint>\nextern "C" std::int32_t score(std::int32_t input) {\n'
            code += "".join(f"    if (input >= {low} && input < {high}) return {value};\n"
                            for low, high, value in body)
            code += "    return 0;\n}\n"
            source = root / "score.cpp"
            command = ["clang++","-std=c++17","-O2",*SHARED_COMPILER_OPTIONS,source,"-o",output]
        source.write_text(code)
        result = subprocess.run(command, capture_output=True, timeout=60)
        if result.returncode:
            raise ValueError(result.stderr.decode(errors="replace"))
        results[language] = dict(runs=body, native_cases=grade_library(output, oracle, 127))
    return results


def reject_template(binary, root):
    initial = initialize(binary, root, "arithmetic", None, False)
    graph = initial[0]
    request = prepare_template(binary, graph, "arithmetic", initial, incompatible=True)
    saved = graph.read_bytes()
    refusal = invoke(binary, graph, "apply", request, error="integer_holes_incompatible")
    assert graph.read_bytes() == saved
    return refusal["diagnostics"][0]["code"]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("utf8proc", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    binary = args.binary.resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        table = native_table(args.utf8proc.resolve(), root)
        cases = {profile: [trial(binary, root/f"{profile}-{i}", profile, table,
                                 tracked=bool(i%2), control=i==0)
                           for i in range(args.repetitions)] for profile in ("arithmetic","utf8proc")}
        incompatible = reject_template(binary, root/"incompatible")
        controls = source_controls(root, table)
    runs = [(key, len(list(values))) for key, values in groupby(table)]
    print(json.dumps(dict(host=f"{system()} {machine()}", utf8proc= UTF8PROC,
                          binary_sha256=sha256(binary.read_bytes()).hexdigest(), cases=cases,
                          source_table_runs=runs, source_controls=controls, incompatible=incompatible),indent=2))


if __name__ == "__main__":
    main()
