"""Publish one pure SPG export over the effective spans of an Arrow int32 batch."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from os import environ
from pathlib import Path
from subprocess import run
from unittest.mock import patch

from benchmarks.native.native_format import LINUX, library_name
from benchmarks.support import GraphEdits, call

MAX_ROWS = 65536
INVALID = (1 << 64) - 1
SEED = 2166136261
PRIME = 16777619
HERE = Path(__file__).resolve().parent
SIGNATURE = dict(params=["const_u8_bytes", "const_u8_bytes", "size", "size"], returns="size")


def digest(values):
    value = SEED
    for cell in values:
        value = ((value ^ int(cell is not None)) * PRIME) & 0xFFFFFFFF
        value = ((value ^ ((cell or 0) & 0xFFFFFFFF)) * PRIME) & 0xFFFFFFFF
    return (len(values) << 32) | value


def construct(compiler, graph, *, cell_pin=None):
    e = GraphEdits()
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def length(view):
        return n("view_len", view=r(view))

    def choose(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def assign(binding, value):
        return n("set", binding=binding, value=value)

    values, validity, rows, origin = (
        n("parameter", name=name, ty=ty)
        for name, ty in (("values", "byte_view"), ("validity", "byte_view"),
                         ("rows", "size"), ("bit_origin", "size"))
    )
    index = n("parameter", name="index", ty="size")
    no_bitmap = n("let", name="no_bitmap", ty="bool",
                  value=b("size_equal", length(validity), size(0)))
    current = n("let", name="digest", ty="i32", value=i(SEED - (1 << 32)))
    if cell_pin is None:
        symbol = "arrow_window_summary"
        value_offset = b("size_multiply", r(index), size(4))
        bit = n("let", name="bit", ty="size", value=b("size_add", r(index), r(origin)))
        byte_offset = b("size_shift_right", r(bit), size(3))
        byte = n("view_byte", view=r(validity), index=byte_offset)
        shift = b("bit_and", n("size_low_i32", value=r(bit)), i(7))
        flag = b("bit_and", b("logical_shift_right", byte, shift), i(1))
        present = b("or", r(no_bitmap), b("equal", flag, i(1)))
        tag = n("let", name="tag", ty="i32", value=i(0))
        word = n("let", name="word", ty="i32", value=i(0))
        read_value = n("view_u32_le", view=r(values), index=value_offset, on_short=0)
        steps = [bit, tag, word, choose(present, [assign(tag, i(1)), assign(word, read_value)])]
        tag_value, word_value = r(tag), r(word)
    else:
        symbol = "arrow_window_summary_cells"
        dependency = n("native_archive", name="Arrow per-cell getter", sha256=cell_pin)
        getter = n("c_import", symbol="mz_arrow_cell", signature=SIGNATURE,
                   archive={"dependency": dependency})
        read_cell = n("unsafe_c_call", args=[r(values), r(validity), r(origin), r(index)],
                      **{"import": getter})
        cell = n("let", name="cell", ty="size", value=read_cell)
        steps = [cell]
        tag_value = n("size_low_i32", value=b("size_shift_right", r(cell), size(32)))
        word_value = n("size_low_i32", value=r(cell))
    tagged = b("multiply", b("bit_xor", r(current), tag_value), i(PRIME))
    updated = b("multiply", b("bit_xor", tagged, word_value), i(PRIME))
    loop = n("for_range", index=index, start=size(0), end=r(rows),
             body=block(*steps, assign(current, updated)))

    supported_rows = b("size_less_than", r(rows), size(MAX_ROWS + 1))
    supported_origin = b("size_less_than", r(origin), size(8))
    value_length = b("size_equal", length(values), b("size_multiply", r(rows), size(4)))
    bitmap_width = b("size_shift_right", b("size_add", b("size_add", r(rows), r(origin)), size(7)), size(3))
    bitmap = b("and", b("size_less_than", size(0), r(rows)), b("size_equal", length(validity), bitmap_width))
    without_bitmap = b("and", r(no_bitmap), b("size_equal", r(origin), size(0)))
    shape = b("and", b("and", supported_rows, supported_origin),
              b("and", value_length, b("or", without_bitmap, bitmap)))

    result = n("let", name="result", ty="size", value=size(str(INVALID)))
    packed = b("size_add", b("size_multiply", r(rows), size(1 << 32)),
               n("size_from_u32", value=r(current)))
    entry = n("function", name=symbol, params=[values, validity, rows, origin],
              returns="size", result=r(result),
              body=block(result, no_bitmap, current, choose(shape, [loop, assign(result, packed)])))
    export = n("c_export", symbol=symbol, function=entry, signature=SIGNATURE)
    n("module", name="arrow_window", functions=[entry], exports=[entry])

    def sample(statement, raw, mask, count, bit_origin, expected):
        return n("requirement", statement=statement, targets=[export], retained=True,
                 inputs=[list(raw), list(mask), {"size": count}, {"size": bit_origin}],
                 expected_result={"size": str(expected)})

    cells = (-9, 17, 0)
    raw = b"".join(x.to_bytes(4, "little", signed=True) for x in cells)
    sample("Summarize all signed int32 bit patterns without a bitmap.", raw, b"", 3, 0, digest(cells))
    sample("Read valid bits from a nonzero origin across a byte boundary.",
           raw, b"\x80\x02", 3, 7, digest((-9, None, 0)))
    sample("Summarize an empty batch.", b"", b"", 0, 0, digest(()))
    sample("Reject a shortened value range.", raw[:-1], b"", 3, 0, INVALID)
    sample("Reject a shortened validity range.", raw, b"\x80", 3, 7, INVALID)
    sample("Reject an invalid origin.", raw, b"\xff\xff", 3, 8, INVALID)
    sample("Reject a bitmap for an empty batch.", b"", b"\xff", 0, 0, INVALID)
    sample("Reject an absent bitmap with an offset.", raw, b"", 3, 1, INVALID)
    e.commit(compiler, graph)


def native_control(work):
    obj, archive = work / "control.o", work / "cell.a"
    run(["clang", "-std=c17", "-O3", "-Wall", "-Wextra", "-Werror", "-fPIC",
         "-c", HERE / "control.c", "-o", obj], check=True)
    command = ["ar", "rcsD", archive, obj] if LINUX else ["libtool", "-static", "-D", "-o", archive, obj]
    run(command, check=True)
    with archive.open("rb") as source:
        pin = file_digest(source, "sha256").hexdigest()
    archive.replace(work / f"{pin}.a")
    return pin


def publish(compiler, work):
    work.mkdir(parents=True, exist_ok=True)
    pin = native_control(work)
    outcomes = {}
    with patch.dict(environ, {"MIZUME_NATIVE_ARCHIVES": str(work)}):
        for name, dependency in (("window", None), ("cells", pin)):
            outcomes[name] = build(compiler, work, name, dependency)
    run(["clang", "-std=c17", "-Werror", "-include", work / "cell-imports.h",
         "-fsyntax-only", HERE / "control.c"], check=True)
    return dict(cell_archive_sha256=pin, **outcomes)


def build(compiler, work, name, cell_pin):
    graph = work / f"arrow-{name}.spg.json"
    construct(compiler, graph, cell_pin=cell_pin)
    artifacts = [("build", "c_header", f"{name}.h"),
                 ("deliver", "dylib", library_name(f"arrow-{name}"))]
    if cell_pin:
        artifacts.insert(1, ("build", "c_import_header", "cell-imports.h"))
    for action, artifact, output in artifacts:
        request = dict(artifact=artifact, output=output)
        if action == "deliver":
            request.update(revision=1, edits=[])
        reply, body = call(compiler, graph, action, request)
        if reply["isError"]:
            raise ValueError(body)
    return body


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    print(json.dumps(publish(args.compiler.resolve(), args.work.resolve()), indent=2))
