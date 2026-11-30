"""Assemble the gzip adapter graph with the exact, locally built archive."""
import gzip
import json
from pathlib import Path
import sys


def component(archive, numeric_dependency):
    nodes = {}

    def node(kind, **fields):
        identifier = len(nodes) + 1
        nodes[identifier] = dict(kind=kind, **fields)
        return identifier

    def read(binding):
        return node("read", binding=binding)

    def integer(value):
        return node("i32", value=value)

    def block(*statements):
        return node("block", statements=statements)

    source = node("parameter", name="source", ty="path")
    destination = node("parameter", name="destination", ty="path")
    offset = node("parameter", name="offset", ty="size")
    length = node("parameter", name="compressed_length", ty="size")
    capacity = node("parameter", name="capacity", ty="i32")
    extent = node("parameter", name="extent", ty="size")
    status = node("let", name="status", ty="i32", value=integer(65))
    scope = node("with_file_input", path=read(source), extent=extent, body=0)
    compressed = node("byte_buffer", name="compressed",
                      range=dict(input=scope, offset=read(offset), length=read(length)))
    output = node("byte_buffer", name="output")
    reserve = node("append_repeated_byte", buffer=output, value=integer(0), count=read(capacity))

    code = node("record_field", name="code", ty="i32")
    written = node("record_field", name="written", ty="size")
    result = node("record_type", name="decode_result", fields=[code, written])
    decoder = node(
        "c_import", symbol="mizume_inflate_directory", archive=archive,
        signature=dict(params=["const_u8_bytes", "mutable_u8_bytes"], returns="i32"),
        result=dict(record=result, returned=code, lengths=[dict(parameter=1, field=written)]),
    )
    decode = node(
        "unsafe_c_call", **{"import": decoder}, args=[
            node("buffer_view", buffer=compressed),
            node("buffer_view", buffer=output, writable=True),
        ],
    )
    outcome = node("let", name="outcome", ty={"record": result}, value=decode)
    code_value = node("record_get", value=read(outcome), field=code)
    save_status = node("set", binding=status, value=code_value)
    decoded = node("record_get", value=read(outcome), field=written)
    truncate = node("truncate_bytes", buffer=output, length=decoded)
    save = node("save_bytes", buffer=output, path=read(destination))
    condition = node("binary", op="equal", left=read(status), right=integer(0))
    success = node("if", condition=condition, then_block=block(truncate, save), else_block=block())
    nodes[scope]["body"] = block(compressed, output, reserve, outcome, save_status, success)
    entry = node("function", name="expand_directory", params=[source, destination, offset, length, capacity],
                 body=block(status, scope), result=read(status), returns="i32")
    node("command_line", entry=entry, help="Usage: expand-directory INPUT OUTPUT OFFSET LENGTH CAPACITY\n",
         parsers=[dict(parameter=parameter, function=2000, success=2001) for parameter in (offset, length)])
    node("requirement", targets=[entry], retained=True, statement="Bound the compressed range",
         file_read_limits=[dict(parameter=source, max_bytes=131072)])
    member = gzip.compress(b"ABC", mtime=0)
    cases = (
        ("An exact-sized output still checks the trailer", member, 3, "ABC", 0),
        ("An empty member fits an empty output", gzip.compress(b"", mtime=0), 0, "", 0),
        ("Reject one excess uncompressed byte", member, 2, "old", 65),
        ("Reject a suffix", member + b"x", 3, "old", 65),
        ("Reject a concatenated member", member + member, 6, "old", 65),
        ("Reject an incomplete trailer", member[:-1], 3, "old", 65),
        ("Reject the wrong CRC", member[:-8] + bytes([member[-8] ^ 1]) + member[-7:], 3, "old", 65),
        ("Reject the wrong size field", member[:-4] + bytes([member[-4] ^ 1]) + member[-3:], 3, "old", 65),
    )
    for label, encoded, limit, expected, exit_code in cases:
        contents = list(b"prefix" + encoded + b"unselected")
        node(
            "requirement", targets=[entry], retained=True, statement=label, exit_code=exit_code,
            argv=["input", "output", "6", str(len(encoded)), str(limit)],
            streams=dict(stdout="", stderr=""),
            files=dict(setup=dict(input=contents, output="old"),
                       expect=dict(input=contents, output=expected)),
        )
    return dict(format=1, dependencies=[numeric_dependency], entry=entry, nodes=nodes)


if __name__ == "__main__":
    _, archive, dependency, destination = sys.argv
    numeric = next(item for item in json.loads(Path(dependency).read_bytes())["dependencies"]
                   if item["module"] == "decimal")
    Path(destination).write_text(json.dumps(component(archive, numeric), indent=2) + "\n")
