"""Derive a bounded, synchronous C call from a published SPG signature."""

from hashlib import sha256
from itertools import combinations
import json
import re

from benchmarks.support import call

READ = "byte_view"
WRITE = "byte_output"
NATIVE = {"i32":"int32_t", "size":"size_t"}
SPAN = {READ:"mz_read_span", WRITE:"mz_write_span"}
ABI = {READ:"const_u8_bytes", WRITE:"mutable_u8_bytes", "i32":"i32", "size":"size"}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def binding(compiler, graph, name):
    if not NAME.fullmatch(name):
        raise ValueError("the export name must be a C identifier")
    raw = graph.read_bytes()
    # The compiler is the authority for the transitive effects of the call.
    reply, overview = call(compiler, graph, "overview", dict(
        view="public_api", names=[name], include_file_effects=True))
    if graph.read_bytes() != raw:
        raise ValueError("the graph changed during signature inspection")
    if reply["isError"] or len(overview["functions"]) != 1:
        raise ValueError("select one exported SPG function")
    function, = overview["functions"]
    if function["file_effects"] or function["returns"] not in NATIVE:
        raise ValueError("the consumer needs an owned result and no external, file or stream effect")
    parameters = function.get("parameters")
    if not isinstance(parameters,list) or not parameters:
        raise ValueError("the compiler must provide the complete parameter list")
    names = [parameter["name"] for parameter in parameters]
    if len(names) != len(set(names)):
        raise ValueError("loan parameter names must be unique")
    nodes = json.loads(raw)["nodes"]
    target = nodes[str(function["id"])]
    ids = target["params"]
    if len(ids) != len(parameters):
        raise ValueError("the compiler must provide the complete parameter list")
    expected = [ABI.get(parameter["type"]) for parameter in parameters]
    export = [node for node in nodes.values() if node.get("kind") == "c_export"
              and node.get("symbol") == name and node.get("function") == function["id"]]
    signature = dict(params=expected, returns=function["returns"])
    if len(export) != 1 or export[0] != dict(
            kind="c_export", symbol=name, function=function["id"], signature=signature):
        raise ValueError("select the C export with the supported direct signature")
    return dict(graph_sha256=sha256(raw).hexdigest(), function=function["id"], parameters=[
        dict(id=identifier, **parameter) for identifier, parameter in zip(ids,parameters,strict=True)],
        signature=signature, file_effects=function["file_effects"])


def generate(compiler, graph, output, name, bounds):
    contract = binding(compiler, graph, name)
    fields = []
    checks = []
    arguments = []
    view_names = {}
    for argument in contract["parameters"]:
        key, ty = argument["name"], argument["type"]
        if not NAME.fullmatch(key) or ty not in ABI:
            raise ValueError("unsupported loan argument")
        field = f"arg_{key}"
        value = f"args->{field}"
        if ty in SPAN:
            limit = bounds.get(key)
            if type(limit) is not int or not 0 <= limit <= (1 << 64) - 1:
                raise ValueError(f"declare the maximum byte count of {key}")
            fields.append(f"struct {SPAN[ty]} {field};")
            checks.append(f"mz_span_fits({value}.ptr, {value}.size, UINT64_C({limit}))")
            arguments.extend((f"{value}.ptr", f"{value}.size"))
            view_names[key] = (value,ty)
        else:
            fields.append(f"{NATIVE[ty]} {field};")
            arguments.append(value)
    if set(view_names) != set(bounds):
        raise ValueError("use limits for exactly the borrowed spans in the current signature")
    for (a, a_ty), (b, b_ty) in combinations(view_names.values(), 2):
        if a_ty == WRITE or b_ty == WRITE:
            checks.append(f"mz_spans_disjoint({a}.ptr, {a}.size, {b}.ptr, {b}.size)")
    if not checks:
        raise ValueError("a loan must include a borrowed span")
    indentation = "\n    "
    check = " ||\n        ".join("!" + expression for expression in checks)
    returns = NATIVE[contract["signature"]["returns"]]
    output.write_text(f"""/* Generated from SPG {contract['graph_sha256']}, function {contract['function']}. */
#pragma once
#include "loan_ranges.h"

struct mz_args_{name} {{
    {indentation.join(fields)}
}};

static inline bool mz_loan_{name}(const struct mz_args_{name} *args, {returns} *result) {{
    if ({check}) return false;
    *result = {name}({', '.join(arguments)});
    return true;
}}
""")
    return dict(binding=contract, fields=len(fields), checks=len(checks))
