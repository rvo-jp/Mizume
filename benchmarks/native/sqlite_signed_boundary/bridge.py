"""Verify the experimental signed graph/C boundary and signed comparison."""
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys

from benchmarks.native.native_format import DYNAMIC_RPATH, library_name
from benchmarks.support import GraphEdits, call

VALUES = (-(1 << 63), -((1 << 53) + 1), -854, -800, -1, 0, 1,
          8_900_502_680, 10_388_978_646, (1 << 53) + 1, (1 << 63) - 1)

def expect(binary, graph, tool, arguments):
    reply, result = call(binary, graph, tool, arguments)
    assert not reply["isError"], result
    return result

def build(binary, root, pin):
    graph = root / "bridge.spg.json"
    e = GraphEdits()
    n = e.node
    archive = n("native_archive", name="ledger", sha256=pin)
    bind = n("c_import", symbol="mz_ledger_bind_echo",
             signature={"params": ["i64"], "returns": "i64"}, archive={"dependency": archive})
    amount = n("parameter", name="amount", ty="i64")
    echo = n("unsafe_c_call", **{"import": bind}, args=[e.read(amount)])
    echo_fn = n("function", name="integer_echo", params=[amount], returns="i64", result=echo,
                body=n("block", statements=[]))
    echo_export = n("c_export", symbol="integer_echo", function=echo_fn,
                    signature={"params": ["i64"], "returns": "i64"})

    left = n("parameter", name="left", ty="i64")
    right = n("parameter", name="right", ty="i64")
    less = e.binary("i64_less_than", e.read(left), e.read(right))
    equal = e.binary("i64_equal", e.read(left), e.read(right))
    greater_or_equal = n("if_value", condition=equal, returns="i32",
                         when_true=e.integer(0), when_false=e.integer(1))
    order = n("if_value", condition=less, returns="i32",
              when_true=e.integer(-1), when_false=greater_or_equal)
    order_fn = n("function", name="integer_order", params=[left, right], returns="i32", result=order,
                 body=n("block", statements=[]))
    order_export = n("c_export", symbol="integer_order", function=order_fn,
                     signature={"params": ["i64", "i64"], "returns": "i32"})

    minimum = n("i64", value=str(VALUES[0]))
    minimum_fn = n("function", name="integer_minimum", params=[], returns="i64", result=minimum,
                   body=n("block", statements=[]))
    minimum_export = n("c_export", symbol="integer_minimum", function=minimum_fn,
                       signature={"params": [], "returns": "i64"})

    functions = [echo_fn, order_fn, minimum_fn]
    n("module", name="sqlite_signed_boundary", functions=functions, exports=functions)

    def signed(number):
        return {"i64": str(number)}

    def retained(export, inputs, expected, statement):
        n("requirement", targets=[export], retained=True, inputs=inputs,
          expected_result=expected, statement=statement)
    for value in VALUES:
        retained(echo_export, [signed(value)], signed(value), "SQLite bind and read preserve signed value")
    for left_value, right_value in [(min(VALUES), max(VALUES)), (-854, -800), (0, 0), (1, -1)]:
        result = (left_value > right_value) - (left_value < right_value)
        retained(order_export, [signed(left_value), signed(right_value)], result, "Compare signed values")
    retained(minimum_export, [], signed(min(VALUES)), "Read the signed minimum literal across C")
    receipt = expect(binary, graph, "deliver", {
        "revision": 0, "edits": e.requests[1:], "artifact": "dylib",
        "output": library_name("libbridge"), "receipt": "summary",
    })
    expect(binary, graph, "build", {"artifact": "c_header", "output": "bridge.h"})
    return receipt

def rejected_wire(binary, directory):
    graph = directory / "invalid.spg.json"
    values = [0, 9007199254740993, "01", "-0", "+1", "9223372036854775808", "-9223372036854775809"]
    for value in values:
        reply, result = call(binary, graph, "apply", {
            "revision": 0, "edits": [{"op": "insert", "node": {"kind": "i64", "value": value}}],
        })
        assert reply["isError"] and not graph.exists(), (value, result)
    return len(values)

def verify_packing(binary, directory):
    graph = directory / "pack.spg.json"
    e = GraphEdits()
    n = e.node
    left = n("parameter", name="left", ty="i64")
    right = n("parameter", name="right", ty="i64")
    origin = n("function", name="select_left", params=[left, right], returns="i64",
               result=e.read(left), body=n("block", statements=[]))
    n("module", name="legacy", functions=[origin], exports=[origin])
    n("requirement", statement="Keep a signed endpoint through parameter packing",
      targets=[origin], retained=True, inputs=[{"i64": str(min(VALUES))}, {"i64": str(max(VALUES))}],
      expected_result={"i64": str(min(VALUES))})
    first = expect(binary, graph, "apply", {"revision": 0, "edits": e.requests[1:], "verify": True})

    updates = GraphEdits(first["revision"], e.next_id)
    fields = [updates.node("record_field", name=name, ty="i64") for name in ("left", "right")]
    pair = updates.node("record_type", name="RangeEndpoints", fields=fields)
    updates.requests.append({
        "op": "pack_parameters", "function": {"module": "legacy", "name": "select_left"},
        "variant": "select_left_packed", "name": "endpoints", "inherit_examples": True,
        "caller_modules": [],
        "pack": {"start": 0, "record": pair, "fields": fields},
    })
    receipt = expect(binary, graph, "apply", {
        "revision": first["revision"], "edits": updates.requests[1:], "verify": True,
    })
    packed, = receipt["refactorings"]
    assert packed["inherited_examples"] == 1, receipt
    assert len(receipt["verified_requirements"]) == 2, receipt
    return packed["inherited_examples"]


def verify(directory, source):
    executable = directory / "host"
    subprocess.run(["clang", "-std=c17", "-Wall", "-Werror", "-I", directory, source,
                    "-L", directory, "-lbridge", DYNAMIC_RPATH, "-o", executable], check=True)
    cases = [(left, right) for left, right in product(VALUES, repeat=2)]
    probe = subprocess.run([executable], input="".join(f"{a} {b}\n" for a, b in cases),
                           capture_output=True, text=True, check=True)
    expected = [f"{a} {(a > b) - (a < b)}" for a, b in cases]
    assert probe.stdout.splitlines() == expected, (probe.stdout, probe.stderr)
    return len(cases)

if __name__ == "__main__":
    compiler, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    directory = root / "bridge"
    directory.mkdir()
    os.environ["MIZUME_NATIVE_ARCHIVES"] = str(root / "archives")
    receipt = build(compiler, directory, (root / "ledger.pin").read_text().strip())
    host_cases = verify(directory, root / "host.c")
    rejected_wire_cases = rejected_wire(compiler, directory)
    inherited_cases = verify_packing(compiler, directory)
    print(json.dumps({"receipt": receipt, "independent_host_cases": host_cases,
                      "rejected_wire_cases": rejected_wire_cases,
                      "inherited_signed_examples": inherited_cases}, indent=2))
