"""Publish and exercise a native, checked Z/X/Y to PMTiles index function."""

from argparse import ArgumentParser
from ctypes import CDLL, c_size_t
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.native.native_format import library_name
from benchmarks.support import call


INVALID = (1 << 64) - 1


def coordinate_index(e):
    """Return a typed result without relying on wrapped signed coordinates."""
    result, fields = e.record("TileCoordinate", valid="bool", tile_id="size")
    zoom, column, row = [e.parameter(name, "size") for name in ("zoom", "column", "row")]
    width = e.local("width", "size", e.size(0))
    index = e.local("index", "size", e.size(0))
    x = e.local("x", "size", e.read(column))
    y = e.local("y", "size", e.read(row))

    def size_op(operation, left, right):
        return e.binary(f"size_{operation}", left, right)

    def choose(condition, yes, no):
        return e.node("if_value", condition=condition, when_true=yes, when_false=no, returns="size")

    r, s, op = e.read, e.size, size_op
    valid = e.local("valid", "bool", e.size_at_most(r(zoom), s(31)))
    # Move to a quadrant and keep its local coordinates in [0, width).
    right = e.local("right", "bool", e.size_at_most(r(width), r(x)))
    upper = e.local("upper", "bool", e.size_at_most(r(width), r(y)))
    local_x = e.local("local_x", "size", choose(r(right), op("subtract", r(x), r(width)), r(x)))
    local_y = e.local("local_y", "size", choose(r(upper), op("subtract", r(y), r(width)), r(y)))
    # Add one to each quadrant digit to include the areas of all smaller zooms.
    quadrant = choose(r(right), choose(r(upper), s(3), s(4)), choose(r(upper), s(2), s(1)))
    last = e.local("last", "size", op("subtract", r(width), s(1)))
    turn = e.when(r(upper), (e.put(x, r(local_x)), e.put(y, r(local_y))), (
        last,
        e.put(x, choose(r(right), op("subtract", r(last), r(local_y)), r(local_y))),
        e.put(y, choose(r(right), op("subtract", r(last), r(local_x)), r(local_x))),
    ))
    descend = e.repeat(
        op("less_than", s(0), r(width)),
        right, upper, local_x, local_y,
        e.put(index, op("add", r(index), op("multiply", quadrant, op("multiply", r(width), r(width))))),
        turn, e.put(width, op("shift_right", r(width), s(1))),
    )
    approved_zoom = e.when(r(valid), (
        e.put(width, op("shift_right", s(1 << 31), op("subtract", s(31), r(zoom)))),
        e.put(valid, e.both(op("less_than", r(x), r(width)), op("less_than", r(y), r(width)))),
        e.when(r(valid), (e.put(width, op("shift_right", r(width), s(1))), descend)),
    ))
    value = e.value(result, fields, valid=r(valid), tile_id=choose(r(valid), r(index), s(0)))
    function = e.function("coordinate_index", [zoom, column, row], {"record": result},
                          [width, index, x, y, valid, approved_zoom], value)
    return function, result, fields


def coordinate_at(position, side):
    """Grow coordinates from the low two bits of the Hilbert position."""
    x, y, width = 0, 0, 1
    while width < side:
        turn = position % 4
        x, y = ((y, x), (x, y), (x, y), (width - 1 - y, width - 1 - x))[turn]
        x += (turn >= 2) * width
        y += (turn in (1, 2)) * width
        width *= 2
        position //= 4
    return x, y


def export_index(edits):
    function, record, fields = coordinate_index(edits)
    parameters = [edits.parameter(name, "size") for name in ("zoom", "column", "row")]
    checked = edits.local("checked", {"record": record}, edits.call(function, *map(edits.read, parameters)))
    converted = edits.node("if_value", condition=edits.get(edits.read(checked), fields["valid"]),
                           when_true=edits.get(edits.read(checked), fields["tile_id"]),
                           when_false=edits.size(INVALID), returns="size")
    wrapper = edits.function("tile_index", parameters, "size", [checked], converted)
    edits.node("module", name="pmtiles", functions=[function, wrapper], exports=[wrapper])
    boundary = edits.node("c_export", function=wrapper, symbol="tile_index",
                          signature=dict(params=["size", "size", "size"], returns="size"))
    return boundary


def exercise(compiler, root):
    edits = Edits()
    boundary = export_index(edits)
    cases = [
        ((0, 0, 0), 0), ((1, 0, 1), 2), ((9, 154, 189), 121842), ((9, 511, 0), 349524),
        ((12, 3423, 1763), 19078479),
        ((31, (1 << 31) - 1, 0), ((1 << 64) - 1) // 3 - 1),
        ((32, 0, 0), INVALID), ((0, 1, 0), INVALID), ((31, 0, 1 << 31), INVALID),
        ((INVALID, 0, 0), INVALID), ((31, INVALID, 0), INVALID),
    ]

    def word(value):
        return {"size": str(value) if value >= 1 << 53 else value}

    requirements = [
        edits.node("requirement", statement=f"Tile coordinates {coordinates}", targets=[boundary],
                   retained=True, inputs=list(map(word, coordinates)), expected_result=word(expected))
        for coordinates, expected in cases
    ]
    graph = root / "coordinates.spg.json"
    library = root / library_name("coordinates")
    reply, report = call(compiler, graph, "deliver", dict(revision=0, edits=edits.requests[1:],
                                                          output=library.name, artifact="dylib"))
    assert not reply["isError"] and report["verified_requirements"] == requirements, report
    native = CDLL(str(library)).tile_index
    native.argtypes = [c_size_t, c_size_t, c_size_t]
    native.restype = c_size_t
    for coordinates, expected in cases:
        assert native(*coordinates) == expected, coordinates

    rng = Random(314159)
    exact = sampled = 0
    for zoom in range(32):
        side = 1 << zoom
        area = side * side
        prefix = (area - 1) // 3
        positions = range(area) if zoom <= 7 else {0, area - 1, *(rng.randrange(area) for _ in range(64))}
        for position in positions:
            x, y = coordinate_at(position, side)
            assert native(zoom, x, y) == prefix + position, (zoom, x, y, position)
        if zoom <= 7:
            exact += len(positions)
        else:
            sampled += len(positions)
    return dict(binary_sha256=sha256(library.read_bytes()).hexdigest(),
                spg_sha256=sha256(graph.read_bytes()).hexdigest(),
                verified_requirements=len(requirements), exhaustive_coordinates=exact, sampled_coordinates=sampled)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda path: Path(path).resolve())
    with TemporaryDirectory(prefix="mizume-pmtiles-coordinates-") as work:
        print(json.dumps(exercise(parser.parse_args().compiler, Path(work)), indent=2))
