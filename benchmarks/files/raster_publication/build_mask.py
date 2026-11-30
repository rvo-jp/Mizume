"""Assemble the Sentinel-2 window classifier through Mizume's structured operations."""

from argparse import ArgumentParser
import json
from pathlib import Path
from platform import system
import struct

from benchmarks.support import GraphEdits, call

from .source import APPROVED_CLASSES, DN_OFFSET, MAX_PIXELS, NODATA


def program(*, use_view_word=False):
    g = GraphEdits()
    node, read, integer, binary = g.node, g.read, g.integer, g.binary

    def parameter(name, ty):
        return node("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return node("let", name=name, ty=ty, value=value)

    def size(value):
        return node("size", value=value)

    def block(statements):
        return node("block", statements=statements)

    def choice(ty, condition, yes, no):
        return node("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def view_length(value):
        return node("view_len", view=read(value))

    def view_byte(view, position):
        return node("view_byte", view=read(view), index=position)

    def and_all(items):
        result, *rest = items
        for predicate in rest:
            result = binary("and", result, predicate)
        return result

    def or_all(items):
        result, *rest = items
        for predicate in rest:
            result = binary("or", result, predicate)
        return result

    red = parameter("red_le_u16", "byte_view")
    nir = parameter("nir_le_u16", "byte_view")
    quality = parameter("scene_class", "byte_view")
    output = parameter("mask", "byte_output")
    length = let("pixels", "size", view_length(output))
    status = let("status", "i32", integer(65))
    two_bands = let("bytes_per_band", "size", binary("size_multiply", read(length), size(2)))
    correct_shape = and_all([
        binary("size_less_than", size(0), read(length)),
        binary("size_less_than", read(length), size(MAX_PIXELS + 1)),
        binary("size_equal", view_length(red), read(two_bands)),
        binary("size_equal", view_length(nir), read(two_bands)),
        binary("size_equal", view_length(quality), read(length)),
    ])

    pixel = parameter("pixel", "size")
    offset = let("sample_offset", "size", binary("size_multiply", read(pixel), size(2)))

    def calibrated(view, name):
        if use_view_word:
            value = node("view_word", view=read(view), index=read(offset), format="u16_le", on_short=0)
        else:
            high = view_byte(view, binary("size_add", read(offset), size(1)))
            value = binary("add", view_byte(view, read(offset)), binary("multiply", high, integer(256)))
        return let(name, "i32", binary("subtract", value, integer(DN_OFFSET)))

    r, n = calibrated(red, "red"), calibrated(nir, "nir")
    label = let("class", "i32", view_byte(quality, read(pixel)))
    denom = let("denominator", "i32", binary("add", read(n), read(r)))
    nir_minimum = integer(-1)
    nir_valid = binary("less_than", nir_minimum, read(n))
    valid = and_all([
        or_all([binary("equal", read(label), integer(code)) for code in APPROVED_CLASSES]),
        binary("less_than", integer(-1), read(r)),
        nir_valid,
        binary("less_than", integer(0), read(denom)),
    ])
    delta = binary("subtract", read(n), read(r))
    below = binary("less_than", binary("multiply", integer(10), delta),
                   binary("multiply", integer(3), read(denom)))
    intensity = choice("i32", valid, choice("i32", below, integer(0), integer(1)), integer(NODATA))
    store = node("view_write_byte", view=read(output), index=read(pixel), value=intensity)
    visit = node("for_range", index=pixel, start=size(0), end=read(length),
                 body=block([offset, r, n, label, denom, node("discard", value=store)]))
    branch = node("if", condition=correct_shape,
                  then_block=block([visit, node("set", binding=status, value=integer(0))]),
                  else_block=block([]))
    fn = node("function", name="s2_ndvi", params=[red, nir, quality, output], returns="i32",
              result=read(status), body=block([length, status, two_bands, branch]))
    node("module", name="raster_mask", functions=[fn], exports=[fn])
    export = node("c_export", function=fn, symbol="s2_ndvi_mask",
         signature=dict(params=["const_u8_bytes", "const_u8_bytes", "const_u8_bytes", "mutable_u8_bytes"],
                        returns="i32"))

    def requirement(statement, red, nir, scl, result, found, previous=None):
        inputs = [list(struct.pack("<" + "H" * len(band), *band)) for band in (red, nir)]
        original = [165] * len(found) if previous is None else previous
        g.node("requirement", statement=statement, targets=[export], retained=True,
               inputs=[*inputs, list(scl), dict(output=dict(initial=original, expected=found))],
               expected_result=result)

    requirement("Keep equality at the three-tenths threshold and distinguish both sides",
                [1700] * 3, [2299, 2300, 2301], [4, 5, 6], 0, [0, 1, 1])
    requirement("Exclude missing support, negative reflectance, and zero denominators",
                [0, 999, 1000, 1500, 1700], [2000, 7000, 1000, 2200, 2300],
                [4, 5, 6, 9, 0], 0, [255, 255, 255, 255, 255])
    requirement("Explain a zero-sized request without writing", [], [], [], 65, [])
    requirement("Reject a truncated band before writing any output",
                [1700, 1700], [2300], [4, 4], 65, [165, 165])
    requirement("Reject a truncated classification view before writing any output",
                [1700, 1700], [2300, 2300], [4], 65, [165, 165])
    requirement("Reject a mismatched destination before writing any output",
                [1700, 1700], [2300, 2300], [4, 4], 65, [165])
    requirement("Handle the maximum raw sample without overflowing signed arithmetic",
                [65535, 1000], [1000, 65535], [5, 5], 0, [0, 1])
    return g, nir_minimum


def build(compiler, directory, artifact, **program_options):
    directory.mkdir()
    graph = directory / "mask.spg.json"
    g, _ = program(**program_options)
    g.commit(compiler, graph)
    filename = {"static_archive": "libmask.a", "dylib": "libmask.dylib" if system() == "Darwin" else "libmask.so"}[artifact]
    reply, result = call(compiler, graph, "deliver", dict(revision=1, edits=[], artifact=artifact,
                                                        output=filename, receipt="summary"))
    if reply["isError"]:
        raise ValueError(result)
    response, header = call(compiler, graph, "build", dict(artifact="c_header", output="mask.h"))
    if response["isError"]:
        raise ValueError(header)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda v: Path(v).resolve(strict=True))
    parser.add_argument("directory", type=lambda v: Path(v).resolve())
    parser.add_argument("--artifact", choices=("dylib", "static_archive"), default="dylib")
    parser.add_argument("--use-view-word", action="store_true")
    args = parser.parse_args()
    print(json.dumps(build(args.compiler, args.directory, args.artifact, use_view_word=args.use_view_word), indent=2))


if __name__ == "__main__":
    main()
