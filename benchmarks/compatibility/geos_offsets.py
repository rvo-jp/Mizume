"""Check output-relevant GEOS offset semantics without a Python geometry wrapper."""
from argparse import ArgumentParser
from ctypes import CDLL, POINTER, byref, c_char_p, c_double, c_int, c_uint, c_void_p
import json
from pathlib import Path


STRAIGHT = "LINESTRING(0 0, 10 0)"
BENT = "LINESTRING(0 0, 10 0, 10 10)"
SQUARE = "LINESTRING(0 0, 10 0, 10 10, 0 10, 0 0)"
SELF_CROSSING = "LINESTRING(0 0, 10 0, 10 -5, 0 10)"
SHARP = "LINESTRING(0 0, 10 0, 0 1)"

CASES = {
    "straight_left": (STRAIGHT, 2),
    "straight_right": (STRAIGHT, -2),
    "zero_bent": (BENT, 0),
    "square_inside": (SQUARE, 2),
    "square_outside": (SQUARE, -2),
    "self_crossing_left": (SELF_CROSSING, 2),
    "self_crossing_right": (SELF_CROSSING, -2),
    "sharp_round_4": (SHARP, -2, 4),
    "sharp_round_8": (SHARP, -2, 8),
    "pal_cross_left": (SELF_CROSSING, 2, 0, 2),
    "pal_cross_right": (SELF_CROSSING, -2, 0, 2),
    "pal_straight_right": (STRAIGHT, -2, 0, 2),
    "symbol_mitre_0": (SHARP, -2, 0, 2),
    "symbol_mitre_8": (SHARP, -2, 8, 2),
    "polygon_mitre": ("POLYGON((0 0, 10 0, 10 10, 0 10, 0 0))", 2, 8, 2),
}


def bind(lib, name, result, *arguments):
    function = getattr(lib, name)
    function.argtypes = list(arguments)
    function.restype = result
    return function


def observe_library(path):
    lib = CDLL(str(path.resolve()))
    version = bind(lib, "GEOSversion", c_char_p)
    init = bind(lib, "initGEOS", None, c_void_p, c_void_p)
    finish = bind(lib, "finishGEOS", None)
    reader_create = bind(lib, "GEOSWKTReader_create", c_void_p)
    reader_read = bind(lib, "GEOSWKTReader_read", c_void_p, c_void_p, c_char_p)
    reader_destroy = bind(lib, "GEOSWKTReader_destroy", None, c_void_p)
    geom_destroy = bind(lib, "GEOSGeom_destroy", None, c_void_p)
    offset = bind(lib, "GEOSOffsetCurve", c_void_p, c_void_p, c_double, c_int, c_int, c_double)
    type_id = bind(lib, "GEOSGeomTypeId", c_int, c_void_p)
    child_count = bind(lib, "GEOSGetNumGeometries", c_int, c_void_p)
    child = bind(lib, "GEOSGetGeometryN", c_void_p, c_void_p, c_int)
    coord_sequence = bind(lib, "GEOSGeom_getCoordSeq", c_void_p, c_void_p)
    coord_count = bind(lib, "GEOSCoordSeq_getSize", c_int, c_void_p, POINTER(c_uint))
    x_at = bind(lib, "GEOSCoordSeq_getX", c_int, c_void_p, c_uint, POINTER(c_double))
    y_at = bind(lib, "GEOSCoordSeq_getY", c_int, c_void_p, c_uint, POINTER(c_double))

    def lines(geometry):
        if not geometry:
            raise ValueError("GEOS returned an absent component")
        kind = type_id(geometry)
        if kind == 5:  # MultiLineString
            parts = child_count(geometry)
            if parts < 0:
                raise ValueError("GEOS did not report the number of parts")
            return [line for i in range(parts) for line in lines(child(geometry, i))]
        if kind != 1:  # LineString
            raise ValueError(f"Unexpected GEOS result type {kind}")
        sequence = coord_sequence(geometry)
        count = c_uint()
        if not sequence or not coord_count(sequence, byref(count)):
            raise ValueError("GEOS did not report the number of coordinates")
        points = []
        for i in range(count.value):
            x, y = c_double(), c_double()
            if not x_at(sequence, i, byref(x)) or not y_at(sequence, i, byref(y)):
                raise ValueError(f"GEOS did not return coordinate {i}")
            points.append([round(x.value + 0.0, 9), round(y.value + 0.0, 9)])
        return [points]

    def observe(reader, wkt, distance, segments=8, style=1):
        source = reader_read(reader, wkt.encode("ascii"))
        if not source:
            raise ValueError(f"GEOS rejected {wkt}")
        result = offset(source, distance, segments, style, 2)
        try:
            if not result:
                return None
            return {"type": type_id(result), "coordinates": lines(result)}
        finally:
            if result:
                geom_destroy(result)
            geom_destroy(source)

    init(None, None)
    reader = reader_create()
    try:
        if not reader:
            raise RuntimeError("GEOS did not create its WKT reader")
        return {"geos": version().decode(),
                "cases": {name: observe(reader, *inputs) for name, inputs in CASES.items()}}
    finally:
        reader_destroy(reader)
        finish()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="Path to the GEOS C shared library for one release")
    arguments = parser.parse_args()
    print(json.dumps(observe_library(arguments.library)))
