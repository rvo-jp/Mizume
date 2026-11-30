"""Assemble a single-descriptor PMTiles lookup around an external byte decoder."""
import gzip
import json
from pathlib import Path
import struct
import sys


def component(archive, numeric):
    nodes = {}

    def n(kind, **fields):
        identifier = len(nodes) + 1
        nodes[identifier] = dict(kind=kind, **fields)
        return identifier

    def r(binding):
        return n("read", binding=binding)

    def i32(value):
        return n("i32", value=value)

    def size(value):
        return n("size", value=str(value))

    def binary(op, left, right):
        return n("binary", op=op, left=left, right=right)

    def block(*statements):
        return n("block", statements=statements)

    def branch(test, success, failure=()):
        return n("if", condition=test, then_block=block(*success), else_block=block(*failure))

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def set_(binding, value):
        return n("set", binding=binding, value=value)

    def buffer(name, capacity):
        storage = n("byte_buffer", name=name)
        initialize = n("append_repeated_byte", buffer=storage, value=i32(0), count=i32(capacity))
        return storage, initialize

    def imported(symbol, params):
        return n("c_import", symbol=symbol, archive=archive, signature=dict(params=params, returns="i32"))

    def foreign(function, *arguments):
        return n("unsafe_c_call", **{"import": function}, args=arguments)

    def view(buffer, writable=False):
        return n("buffer_view", buffer=buffer, **({"writable": True} if writable else {}))

    def word(buffer, offset):
        low = n("size_from_u32", value=n("view_u32_le", view=view(buffer), index=size(offset), on_short=0))
        high = n("size_from_u32", value=n("view_u32_le", view=view(buffer), index=size(offset + 4), on_short=0))
        return binary("size_add", low, binary("size_multiply", high, size(1 << 32)))

    offset_arg = n("parameter", name="offset", ty="size")
    length_arg = n("parameter", name="length", ty="size")
    limit_arg = n("parameter", name="limit", ty="size")
    span_result = binary(
        "or", binary("size_less_than", r(limit_arg), r(offset_arg)),
        binary("size_less_than", binary("size_subtract", r(limit_arg), r(offset_arg)), r(length_arg)),
    )
    escapes = n("function", name="escapes", params=[offset_arg, length_arg, limit_arg],
                body=block(), returns="bool", result=span_result)

    def outside(offset, length, limit):
        return n("call", function=escapes, args=[offset, length, limit])

    source = n("parameter", name="source", ty="path")
    destination = n("parameter", name="staged_png", ty="path")
    tile_id = n("parameter", name="tile_id", ty="size")
    extent = n("parameter", name="extent", ty="size")
    status = let("status", "i32", i32(65))
    scope = n("with_file_input", path=r(source), extent=extent, body=0)

    def read_range(name, offset, length):
        return n("byte_buffer", name=name, range=dict(input=scope, offset=offset, length=length))

    header = read_range("header", size(0), size(127))
    sections, allocate_sections = buffer("sections", 48)
    read_header = imported("mizume_png_pmtiles_header", ["const_u8_bytes", "mutable_u8_bytes"])
    header_status = set_(status, foreign(read_header, view(header), view(sections, True)))
    # The six 64-bit fields are packed consecutively by the checked header adapter.
    section_fields = {
        name: let(name, "size", word(sections, index * 8))
        for index, name in enumerate(("position", "length", "leaf_base", "leaf_width", "tile_base", "tile_width"))
    }
    position, length, leaf_base, leaf_width, tile_base, tile_width = section_fields.values()
    valid_sections = branch(binary(
        "or",
        binary("or", binary("size_less_than", r(position), size(127)),
               outside(r(position), r(length), size(16384))),
        binary("or", outside(r(leaf_base), r(leaf_width), r(extent)),
               outside(r(tile_base), r(tile_width), r(extent))),
    ), (set_(status, i32(65)),))

    steps = let("steps", "i32", i32(0))
    directory = read_range("compressed_directory", r(position), r(length))
    window, allocate_window = buffer("window", 16)
    select = imported("mizume_find_pmtiles_window", ["const_u8_bytes", "size", "mutable_u8_bytes"])
    selected = let("selection", "i32", foreign(select, view(directory), r(tile_id), view(window, True)))
    relative = let("relative", "size", word(window, 0))
    width = let("width", "size", word(window, 8))
    tile = read_range("tile", binary("size_add", r(tile_base), r(relative)), r(width))
    save = n("save_bytes", buffer=tile, path=r(destination))
    take_tile = branch(
        binary("or", outside(r(relative), r(width), r(tile_width)),
               binary("size_less_than", size(2 * 1024 * 1024), r(width))),
        (set_(status, i32(65)),), (tile, save, set_(status, i32(0))),
    )
    descend = branch(
        outside(r(relative), r(width), r(leaf_width)),
        (set_(status, i32(65)),), (
            set_(position, binary("size_add", r(leaf_base), r(relative))),
            set_(length, r(width)),
        ),
    )
    process = branch(
        binary("equal", r(selected), i32(0)), (take_tile,), (
            branch(binary("equal", r(selected), i32(1)), (descend,), (set_(status, r(selected)),)),
        ),
    )
    step = branch(
        binary("or", binary("size_equal", r(length), size(0)),
               binary("size_less_than", size(128 * 1024), r(length))),
        (set_(status, i32(65)),), (directory, window, allocate_window, selected, relative, width, process),
    )
    repeat = n(
        "while", condition=binary("and", binary("equal", r(status), i32(-1)),
                                  binary("less_than", r(steps), i32(4))),
        body=block(step, set_(steps, binary("add", r(steps), i32(1)))),
    )
    lookup = branch(binary("equal", r(status), i32(0)), (
        set_(status, i32(-1)), steps, repeat,
        branch(binary("equal", r(status), i32(-1)), (set_(status, i32(65)),)),
    ))
    body = block(header, sections, allocate_sections, header_status,
                 branch(binary("equal", r(status), i32(0)), (*section_fields.values(), valid_sections, lookup)))
    nodes[scope]["body"] = block(n("if", condition=binary("size_less_than", r(extent), size(127)),
                                  then_block=block(), else_block=body))
    entry = n("function", name="select_tile", params=[source, destination, tile_id],
              body=block(status, scope), returns="i32", result=r(status))
    n("command_line", entry=entry, help="Usage: select-pmtiles INPUT STAGING_PATH TILE_ID\n",
      parsers=[dict(parameter=tile_id, function=2000, success=2001)])
    n("requirement", targets=[entry], retained=True, statement="Bound the native file reads for one tile",
      file_read_limits=[dict(parameter=source, max_bytes=2 * 1024 * 1024 + 4 * 128 * 1024 + 127,
                             scope="per_invocation")])

    def fixture(raw_directory, leaf=b""):
        directory_bytes = gzip.compress(raw_directory, mtime=0)
        header_bytes = bytearray(127)
        header_bytes[:8] = b"PMTiles\x03"
        header_bytes[97:100] = bytes([2, 1, 2])
        leaf_offset = 127 + len(directory_bytes)
        struct.pack_into("<8Q", header_bytes, 8, 127, len(directory_bytes), 0, 0, leaf_offset, len(leaf),
                         leaf_offset + len(leaf), 3)
        return header_bytes + directory_bytes + leaf + b"abc"

    archive_bytes = fixture(bytes([1, 4, 1, 3, 1]))
    reference_width = len(gzip.compress(bytes(5), compresslevel=0, mtime=0))
    reference = bytes([1, 0, 0, reference_width, 1])
    cyclic_leaf = gzip.compress(reference, compresslevel=0, mtime=0)
    assert len(cyclic_leaf) == reference_width
    for label, data, identifier, expected, code in (
        ("Read a tile with its directory entry", archive_bytes, "4", "abc", 0),
        ("Preserve the staging path for an absent key", archive_bytes, "5", "old", 67),
        ("Preserve the staging path for a truncated tile section", archive_bytes[:-1], "4", "old", 65),
        ("Reject unsupported input", b"too short", "4", "old", 65),
        ("Reject an empty directory", fixture(b"\0"), "4", "old", 65),
        ("Reject an integer wider than 64 bits", fixture(b"\1" + b"\x80" * 9 + b"\2" + b"\1\3\1"),
         "4", "old", 65),
        ("Reject overflow when forming a relative range end",
         fixture(b"\1\4\1\3" + b"\xff" * 9 + b"\1"), "4", "old", 65),
        ("Stop following a leaf directory that refers to itself", fixture(reference, cyclic_leaf),
         "4", "old", 65),
    ):
        n("requirement", targets=[entry], retained=True, statement=label, exit_code=code,
          argv=["input", "output", identifier], streams=dict(stdout="", stderr=""),
          files=dict(setup=dict(input=list(data), output="old"),
                     expect=dict(input=list(data), output=expected)))
    return dict(format=1, dependencies=[numeric], entry=entry, nodes=nodes)


if __name__ == "__main__":
    _, archive, dependency, destination = sys.argv
    numeric = next(item for item in json.loads(Path(dependency).read_bytes())["dependencies"]
                   if item["module"] == "decimal")
    Path(destination).write_text(json.dumps(component(archive, numeric), indent=2) + "\n")
