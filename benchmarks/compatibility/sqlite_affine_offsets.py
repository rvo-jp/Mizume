"""Infer two SQLite byte-offset functions from observations of real database files."""

from argparse import ArgumentParser
from contextlib import closing
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from subprocess import run
import sys
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.literal_repair_replay import call


def controls(path, page_size):
    with closing(sqlite3.connect(path)) as con:
        con.execute(f"pragma page_size={page_size}")
        con.execute("create table data (key integer primary key, bytes blob not null)")
        con.executemany("insert into data values (?, ?)", (
            (page, bytes((page * 17 + pos * 11) & 255 for pos in range(501 + page % 123)))
            for page in range(1, 361)
        ))
        con.commit()
        assert con.execute("pragma integrity_check").fetchone() == ("ok",)
        rows = con.execute("select pageno,pgoffset,pgsize from dbstat order by pageno").fetchall()
    if len(rows) < 5 or any(size != page_size for _, _, size in rows):
        raise ValueError("SQLite did not use the expected page size")
    if len({page for page, _, _ in rows}) != len(rows):
        raise ValueError("dbstat page IDs must be unique")
    image = path.read_bytes()
    return {page: offset for page, offset, _ in rows}, image


def addition(function, inputs, expected):
    return dict(op="insert", node=dict(kind="requirement", statement="Keep an observed SQLite byte offset",
                                       targets=[function], inputs=inputs, expected_result=expected, retained=True))


def show_ambiguity(binary, graph, revision, pending, complete):
    before = graph.read_bytes()
    reply, result = call(binary, graph, "apply", dict(revision=revision, edits=[*pending, complete]))
    [diagnostic] = result["diagnostics"]
    if not reply["isError"] or diagnostic["code"] != "underdetermined_affine_expression" or graph.read_bytes() != before:
        raise ValueError(("the unresolved affine expression was committed", result))
    return diagnostic["affine_synthesis"]


def c_control(root, known):
    extension = ".so" if sys.platform == "linux" else ".dylib"
    compiler_flags = ["-shared", "-fPIC"] if sys.platform == "linux" else ["-dynamiclib"]
    source = root / "control.c"
    library = root / ("control" + extension)
    page_one, next_page, next_byte = known
    x_weight, y_weight = next_page - page_one, next_byte - page_one
    constant = page_one - x_weight
    source.write_text(f"""
#include <stdint.h>
int32_t page_byte_offset(int32_t page, int32_t displacement) {{
    uint32_t bits = (uint32_t)({constant}) + (uint32_t)page * (uint32_t)({x_weight})
                    + (uint32_t)displacement * (uint32_t)({y_weight});
    return (int32_t)bits;
}}
""")
    run(["clang", "-std=c17", "-Werror", "-O2", *compiler_flags, source, "-o", library],
        check=True, capture_output=True, timeout=30)
    return library


def offset_export(path):
    proc = ctypes.CDLL(str(path)).page_byte_offset
    proc.argtypes = [ctypes.c_int32, ctypes.c_int32]
    proc.restype = ctypes.c_int32
    return proc


def evaluate(binary, root, page_size):
    offsets, image = controls(root / "database.sqlite", page_size)

    def expected(page, displacement):
        if not 0 <= displacement < page_size:
            raise ValueError("the sample is outside the observed database page")
        return offsets[page] + displacement

    graph = root / "address.spg.json"
    e = GraphEdits()
    params = e.parameters(["page", "displacement"])
    hole = e.node("hole", ty="i32")
    function = e.function("page_byte_offset", params, hole)
    e.node("module", name="bytes", functions=[function], exports=[function])
    boundary = e.node("c_export", symbol="page_byte_offset", function=function, arity=2)
    for page in (1,3):
        e.node(**addition(function, [page,0], expected(page,0))["node"])
    e.node(**addition(boundary, [1,0], 0)["node"])
    e.commit(binary, graph)
    first = graph.read_bytes()
    complete = dict(op="complete_affine", function=function)

    invalid = addition(function, [1,0], expected(1,0) + 1)
    reply, failure = call(binary, graph, "apply", dict(revision=1, edits=[invalid,complete]))
    if (not reply["isError"] or failure["diagnostics"][0]["code"] != "inconsistent_affine_examples"
            or graph.read_bytes() != first):
        raise ValueError(("inconsistent examples need to be rejected", failure))
    approvals = []
    decisions = []
    for needed in (2,1):
        diagnostic = show_ambiguity(binary, graph, 1, approvals, complete)
        witness = diagnostic["witness"]
        if diagnostic["independent_inputs_needed"] != needed or len(set(witness["results"])) != 2:
            raise ValueError(diagnostic)
        answer = expected(*witness["inputs"])
        approvals.append(addition(function, witness["inputs"], answer))
        decisions.append(dict(witness, expected=answer, remaining=needed))

    extension = ".so" if sys.platform == "linux" else ".dylib"
    export = "offset" + extension
    published = checked(binary, graph, "deliver", dict(
        revision=1, output=export, artifact="dylib", edits=[*approvals, complete]))
    completion = published["completed_affine"]
    if (published["artifact"]["status"] != "published" or completion["hole"] != hole
            or completion["constant"] != -page_size or completion["coefficients"] != [page_size,1]
            or len(published["verified_requirements"]) != 5):
        raise ValueError(("affine result did not match the observed layout", published))
    native = offset_export(root / export)
    conventional = offset_export(c_control(root, (expected(1,0), expected(2,0), expected(1,1))))
    observations = 0
    inputs = ((page, pos) for page in offsets for pos in (0,1,page_size // 2,page_size - 1))
    for page, displacement in inputs:
        known = expected(page,displacement)
        actual, text = native(page,displacement), conventional(page,displacement)
        if actual != known or text != known or not 0 <= actual < len(image):
            raise ValueError((page, displacement, actual, text, known))
        observations += 1
    return dict(page_size=page_size, database_sha256=sha256(image).hexdigest(),
                pages=len(offsets), decisions=decisions, completion=completion,
                external_observations=observations, verified_requirements=5,
                structural_edits_to_construct=1, rejected_inconsistent_examples=True)


def reference_edits(root, graph, binary, page_size):
    e = GraphEdits()
    page, displacement = e.parameters(["page", "displacement"])
    zero_based = e.binary("subtract", e.read(page), e.integer(1))
    start = e.binary("multiply", zero_based, e.integer(page_size))
    result = e.binary("add", start, e.read(displacement))
    function = e.function("page_byte_offset", [page,displacement], result)
    caller_page, = e.parameters(["page"])
    delegation = e.node("call", function=function, args=[e.read(caller_page),e.integer(0)])
    caller = e.function("page_start", [caller_page], delegation)
    e.node("module", name="bytes", functions=[function,caller], exports=[function,caller])
    boundary = e.node("c_export", symbol="page_byte_offset", function=function, arity=2)
    e.node(**addition(caller, [3], 2*page_size)["node"])
    e.node(**addition(boundary, [1,0], 0)["node"])
    e.commit(binary, graph)
    git(root, "init", "--quiet")
    return function, displacement, boundary, result, checkpoint(graph, "Approve current page offsets")


def reference_case(binary, root, page_size):
    offsets, image = controls(root / "database.sqlite", page_size)
    graph = root / "address.spg.json"
    function, displacement, boundary, result, approved = reference_edits(root, graph, binary, page_size)
    initial = json.loads(graph.read_bytes())
    extension = ".so" if sys.platform == "linux" else ".dylib"
    filename = "offset" + extension
    complete = dict(op="complete_affine", function=function, reference_commit=approved)
    release = checked(binary, graph, "deliver", dict(revision=1, output=filename, artifact="dylib",
                                                     edits=[complete], preserve_from=approved))
    completion = release["completed_affine"]
    receipt = completion["reference"]
    if (release["artifact"]["status"] != "published" or receipt["commit"] != approved
            or receipt["generated_examples"] != 3 or completion["coefficients"] != [page_size,1]
            or completion["constant"] != -page_size
            or release["verified_result_equivalence"] != [receipt["requirement"]]):
        raise ValueError(("the approved implementation was not verified for all inputs", release))
    saved = graph.read_bytes()
    state = json.loads(saved)
    for key, node in initial["nodes"].items():
        if (node["kind"] in {"function","parameter","module","c_export","requirement"}
                and state["nodes"][key] != node):
            raise ValueError(("the replacement modified a declaration or existing condition", key))
    native = offset_export(root / filename)
    observations = 0
    for page, start in offsets.items():
        for delta in (0,1,page_size//2,page_size-1):
            actual = native(page, delta)
            if actual != start + delta or not 0 <= actual < len(image):
                raise ValueError((page, delta, actual))
            observations += 1

    # This proposed term is zero at the retained basis displacements 0 and 1.
    e = GraphEdits(state["revision"], state["next_id"])
    old_result = e.node(**state["nodes"][str(result)])
    adjust = e.binary("multiply", e.read(displacement),
                      e.binary("subtract", e.read(displacement), e.integer(1)))
    change = dict(op="replace", id=result, node=dict(kind="binary",op="add",left=old_result,right=adjust))
    name = "unproved" + extension
    reply, blocked = call(binary, graph, "deliver", dict(revision=release["revision"], output=name,
                          artifact="dylib", edits=[*e.requests[1:],change]))
    if not reply["isError"] or graph.read_bytes() != saved or (root / name).exists():
        raise ValueError(("a change that only preserves basis samples was published", blocked))
    proof = next(item for item in blocked["diagnostics"] if "result_equivalence" in item)
    return dict(page_size=page_size, prior_commit=approved, completion=completion, c_export=boundary,
                native_conditions=len(release["verified_requirements"]),
                external_observations=observations, rejected_later_change=proof["code"],
                counterexample=proof["result_equivalence"])


def nonlinear_reference(binary, root):
    graph = root / "nonlinear.spg.json"
    e = GraphEdits()
    arg, = e.parameters(["value"])
    function = e.function("squared", [arg], e.binary("multiply",e.read(arg),e.read(arg)))
    e.node("module", name="api", functions=[function], exports=[function])
    e.node("c_export", symbol="squared", function=function, arity=1)
    e.node(**addition(function, [1], 1)["node"])
    e.commit(binary,graph)
    git(root, "init", "--quiet")
    approved = checkpoint(graph, "Keep the square")
    state = graph.read_bytes()
    extension = ".so" if sys.platform == "linux" else ".dylib"
    filename = "square" + extension
    reply, blocked = call(binary, graph, "deliver", dict(revision=1, output=filename,
        artifact="dylib", edits=[dict(op="complete_affine", function=function, reference_commit=approved)]))
    [diagnostic] = blocked["diagnostics"]
    if (not reply["isError"] or diagnostic["code"] != "affine_reference_unproved"
            or graph.read_bytes() != state or (root / filename).exists()):
        raise ValueError(("a nonlinear reference must not be replaced", blocked))
    proof = diagnostic["result_equivalence"]
    if proof["status"] != "different":
        raise ValueError(("expected a concrete difference for the nonlinear reference", proof))
    return proof


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--reference", action="store_true", help="synthesize and prove from an approved implementation")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-affine-") as temporary:
        root = Path(temporary)
        sizes = []
        for size in (1024,4096):
            project = root / str(size)
            project.mkdir()
            measure = reference_case if args.reference else evaluate
            sizes.append(measure(args.binary.resolve(), project, size))
        report = dict(sqlite=sqlite3.sqlite_version,
                      processor_sha256=sha256(args.binary.read_bytes()).hexdigest(), cases=sizes)
        if args.reference:
            failed = root / "nonlinear"
            failed.mkdir()
            report["rejected_nonlinear_reference"] = nonlinear_reference(args.binary.resolve(), failed)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
