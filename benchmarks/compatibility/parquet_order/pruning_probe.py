"""Capture matching row identities and reads for approved Parquet predicates."""

import ctypes
import json
from pathlib import Path
from struct import pack, unpack
import sys


def arguments(case):
    file = case["file"]
    operation = ("equal", "less", "at_least", "is_nan").index(case["operation"])
    if type(file) is not int or not 0 <= file <= 2:
        raise ValueError("unsupported Parquet fixture")
    if file < 2:
        low, high = unpack("<ii", pack("<q", case["nanos"]))
        day, = unpack("<i", pack("<i", case["day"]))
    else:
        value = 0.0 if operation == 3 else float(case["value"])
        low, high = unpack("<ii", pack("<d", value))
        day = 0
    return file, operation, day, low, high


if __name__ == "__main__":
    artifact, metrics_file, events_file, inputs_file = sys.argv[1:]
    native = ctypes.CDLL(artifact)
    query = native.query
    query.argtypes = (ctypes.c_int32,) * 5
    query.restype = ctypes.c_int32
    reads = 0
    cases = {}
    for name, case in json.loads(Path(inputs_file).read_text()).items():
        result = query(*arguments(case))
        if result < 0:
            raise ValueError(f"could not execute approved case {name}")
        reads += result & 1
        match_bits = result >> 1
        cases[name] = [
            {"kind": "value", "channel": "row_index", "value": index}
            for index in range(match_bits.bit_length()) if match_bits & (1 << index)
        ] + [{"kind": "end"}]
    Path(metrics_file).write_text(json.dumps({"row_group_reads": reads}))
    Path(events_file).write_text(json.dumps({"queries": cases}))
