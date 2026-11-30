"""Read GTFS coordinates through a C++ decimal parser and an SPG ABI adapter."""

from argparse import ArgumentParser
import csv
import ctypes
import json
from pathlib import Path
from struct import pack
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call


def emit(binary, directory):
    graph = directory / "parse.spg.json"
    edits = GraphEdits()
    reading = edits.node("record_field", name="reading", ty="f64")
    width = edits.node("record_field", name="width", ty="size")
    record = edits.node("record_type", name="parsed", fields=[reading, width])
    result = {"record": record, "returned": reading, "lengths": [{"parameter": 0, "field": width}]}
    signature = {"params": ["const_char_bytes"], "returns": "f64"}
    parser = edits.node("c_import", symbol="parse_decimal_prefix", signature=signature, result=result)
    source = edits.node("parameter", name="data", ty="byte_view")
    parse = edits.node("unsafe_c_call", args=[edits.read(source)], **{"import": parser})
    observation = edits.node("let", ty={"record": record}, name="measurement", value=parse)
    seen = edits.node("record_get", value=edits.read(observation), field=width)
    capacity = edits.node("view_len", view=edits.read(source))
    error = edits.node("record_value", record=record, fields=[
        {"field": reading, "value": edits.node("f64", value={"decimal": "0"})},
        {"field": width, "value": edits.node("size", value=0)},
    ])
    select = edits.node("if_value", condition=edits.binary("size_equal", seen, capacity),
                        when_true=edits.read(observation), when_false=error, returns={"record": record})
    block = edits.node("block", statements=[observation])
    entry = edits.node("function", name="coordinate", params=[source], returns={"record": record},
                       result=select, body=block)
    edits.node("module", name="coordinates", functions=[entry], exports=[entry])
    edits.node("c_export", symbol="parse_coordinate", function=entry, signature=signature, result=result)
    edits.commit(binary, graph)
    for kind, path in (("object", "contract.o"), ("c_header", "exports.h"), ("c_import_header", "imports.h")):
        reply, body = call(binary, graph, "build", {"artifact": kind, "output": path})
        if reply["isError"]:
            raise ValueError(body)


def measure(binary, source, directory):
    emit(binary, directory)
    adapter = directory / "standard.cpp"
    adapter.write_text(r'''#include "imports.h"
#include "exports.h"
#include <charconv>
#include <cmath>

double parse_decimal_prefix(const char* bytes, size_t* length) {
    const size_t capacity = *length;
    *length = 0;
    if (capacity == 0) return 0;
    double value{};
    const auto result = std::from_chars(bytes, bytes + capacity, value, std::chars_format::general);
    if (result.ec != std::errc{} || !std::isfinite(value)) return 0;
    *length = static_cast<size_t>(result.ptr - bytes);
    return value;
}
''')
    output = directory / library_name("coordinates")
    run(["clang++", "-std=c++17", "-Wall", "-Werror", "-O2", "-fPIC", "-shared",
         adapter, directory / "contract.o", "-o", output], check=True)
    library = ctypes.CDLL(str(output))
    convert = library.parse_coordinate
    convert.argtypes = ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t)
    convert.restype = ctypes.c_double

    length = ctypes.c_size_t()
    count = 0
    with source.open(newline="", encoding="utf-8-sig") as data:
        for row in csv.DictReader(data, strict=True):
            for column in ("shape_pt_lat", "shape_pt_lon"):
                expected = row[column].encode("ascii")
                length.value = len(expected)
                actual = convert(expected, ctypes.byref(length))
                if length.value != len(expected) or pack(">d", actual) != pack(">d", float(expected)):
                    raise ValueError(f"misread {column}: {expected!r}")
                count += 1
    rejected = [b"", b"nan", b"inf", b"1e9999", b"1.3x", b"8\x000.3", b" 1.5"]
    for raw in rejected:
        length.value = len(raw)
        actual = convert(raw, ctypes.byref(length))
        if length.value != 0 or pack(">d", actual) != pack(">d", 0.0):
            raise ValueError(f"accepted {raw!r}")
    return {"source_fields_compared": count, "invalid_fields_rejected": len(rejected)}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--shapes", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-decimal-") as root:
        print(json.dumps(measure(args.binary.resolve(), args.shapes.resolve(), Path(root)), indent=2))


if __name__ == "__main__":
    main()
