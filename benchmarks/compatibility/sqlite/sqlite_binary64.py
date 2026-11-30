"""Verify binary64 across SQLite's scoped statement and the generated C ABI."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from struct import pack, unpack
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.sqlite.sqlite_prepare_scope import NEW, checkout
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call


FIXTURE = Path(__file__).with_name("sqlite_binary64_fixture.c")
CASES = {
    "read_scaled": [
        ((0, 10.0, -18.0), 12.75),
        ((1, 2.0, -18.0), -6.0),
        ((2, 2.0, -18.0), -18.0),
        ((3, 2.0, -18.0), -18.0),
    ],
    "echo_real": [
        ((-0.0,), -0.0), ((0.0,), 0.0), ((2.0 ** -1074,), 2.0 ** -1074),
        ((float("inf"),), float("inf")),
        ((unpack(">d", bytes.fromhex("7ff8000000000042"))[0],),
         unpack(">d", bytes.fromhex("7ff8000000000042"))[0]),
    ],
    "equal_real": [
        ((-0.0, 0.0), 1),
        ((float("nan"), float("nan")), 0),
        ((1.25, 1.25), 1),
        ((1.25, 1.5), 0),
    ],
}


def real_bits(number):
    return str(int.from_bytes(pack(">d", number), "big"))


def saved(number):
    return {"f64": {"bits": real_bits(number)}} if isinstance(number, float) else number


def example_input(number):
    if isinstance(number, float) and isfinite(number):
        return {"f64": {"decimal": repr(number)}}
    return saved(number)


def prepare(root, archive_directory):
    upstream = checkout(archive_directory, root / NEW, NEW)
    objects = []
    for source in (upstream, FIXTURE):
        output = root / (source.stem + ".o")
        command(["clang", "-std=gnu17", "-DSQLITE_OMIT_LOAD_EXTENSION", "-O2", "-fPIC", "-fvisibility=hidden",
                 "-I", upstream.parent, "-c", source, "-o", output], root)
        objects.append(output)
    archive = root / "measurement.a"
    command(["ar", "rcs", archive, *objects], root)
    return archive.rename(root / (sha256(archive.read_bytes()).hexdigest() + ".a"))


def declare_measurement(edits, archive):
    dependency = edits.node("native_archive", name="sqlite", sha256=archive.stem)
    database = edits.node("c_resource", c_tag="sqlite3", acquire="open_measurements",
                          release="sqlite3_close", release_returns="i32",
                          archive={"dependency": dependency})
    statement = edits.node(
        "c_resource", c_tag="sqlite3_stmt", acquire="prepare_measurement", acquire_params=["i32"],
        acquire_borrow={"resource": database, "argument": 0},
        release="sqlite3_finalize", release_returns="i32", archive={"dependency": dependency},
    )
    imports = {}
    for symbol, parameters, output in (
        ("sqlite3_step", [], "i32"),
        ("sqlite3_column_type", ["i32"], "i32"),
        ("sqlite3_column_double", ["i32"], "f64"),
    ):
        imports[symbol] = edits.node(
            "c_import", symbol=symbol, signature={"params": parameters, "returns": output},
            borrow={"resource": statement, "argument": 0},
        )

    slot, scale, fallback = [
        edits.node("parameter", name=name, ty=ty)
        for name, ty in (("slot", "i32"), ("scale", "f64"), ("fallback", "f64"))
    ]
    result = edits.node("let", name="reading", ty="f64", value=edits.read(fallback))
    db_scope = edits.node("with_c_resource", resource=database, body=0,
                          on_unavailable=edits.node("block", statements=[]))
    read_scope = edits.node("with_c_resource", resource=statement, acquire_scope=db_scope,
                            args=[edits.read(slot)], body=0, on_unavailable=edits.node("block", statements=[]))
    step = edits.node("unsafe_c_call", scope=read_scope, args=[], **{"import": imports["sqlite3_step"]})
    type_of = edits.node("unsafe_c_call", scope=read_scope, args=[edits.integer(0)],
                         **{"import": imports["sqlite3_column_type"]})
    value = edits.node("unsafe_c_call", scope=read_scope, args=[edits.integer(0)],
                       **{"import": imports["sqlite3_column_double"]})
    product = edits.binary("f64_multiply", value, edits.read(scale))
    calibrated = edits.binary("f64_add", product, edits.node("f64", value={"decimal": "0.25"}))
    real_or_fallback = edits.node(
        "if_value", condition=edits.binary("equal", type_of, edits.integer(2)),
        when_true=calibrated, when_false=edits.read(fallback), returns="f64",
    )
    present_or_fallback = edits.node(
        "if_value", condition=edits.binary("equal", step, edits.integer(100)),
        when_true=real_or_fallback, when_false=edits.read(fallback), returns="f64",
    )
    set_result = edits.node("set", binding=result, value=present_or_fallback)
    edits.requests[read_scope]["node"]["body"] = edits.node("block", statements=[set_result])
    edits.requests[db_scope]["node"]["body"] = edits.node("block", statements=[read_scope])
    body = edits.node("block", statements=[result, db_scope])
    function = edits.node("function", name="read_scaled", params=[slot, scale, fallback],
                          returns="f64", result=edits.read(result), body=body)
    return function, product


def construct(binary, graph, archive):
    edits = GraphEdits()
    measurement, product = declare_measurement(edits, archive)
    left = edits.node("parameter", name="left", ty="f64")
    right = edits.node("parameter", name="right", ty="f64")
    single = edits.node("parameter", name="value", ty="f64")
    echo = edits.node("function", name="echo_real", params=[single], returns="f64",
                      body=edits.node("block", statements=[]), result=edits.read(single))
    comparison = edits.node(
        "if_value", condition=edits.binary("f64_equal", edits.read(left), edits.read(right)),
        when_true=edits.integer(1), when_false=edits.integer(0), returns="i32",
    )
    equal = edits.function("equal_real", [left, right], comparison)
    functions = [measurement, echo, equal]
    edits.node("module", name="measurements", functions=functions, exports=functions)
    for name, function, params, returns in (
        ("read_scaled", measurement, ["i32", "f64", "f64"], "f64"),
        ("echo_real", echo, ["f64"], "f64"),
        ("equal_real", equal, ["f64", "f64"], "i32"),
    ):
        export = edits.node("c_export", symbol=name, function=function,
                            signature={"params": params, "returns": returns})
        for inputs, expected in CASES[name]:
            edits.node("requirement", targets=[export], statement="Preserve the measured result",
                       retained=True, inputs=[example_input(arg) for arg in inputs], expected_result=saved(expected))
    edits.commit(binary, graph)
    return product, dict(edits.requests[product]["node"], op="f64_add")


def read_library(path):
    library = ctypes.CDLL(str(path))
    results = {}
    for name, cases in CASES.items():
        function = getattr(library, name)
        function.argtypes = tuple(ctypes.c_double if isinstance(arg, float) else ctypes.c_int32
                                  for arg in cases[0][0])
        function.restype = ctypes.c_double if isinstance(cases[0][1], float) else ctypes.c_int32
        results[name] = [saved(function(*args)) for args, _ in cases]
        if results[name] != [saved(expected) for _, expected in cases]:
            raise ValueError(f"C ABI result mismatch: {name}: {results[name]!r}")
    return results


def compare(binary, sources, work):
    archive = prepare(work, sources)
    graph = work / "measurements.spg.json"
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(work)}):
        change, wrong = construct(binary, graph, archive)
        original = graph.read_bytes()
        constants = [node for node in json.loads(original)["nodes"].values() if node["kind"] == "f64"]
        if [node["value"] for node in constants] != [{"bits": real_bits(0.25)}]:
            raise ValueError(f"the stored literal is not in canonical bit form: {constants!r}")
        output = library_name("measurements")
        base = dict(revision=1, artifact="dylib", output=output, receipt="summary")
        reply, rejected = call(binary, graph, "deliver", dict(base, edits=[
            {"op": "replace", "id": change, "node": wrong},
        ]))
        codes = [item["code"] for item in rejected.get("diagnostics", ())]
        if (not reply["isError"] or "function_example_failed" not in codes
                or graph.read_bytes() != original or (work / output).exists()):
            raise ValueError(f"the changed formula was not rejected: {rejected!r}")
        reply, issued = call(binary, graph, "deliver", dict(base, edits=[]))
        if reply["isError"] or issued["verified_requirements_count"] != sum(map(len, CASES.values())):
            raise ValueError(issued)
        for artifact, filename in (("c_header", "generated.h"), ("c_import_header", "imports.h")):
            reply, header = call(binary, graph, "build", dict(artifact=artifact, output=filename))
            if reply["isError"]:
                raise ValueError(header)
        probe = work / "abi.c"
        probe.write_text(
            '#include "sqlite3.h"\n#include "imports.h"\n#include "generated.h"\n'
            '_Static_assert(_Generic(&read_scaled, double (*)(int32_t,double,double): 1, default: 0),'
            ' "the exported signature must use C double");\n',
        )
        command(["clang", "-std=c17", "-fsyntax-only", "-Werror", "-I", work / NEW, probe], work)
        return {
            "verified": issued["verified_requirements_count"],
            "c_abi": read_library(work / output),
            "changed_formula": codes,
            "archive_sha256": archive.stem,
        }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sqlite-sources", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-binary64-") as directory:
        print(json.dumps(compare(args.binary.resolve(), args.sqlite_sources.resolve(), Path(directory)), indent=2))


if __name__ == "__main__":
    main()
